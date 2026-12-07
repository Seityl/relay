# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Adapter for Meta's Cloud messaging API."""

import hashlib
import hmac
import json
from typing import Any

import frappe
import requests
from frappe import _
from werkzeug.wrappers import Response

from relay.compliance import capability as rules
from relay.integrations.base_adapter import (
	Attachment,
	BaseChannelAdapter,
	HealthResult,
	InboundMessage,
	InboundPayload,
	NormalizedRecipient,
	PermanentRejection,
	ProviderError,
	StatusEvent,
	TemplateStatusEvent,
)
from relay.integrations.registry import register

#: Meta error codes whose refusal is a property of the request or the
#: account, not of the moment (Seityl/relay#7). Each is read from Meta's own
#: error-codes page
#: (https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes):
#: - 131047 more than 24 hours have passed since the recipient last replied
#:   (the provider-side twin of the pre-queue window check; the page's own
#:   remedy is "send a template message instead").
#: - 130403 the recipient has blocked this business; the page says not to
#:   repeat the attempt.
#: - 131050 the recipient opted out of marketing messages; the page says not
#:   to try again.
#: - 131026 message undeliverable -- not a WhatsApp number, terms not
#:   accepted, or the client needs upgrading; the remedy is the user's.
#:
#: Deliberately NOT here: Meta's throttle family (4, 80007, 130429, 131048,
#: 131056) which the page documents as retryable, 131049 whose remedy is a
#: 24-hour wait the backoff cannot express, and the request-bug family
#: (100, 131005, 131008, 131009, 131021, 131051, 33, ...) which means relay
#: built a bad payload -- those stay transient until a decision says
#: otherwise, and the choice is recorded in the PR for #7.
META_PERMANENT_CODES = frozenset({131047, 130403, 131050, 131026})

#: Meta's `message_template_status_update` events -> Relay Template statuses
#: (relay_template.json). None means the event says nothing about whether the
#: template may be sent, so the status is left as it is. Every documented
#: event is here; an unknown one is logged and changes nothing:
#: https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/message_template_status_update
TEMPLATE_STATUS_MAP = {
	"APPROVED": "Approved",
	"REINSTATED": "Approved",  # no longer flagged or disabled; sendable again
	"PENDING": "Pending",
	"IN_APPEAL": "Pending",  # rejected, and under review again
	"REJECTED": "Rejected",
	"PAUSED": "Paused",
	"DISABLED": "Disabled",
	"ARCHIVED": "Disabled",  # cannot be sent until unarchived
	"DELETED": "Disabled",
	"PENDING_DELETION": "Disabled",
	"FLAGGED": None,  # at risk of being disabled, still sendable
	"LIMIT_EXCEEDED": None,  # about the account's template count
	"LOCKED": None,  # cannot be edited; says nothing about sending
	"UNARCHIVED": None,  # back to whatever it was; Meta does not say what
}

#: Meta's message status updates -> Relay Message statuses
#: (relay_message.json). Meta documents sent/delivered/read/failed; an
#: unknown one is skipped and named, never written (#13).
META_STATUS_MAP = {
	"sent": "Sent",
	"delivered": "Delivered",
	"read": "Read",
	"failed": "Failed",
	"deleted": "Failed",
}


def _meta_error_body(response) -> dict:
	"""Meta's error object ({message, type, code, ...}); {} if not one.

	Meta's errors arrive as `{"error": {...}}`; a body that is not JSON or
	not shaped so is simply not classified and keeps the queue's backoff.
	"""
	try:
		return response.json().get("error") or {}
	except (ValueError, AttributeError):
		return {}


class MetaCloudAPIAdapter(BaseChannelAdapter):
	"""Send and receive messages via Meta's Cloud API."""

	def __init__(self, account_doc):
		super().__init__(account_doc)
		self.token = account_doc.get_access_token()
		self.base_url = account_doc.get_api_base_url()
		self.phone_id = account_doc.phone_number_id

	def _headers(self) -> dict:
		return {
			"Authorization": f"Bearer {self.token}",
			"Content-Type": "application/json",
		}

	def _url(self, path: str) -> str:
		return f"{self.base_url}/{path.lstrip('/')}"

	def send(self, queue_doc) -> str:
		"""Dispatch a queue entry and return the provider message id."""
		phone = self._resolve_recipient(queue_doc.contact)

		if queue_doc.message_type == "Template":
			payload = self._build_template_payload(phone, queue_doc)
		elif queue_doc.message_type == "Interactive":
			payload = self._build_interactive_payload(phone, queue_doc)
		else:
			payload = self._build_freeform_payload(phone, queue_doc)

		response = self._post(f"{self.phone_id}/messages", payload, permanent_codes=META_PERMANENT_CODES)
		return response["messages"][0]["id"]

	def _resolve_recipient(self, contact_name: str) -> str:
		"""Return normalized phone number for a Relay Contact."""
		contact = frappe.get_doc("Relay Contact", contact_name)
		identifier = contact.get_identifier("Phone")
		value = identifier.identifier_value if identifier else contact_name
		return self.normalize_identifier("Phone", value)

	def _build_freeform_payload(self, phone: str, queue_doc) -> dict:
		content_type = queue_doc.content_type or "text"
		data: dict[str, Any] = {
			"messaging_product": "whatsapp",
			"recipient_type": "individual",
			"to": phone,
			"type": content_type,
		}

		if content_type == "text":
			data["text"] = {"preview_url": True, "body": queue_doc.message_body or ""}
		elif content_type in ("image", "document", "audio", "video"):
			data[content_type] = {"link": queue_doc.media_url}
			if queue_doc.message_body:
				data[content_type]["caption"] = queue_doc.message_body
		else:
			frappe.throw(_("Unsupported freeform content type: {0}").format(content_type))

		return data

	def _build_template_payload(self, phone: str, queue_doc) -> dict:
		if not queue_doc.template:
			frappe.throw(_("Template is required for template messages"))

		template_doc = frappe.get_doc("Relay Template", queue_doc.template)
		params = json.loads(queue_doc.template_parameters or "{}")

		parameters = [
			{"type": "text", "text": str(params.get(str(idx + 1), params.get(p.parameter_name, "")))}
			for idx, p in enumerate(sorted(template_doc.parameters, key=lambda x: x.parameter_index))
		]

		components = [{"type": "body", "parameters": parameters}]

		if template_doc.header_type and template_doc.header_sample:
			header_param = self._build_header_parameter(template_doc)
			if header_param:
				components.append({"type": "header", "parameters": [header_param]})

		language_code = template_doc.language_code or "en"
		return {
			"messaging_product": "whatsapp",
			"recipient_type": "individual",
			"to": phone,
			"type": "template",
			"template": {
				"name": template_doc.actual_name or template_doc.template_name,
				"language": {"code": language_code},
				"components": components,
			},
		}

	def _build_header_parameter(self, template_doc) -> dict | None:
		"""Build a header parameter for media templates."""
		if template_doc.header_type == "IMAGE":
			return {"type": "image", "image": {"link": template_doc.header_sample}}
		if template_doc.header_type == "DOCUMENT":
			return {
				"type": "document",
				"document": {"link": template_doc.header_sample, "filename": "document.pdf"},
			}
		if template_doc.header_type == "VIDEO":
			return {"type": "video", "video": {"link": template_doc.header_sample}}
		if template_doc.header_type == "TEXT":
			return {"type": "text", "text": template_doc.header_sample}
		return None

	def _build_interactive_payload(self, phone: str, queue_doc) -> dict:
		payload = json.loads(queue_doc.interactive_payload or "{}")
		return {
			"messaging_product": "whatsapp",
			"recipient_type": "individual",
			"to": phone,
			"type": "interactive",
			"interactive": payload,
		}

	def _post(self, path: str, payload: dict, permanent_codes: frozenset | None = None) -> dict:
		url = self._url(path)
		response = requests.post(url, headers=self._headers(), json=payload, timeout=60)
		try:
			response.raise_for_status()
		except requests.HTTPError:
			frappe.log_error(title="Relay Meta API Error", message=response.text)
			# #7: classification is scoped to SENDS. `mark_read` shares this
			# method and passes no codes, so a failed read-receipt is never
			# mistaken for a refused message.
			error = _meta_error_body(response)
			code = error.get("code")
			if permanent_codes and code in permanent_codes:
				raise PermanentRejection(
					_("Meta refused the message ({0}): {1}").format(
						code, error.get("message") or response.text
					),
					code=code,
					provider="Meta Cloud API",
				)
			# The code rides along so a send refusal updates its capability
			# dimension (#46); mark_read passes no permanent codes and its
			# caller only logs.
			raise ProviderError(
				_("Failed to send message: {0}").format(response.text), code=code, provider="Meta Cloud API"
			)
		return response.json()

	def check_health(self) -> HealthResult:
		"""GET the account's phone-number node with its token."""
		if not self.token or not self.phone_id:
			return HealthResult("Failed", "Phone number ID or access token is not configured")
		try:
			response = requests.get(self._url(str(self.phone_id)), headers=self._headers(), timeout=10)
		except requests.RequestException as e:
			return HealthResult("Failed", f"Could not reach the provider: {e}")
		if response.status_code == 200:
			return HealthResult("OK", "Provider reachable")
		return HealthResult("Failed", f"Provider answered HTTP {response.status_code}")

	#: The phone-number fields the capability model reads (#46):
	#: https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/whatsapp-business-account-phone-number-api
	CAPABILITY_FIELDS = (
		"status,quality_rating,name_status,code_verification_status,throughput,"
		"whatsapp_business_manager_messaging_limit"
	)

	def fetch_capabilities(self) -> list:
		"""GET the phone-number node: sender, limit, quality, throughput (#46).

		Business verification is shown only in Meta's Security Center, not
		through this API, so identity is Unknown by construction; templates
		arrive by webhook (message_template_status_update) and stay owned by
		relay.integrations.template_status.
		"""
		identity = rules.Observation(
			rules.IDENTITY,
			rules.UNKNOWN,
			"Meta exposes business verification only in Security Center, not through the API",
		)
		if not self.token or not self.phone_id:
			return [
				identity,
				rules.Observation(
					rules.SENDER, rules.UNKNOWN, "Phone number ID or access token is not configured"
				),
			]
		try:
			response = requests.get(
				self._url(str(self.phone_id)),
				headers=self._headers(),
				params={"fields": self.CAPABILITY_FIELDS},
				timeout=30,
			)
		except requests.RequestException as e:
			return [identity, rules.Observation(rules.SENDER, rules.UNKNOWN, f"Could not reach Meta: {e}")]
		if response.status_code != 200:
			error = _meta_error_body(response)
			found = [
				identity,
				rules.Observation(
					rules.SENDER,
					rules.UNKNOWN,
					f"Meta answered HTTP {response.status_code}: {error.get('message') or response.text[:200]}",
					code=str(error.get("code") or ""),
				),
			]
			revealed = rules.observation_for_error(error.get("code"), frappe.utils.now_datetime())
			if revealed is not None:
				found = [o for o in found if o.dimension != revealed.dimension] + [revealed]
			return found
		return [
			identity,
			*rules.meta_phone_observations(response.json()),
			rules.documented_media(rules.META),
		]

	def mark_read(self, message_id: str):
		"""Mark a delivered message as read on the provider side."""
		return self._post(
			f"{self.phone_id}/messages",
			{"messaging_product": "whatsapp", "status": "read", "message_id": message_id},
		)

	def download_media(self, media_id: str) -> tuple[bytes, str]:
		"""Download media bytes and MIME type from the provider."""
		meta_url = self._url(f"{media_id}/")
		response = requests.get(meta_url, headers={"Authorization": f"Bearer {self.token}"}, timeout=60)
		response.raise_for_status()
		meta = response.json()

		media_url = meta.get("url")
		mime_type = meta.get("mime_type", "application/octet-stream")
		if not media_url:
			frappe.throw(_("Media URL not found in provider response"))

		content_response = requests.get(
			media_url, headers={"Authorization": f"Bearer {self.token}"}, timeout=120
		)
		content_response.raise_for_status()
		return content_response.content, mime_type

	def verify_webhook(self, request_args: dict) -> Response | None:
		"""Handle Meta subscription verification handshake."""
		challenge = request_args.get("hub.challenge")
		verify_token = request_args.get("hub.verify_token")

		account = frappe.db.get_value(
			"Relay Account",
			{"webhook_verify_token": verify_token, "status": "Active"},
			"name",
		)
		if not account:
			frappe.throw("Invalid verify token")

		return Response(challenge, status=200)

	def requires_valid_signature(self) -> bool:
		"""An unsigned request is refused: the app secret is this channel's
		only signing key, and `receive` is a guest-callable endpoint (#12)."""
		return True

	def signature_configured(self) -> bool:
		return bool(self.account.get("app_secret"))

	def validate_webhook_signature(self, payload_bytes: bytes, signature: str) -> bool:
		"""Validate Meta X-Hub-Signature-256 webhook signature."""
		if not self.signature_configured():
			# No app secret configured: the signature cannot be verified, so
			# it cannot be accepted. The handler refuses with the account's
			# name before reaching this; the guard keeps validate honest for
			# any future caller (#12 replaced the old allow-through here).
			return False
		secret = self.account.get_app_secret()
		expected = (
			"sha256="
			+ hmac.new(
				secret.encode("utf-8"),
				payload_bytes,
				hashlib.sha256,
			).hexdigest()
		)
		return hmac.compare_digest(expected, signature)

	def parse_inbound_webhook(self, payload: dict, account_name: str | None = None) -> InboundPayload:
		"""Normalize a Meta webhook payload into Relay dataclasses."""
		result = InboundPayload(account_name=account_name or "")

		for entry in payload.get("entry", []):
			for change in entry.get("changes", []):
				field = change.get("field")
				value = change.get("value", {})

				if field == "messages":
					self._parse_messages(value, result)
				elif field == "message_template_status_update":
					self._parse_template_status(value, result)

		return result

	def _parse_messages(self, value: dict, result: InboundPayload):
		"""Parse inbound messages and status updates from a Meta value object."""
		phone_id = value.get("metadata", {}).get("phone_number_id")
		account_name = result.account_name or self._resolve_account(phone_id)
		result.account_name = account_name

		contacts = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}

		for message in value.get("messages", []):
			result.messages.append(self._parse_inbound_message(message, contacts))

		for status in value.get("statuses", []):
			event = self._parse_status_update(status)
			if event:
				result.status_events.append(event)

	def _resolve_account(self, phone_id: str | None) -> str:
		"""Resolve provider phone number id to a Relay Account."""
		from relay.relay.doctype.relay_account.relay_account import get_default_account

		if phone_id:
			account = frappe.db.get_value(
				"Relay Account", {"phone_number_id": phone_id, "status": "Active"}, "name"
			)
			if account:
				return account
		return get_default_account("incoming") or ""

	def _parse_inbound_message(self, message: dict, contacts: dict) -> InboundMessage:
		"""Normalize a single Meta inbound message."""
		from_number = message.get("from", "")
		profile_name = contacts.get(from_number)

		message_type = message.get("type", "unknown")
		content_type = message_type
		body = ""
		attachments = []
		interactive_payload = None

		if message_type == "text":
			body = message["text"].get("body", "")
		elif message_type == "reaction":
			body = message["reaction"].get("emoji", "")
			content_type = "reaction"
		elif message_type == "interactive":
			interactive_payload = message.get("interactive", {})
			content_type = "interactive"
			body = self._summarize_interactive(interactive_payload)
		elif message_type == "order":
			body = "New order received"
			content_type = "order"
		elif message_type in ("image", "document", "audio", "video"):
			content_type = message_type
			body = message[message_type].get("caption", "")
			media_payload = message[message_type]
			attachments.append(self._build_attachment(media_payload, fallback_body=body))
		elif message_type == "button":
			body = message["button"].get("text", "")
			content_type = "button"
		elif message_type == "location":
			body = json.dumps(message.get("location", {}))
			content_type = "location"
		else:
			body = json.dumps(message.get(message_type, {}))

		return InboundMessage(
			provider_message_id=message.get("id", ""),
			conversation_id=message.get("context", {}).get("id", ""),
			from_identifier=NormalizedRecipient(
				identifier_type="Phone",
				identifier_value=self.normalize_identifier("Phone", from_number),
				display_name=profile_name or "",
			),
			message_type="Freeform",
			content_type=content_type,
			body=body,
			attachments=attachments,
			interactive_payload=interactive_payload or {},
			reply_to_message_id=message.get("context", {}).get("id", ""),
			is_reply=bool(message.get("context", {}).get("id")),
			raw_payload=message,
		)

	def _parse_status_update(self, status: dict) -> StatusEvent | None:
		"""Normalize a Meta status update; None (skipped, named) when the
		status is not one Relay can store (#13)."""
		raw = status.get("status", "")
		mapped = self.map_status(raw)
		if mapped is None:
			frappe.log_error(
				title=f"Relay Meta: status {raw!r} for {status.get('id', '')} is not one Relay can store",
				message=json.dumps(dict(status)),
			)
			return None
		return StatusEvent(
			provider_message_id=status.get("id", ""),
			status=mapped,
			conversation_id=status.get("conversation", {}).get("id", ""),
			error_payload=status.get("errors", {}),
			raw_payload=status,
		)

	def _parse_template_status(self, value: dict, result: InboundPayload):
		"""Normalize a Meta template status update into relay's vocabulary.

		The event used to be stored as Meta spelled it ("APPROVED"), straight
		into a Select whose options are relay's ("Approved").
		"""
		raw = value.get("event", "")
		# Meta sends the id as a number; relay stores it as text.
		template_id = str(value.get("message_template_id") or "")
		if raw not in TEMPLATE_STATUS_MAP:
			frappe.log_error(
				title="Relay Template Status Not Understood",
				message=(
					f"Meta sent template status '{raw}' for template id {template_id}; "
					"relay does not know it, so the Relay Template is left as it is."
				),
			)
		result.template_status_events.append(
			TemplateStatusEvent(
				provider_template_id=template_id,
				status=TEMPLATE_STATUS_MAP.get(raw) or "",
				provider_status=raw,
				raw_payload=value,
			)
		)

	def map_status(self, provider_status: str) -> str | None:
		"""Map a Meta status to Relay's vocabulary, or None when Relay
		cannot store it -- the parser skips the event and names it (#13)."""
		return META_STATUS_MAP.get(provider_status)

	def supports(self, feature: str) -> bool:
		"""Meta Cloud API supports templates, media, interactive, and read receipts."""
		return feature in {
			"templates",
			"media",
			"interactive",
			"read_receipts",
			"webhooks",
			"status_callbacks",
		}

	def normalize_identifier(self, identifier_type: str, value: str) -> str:
		"""Strip leading + from phone numbers for Meta."""
		value = super().normalize_identifier(identifier_type, value)
		if identifier_type == "Phone":
			return value.lstrip("+")
		return value

	def validate_template(self, template_doc) -> list[str]:
		"""Validate a template for Meta Cloud API."""
		errors = []
		if not template_doc.language_code:
			errors.append("Language code is required for Meta templates")
		if not template_doc.category:
			errors.append("Category is required for Meta templates")
		return errors

	def format_template(self, template_doc, parameters: dict, recipient: NormalizedRecipient) -> dict:
		"""Build a Meta-specific template payload."""
		params = [
			{"type": "text", "text": str(parameters.get(str(idx + 1), parameters.get(p.parameter_name, "")))}
			for idx, p in enumerate(sorted(template_doc.parameters, key=lambda x: x.parameter_index))
		]

		components = [{"type": "body", "parameters": params}]
		if template_doc.header_type and template_doc.header_sample:
			header_param = self._build_header_parameter(template_doc)
			if header_param:
				components.append({"type": "header", "parameters": [header_param]})

		language_code = template_doc.language_code or "en"
		return {
			"messaging_product": "whatsapp",
			"recipient_type": "individual",
			"to": self.normalize_identifier("Phone", recipient.identifier_value),
			"type": "template",
			"template": {
				"name": template_doc.actual_name or template_doc.template_name,
				"language": {"code": language_code},
				"components": components,
			},
		}

	def get_default_recipient_type(self) -> str:
		return "Phone"

	def _build_attachment(self, media_payload: dict, fallback_body: str = "") -> Attachment:
		"""Build an Attachment, downloading media bytes when possible."""
		media_id = media_payload.get("id", "")
		mime_type = media_payload.get("mime_type", "")
		content = b""

		if media_id:
			try:
				content, mime_type = self.download_media(media_id)
			except Exception:
				frappe.log_error(title="Relay Meta Media Download Failed")

		return Attachment(
			file_url="",
			file_name=media_payload.get("filename") or fallback_body or media_id,
			mime_type=mime_type,
			content=content,
		)

	def _summarize_interactive(self, payload: dict) -> str:
		"""Create a short text summary of an interactive response."""
		interactive_type = payload.get("type")
		if interactive_type == "button_reply":
			return payload.get("button_reply", {}).get("id", "")
		if interactive_type == "list_reply":
			return payload.get("list_reply", {}).get("id", "")
		if interactive_type == "nfm_reply":
			response = json.loads(payload.get("nfm_reply", {}).get("response_json", "{}"))
			return ", ".join(f"{k}: {v}" for k, v in response.items() if v)
		return json.dumps(payload)


register("Meta Cloud API", MetaCloudAPIAdapter)
