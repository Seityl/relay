# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""WhatsApp through Twilio's Programmable Messaging API (#5).

Twilio differs from the Meta Cloud API in four ways that matter to anything
reading this file:

  1. **Requests and webhooks are form-encoded, not JSON.** Outbound is an
     ordinary `application/x-www-form-urlencoded` POST; inbound arrives as a
     flat dict of `MessageSid`, `From`, `To`, `Body`, `NumMedia`, ... rather
     than Meta's nested `entry[0].changes[0].value`.

  2. **Addresses carry a channel scheme.** Twilio's `From` is
     `whatsapp:+15550002222`. Relay stores identifiers bare -- normalization
     across the app is only `.strip().lstrip("+")` -- so that string would
     not match an identifier stored as `15550002222`, and `get_or_create`
     would silently make a second Contact. `normalize_identifier` below
     strips the scheme, and the inbound parser prefers Twilio's `WaId`,
     which is already bare digits.

  3. **The signature covers the URL, not just the body.** Meta signs
     HMAC-SHA256 over the raw body. Twilio signs HMAC-SHA1 over the full
     request URL concatenated with its POST parameters sorted by name, then
     base64. `BaseChannelAdapter.validate_webhook_signature` is handed only
     the body, so this implementation reaches `frappe.request` for the rest.

  4. **Inbound messages and delivery receipts share one endpoint.** Twilio
     distinguishes them by the presence of `MessageStatus`, so
     `parse_inbound_webhook` branches on that.

No Twilio SDK. The REST surface used here is one form POST and one GET (a
template's approval status, #6) with HTTP Basic auth, and the signature is
hmac + base64 from the standard library. Adding a dependency to a public MIT
app to save that is not a good trade.
"""

import base64
import hashlib
import hmac
import json
import re
from urllib.parse import quote_plus

import frappe
import requests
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

API_ROOT = "https://api.twilio.com/2010-04-01"

#: Twilio message statuses -> Relay Message statuses.
#: Relay's options are Pending/Accepted/Sent/Delivered/Read/Failed/Cancelled
#: (relay_message.json:85). `undelivered` is a real delivery failure, not a
#: pending state, so it maps to Failed rather than being passed through.
STATUS_MAP = {
	"queued": "Accepted",
	"accepted": "Accepted",
	"scheduled": "Accepted",
	"sending": "Accepted",
	"sent": "Sent",
	"delivered": "Delivered",
	"read": "Read",
	"receiving": "Delivered",
	"received": "Delivered",
	"undelivered": "Failed",
	"failed": "Failed",
	"canceled": "Cancelled",
	"cancelled": "Cancelled",
	# A Messaging-Service broadcast receipt (1:1 WhatsApp should not send
	# it, but it is documented): the message left; Delivered would
	# overclaim, Failed would lie (#13).
	"partially_delivered": "Sent",
}

CONTENT_API_ROOT = "https://content.twilio.com/v1"

#: An inbound media URL Twilio hosts, which relay may delete once stored.
_MEDIA_URL = re.compile(
	r"^https://api\.twilio\.com/2010-04-01/Accounts/AC[0-9a-fA-F]{32}/Messages/[SM]M[0-9a-fA-F]{32}/Media/ME[0-9a-fA-F]{32}(\.json)?$"
)

#: WhatsApp approval statuses as Twilio's Content API reports them -> Relay
#: Template statuses (relay_template.json). Every documented status is here,
#: so an unknown one is a change on Twilio's side and is refused, not stored:
#: https://www.twilio.com/docs/content/content-types-overview#whatsapp-approval-statuses
TEMPLATE_STATUS_MAP = {
	"unsubmitted": "Draft",
	"received": "Pending",  # with Twilio, not yet with WhatsApp
	"pending": "Pending",
	"approved": "Approved",
	"rejected": "Rejected",
	"paused": "Paused",
	"disabled": "Disabled",
}

#: WhatsApp template categories, as Relay Template.category spells them
#: (relay_template.json). WhatsApp may approve a UTILITY submission as
#: MARKETING, and the approval request's `category` then says so (#47):
#: https://www.twilio.com/docs/content/content-api-resources#fetch-an-approval-status-request
TEMPLATE_CATEGORIES = ("UTILITY", "MARKETING", "AUTHENTICATION")


def template_category(value) -> str:
	"""Twilio's category for a template in relay's spelling; "" if it is not one relay stores."""
	category = (value or "").strip().upper()
	return category if category in TEMPLATE_CATEGORIES else ""


#: Twilio media MIME prefix -> Relay `content_type` option
#: (relay_message.json:102).
MEDIA_KINDS = (
	("image/", "image"),
	("video/", "video"),
	("audio/", "audio"),
)

#: Twilio error codes whose refusal is a property of the request or the
#: account, not of the moment (Seityl/relay#7). Each is read from Twilio's
#: own error-codes page (https://www.twilio.com/docs/api/errors/{code});
#: retrying any of them bills a call whose outcome cannot change:
#: - 20003 Permission Denied -- wrong/expired credentials, or a Primary
#:   Compliance Profile that is not approved (the live example on #7).
#: - 21211 Invalid 'To' Phone Number -- not E.164.
#: - 63016 Outside messaging window -- freeform after WhatsApp's 24-hour
#:   window closed; the provider-side twin of the pre-queue window check.
#: - 21608 unverified recipient on a trial / compliance-gated account.
#: - 21610 recipient unsubscribed (replied STOP).
PERMANENT_CODES = frozenset({20003, 21211, 63016, 21608, 21610})


#: The shared inbound endpoint (webhooks/handler.py `receive`).
WEBHOOK_PATH = "/api/method/relay.webhooks.handler.receive"


def webhook_url(account_name: str) -> str:
	"""The URL Twilio posts to for one Relay Account: inbound and status callbacks.

	Carries `?account=` because that is the only provider-neutral
	discriminator the shared webhook handler has (`webhooks/handler.py`);
	without it a Twilio callback is attributed to whichever account happens
	to be the default incoming.

	The name is encoded with `quote_plus` (#49). Raw, a name with spaces is
	not a URL -- Twilio refused it as 11321 "Misconfigured webhook". `+`
	rather than `%20` because the reverse proxy in front of the bench
	forwards spaces as `+` whatever it was given (observed in nginx's log on
	rxflow-dev), so the URL Twilio signs is the URL the bench receives. One
	helper for the StatusCallback relay sends and the inbound URL the Relay
	Account form shows, so the two cannot drift.
	"""
	return f"{frappe.utils.get_url()}{WEBHOOK_PATH}?account={quote_plus(account_name or '')}"


def _signed_url_variants(url: str) -> list:
	"""Every spelling of `url` Twilio may have signed, the received one first.

	WHY (#49, live on rxflow-dev): Twilio signs the URL exactly as it was
	configured, and the reverse proxy re-encodes the query before the bench
	sees it -- a sender configured as `?account=Seityl%20Dev%20WhatsApp`
	arrived as `?account=Seityl+Dev+WhatsApp`. Rebuilt from the received
	query, the URL no longer matched what was signed, and a genuine webhook
	was refused 401 (Twilio 11200).

	So the URL is tried in a small, fixed set of equivalent encodings of the
	same query: as received; `+` re-encoded as `%20`; `%20` decoded to `+`.
	A literal plus arrives as `%2B` and is untouched by either rewrite.
	This widens which spelling is hashed, never whether the HMAC with the
	Auth Token is required: every candidate is still checked against it.
	"""
	variants = [url]
	if "?" in url:
		origin, query = url.split("?", 1)
		for rewritten in (query.replace("+", "%20"), query.replace("%20", "+")):
			candidate = f"{origin}?{rewritten}"
			if candidate not in variants:
				variants.append(candidate)
	return variants


def _scheme(value: str) -> str:
	"""`15550002222` -> `whatsapp:+15550002222`."""
	bare = (value or "").strip()
	if bare.startswith("whatsapp:"):
		return bare
	return f"whatsapp:+{bare.lstrip('+')}"


def _error_body(response) -> dict:
	"""Twilio's error JSON ({code, message, ...}); {} if the body is not one.

	A non-JSON body (an HTML error page, a proxy's) must not become a
	ClassificationByJSONDecodeError: an unparseable refusal is simply not
	classified, and the queue keeps its backoff.
	"""
	try:
		return response.json() or {}
	except ValueError:
		return {}


class TwilioAdapter(BaseChannelAdapter):
	# --- credentials -----------------------------------------------------

	def _credentials(self) -> dict:
		"""Provider-specific config off the account's `credentials` JSON.

		The Account SID lives here rather than in a Password field because it
		travels in the request URL and in every webhook payload -- it is an
		identifier, not a secret. The Auth Token is the secret, and it uses
		`access_token`, which Frappe stores encrypted in `__Auth`.
		"""
		raw = self.account.credentials
		if not raw:
			return {}
		if isinstance(raw, dict):
			return raw
		try:
			return json.loads(raw)
		except (TypeError, ValueError):
			frappe.log_error(
				title="Relay Twilio Credentials Unreadable",
				message=f"Relay Account {self.account.name} has credentials that are not JSON",
			)
			return {}

	def _account_sid(self) -> str:
		sid = self._credentials().get("account_sid")
		if not sid:
			frappe.throw(
				f"Relay Account {self.account.name} has no Twilio account_sid. "
				"Set it in the account's Credentials JSON as "
				'{"account_sid": "AC..."}.'
			)
		return sid

	def _auth(self) -> tuple:
		token = self.account.get_access_token()
		if not token:
			frappe.throw(
				f"Relay Account {self.account.name} has no Auth Token. "
				"Set the Twilio Auth Token in the account's Access Token field."
			)
		return (self._account_sid(), token)

	def _sender(self) -> str:
		"""The WhatsApp sender, e.g. `whatsapp:+15550002222`."""
		if not self.account.identifier_value:
			frappe.throw(
				f"Relay Account {self.account.name} has no identifier_value, "
				"so there is no number to send from."
			)
		return _scheme(self.account.identifier_value)

	# --- outbound --------------------------------------------------------

	def send(self, queue_doc) -> str:
		payload = {
			"From": self._sender(),
			"To": _scheme(self._resolve_recipient(queue_doc)),
		}

		if queue_doc.message_type == "Template":
			payload.update(self._template_fields(queue_doc))
		elif queue_doc.message_type == "Interactive":
			payload.update(self._interactive_fields(queue_doc))
		else:
			body = queue_doc.message_body or ""
			if queue_doc.content_type and queue_doc.content_type != "text":
				if not queue_doc.media_url:
					frappe.throw(
						f"Queue entry {queue_doc.name} is {queue_doc.content_type} but carries no media_url"
					)
				payload["MediaUrl"] = queue_doc.media_url
				if body:
					payload["Body"] = body
			else:
				if not body:
					frappe.throw(f"Queue entry {queue_doc.name} has an empty message body")
				payload["Body"] = body

		# Twilio posts delivery receipts to this URL. Without it a message
		# reaches `Accepted` and never moves, because nothing tells relay it
		# was delivered or read.
		payload["StatusCallback"] = self._callback_url()

		response = self._post(f"Accounts/{self._account_sid()}/Messages.json", payload)
		sid = response.get("sid")
		if not sid:
			frappe.throw(f"Twilio accepted the message but returned no sid: {response}")
		return sid

	def _resolve_recipient(self, queue_doc) -> str:
		contact = frappe.get_doc("Relay Contact", queue_doc.contact)
		identifier = contact.get_identifier("Phone")
		if not identifier:
			frappe.throw(f"Relay Contact {contact.name} has no Phone identifier to send to")
		return identifier.identifier_value

	def _template_fields(self, queue_doc) -> dict:
		"""Twilio sends approved templates by Content SID, not by name."""
		if not queue_doc.template:
			frappe.throw(f"Queue entry {queue_doc.name} is a Template with no template set")

		template = frappe.get_doc("Relay Template", queue_doc.template)
		if not template.provider_template_id:
			frappe.throw(
				f"Relay Template {template.name} has no Provider Template ID. "
				"For Twilio this is the Content SID (HX...), created through "
				"the Content API and approved by Meta before it can be sent."
			)

		fields = {"ContentSid": template.provider_template_id}

		parameters = queue_doc.template_parameters
		if parameters:
			if isinstance(parameters, str):
				parameters = json.loads(parameters)
			# Twilio keys variables "1", "2", ... in a JSON string.
			fields["ContentVariables"] = json.dumps({str(k): str(v) for k, v in parameters.items()})

		return fields

	def _interactive_fields(self, queue_doc) -> dict:
		"""An in-session list or quick reply goes by the ContentSid relay created for it (#58).

		relay.integrations.interactive_messages creates (or reuses) the Content
		resource before the message is queued and records its SID on the
		row's `interactive_payload`; there are no variables to fill.
		"""
		payload = queue_doc.interactive_payload or {}
		if isinstance(payload, str):
			try:
				payload = json.loads(payload or "{}")
			except ValueError:
				payload = {}
		sid = (payload or {}).get("content_sid") or ""
		if not sid.startswith("HX"):
			frappe.throw(
				f"Queue entry {queue_doc.name} is an Interactive message with no Content SID. "
				"Send it through relay.integrations.interactive_messages.send_interactive."
			)
		return {"ContentSid": sid}

	def _callback_url(self) -> str:
		"""Where Twilio should post delivery receipts: `webhook_url` for this account."""
		return webhook_url(self.account.name)

	def _post(self, path: str, payload: dict) -> dict:
		url = f"{API_ROOT}/{path.lstrip('/')}"
		try:
			response = requests.post(url, data=payload, auth=self._auth(), timeout=30)
			response.raise_for_status()
		except requests.HTTPError:
			detail = response.text
			frappe.log_error(title="Relay Twilio API Error", message=f"{url}\n{detail}")
			# #7: a deterministic refusal is terminal, not a retry. The
			# queue catches PermanentRejection before its bare
			# `except Exception` and refuses the row outright.
			body = _error_body(response)
			code = body.get("code")
			if code in PERMANENT_CODES:
				raise PermanentRejection(
					f"Twilio rejected the request ({code}): {body.get('message') or detail}",
					code=code,
					provider="Twilio",
				)
			# The queue catches this and applies its backoff. The code rides
			# along so the refusal still updates its capability dimension (#46).
			raise ProviderError(f"Twilio rejected the request: {detail}", code=code, provider="Twilio")
		except requests.RequestException as e:
			frappe.log_error(title="Relay Twilio Transport Error", message=f"{url}\n{e}")
			frappe.throw(f"Could not reach Twilio: {e}")
		return response.json()

	# --- capability (#46) -------------------------------------------------

	def check_health(self) -> HealthResult:
		"""The capability report: Trust Hub, the sender, templates (#46).

		It used to be the base default -- "Unknown" -- so a Twilio account
		refusing every send with 20003 looked no different from a healthy one.
		"""
		try:
			self._auth()
		except frappe.ValidationError as e:
			return HealthResult("Failed", f"Account is not configured: {e}")
		return self.capability_health()

	def fetch_capabilities(self) -> list:
		"""Read-only GETs: Trust Hub, Senders v2, Content approvals (#46)."""
		from relay.integrations.twilio_capability import TwilioCapabilityReader

		return TwilioCapabilityReader(self).read()

	# --- templates -------------------------------------------------------

	def fetch_template_status(self, template_doc) -> TemplateStatusEvent:
		"""Ask Twilio where WhatsApp's review of one template stands.

		Twilio has no webhook for this (#6), so relay polls. The per-template
		ApprovalRequests resource is used rather than ContentAndApprovals
		because its response shape is documented (`whatsapp.status`) and it
		is addressed by the Content SID relay already holds.
		"""
		sid = template_doc.provider_template_id
		if not sid:
			frappe.throw(
				f"Relay Template {template_doc.name} has no Provider Template ID, "
				"so there is no Content SID to ask Twilio about."
			)

		url = f"{CONTENT_API_ROOT}/Content/{sid}/ApprovalRequests"
		try:
			response = requests.get(url, auth=self._auth(), timeout=30)
			response.raise_for_status()
		except requests.HTTPError:
			frappe.throw(
				f"Twilio would not give the approval status of Relay Template "
				f"{template_doc.name} ({sid}): HTTP {response.status_code} {response.text}"
			)
		except requests.RequestException as e:
			frappe.throw(f"Could not reach Twilio for Relay Template {template_doc.name} ({sid}): {e}")

		whatsapp = response.json().get("whatsapp") or {}
		raw = (whatsapp.get("status") or "").lower()
		if raw not in TEMPLATE_STATUS_MAP:
			frappe.throw(
				f"Twilio reports approval status '{raw}' for Relay Template "
				f"{template_doc.name} ({sid}), which relay does not know; the "
				"template is left as it is."
			)

		return TemplateStatusEvent(
			provider_template_id=sid,
			status=TEMPLATE_STATUS_MAP[raw],
			provider_status=raw,
			raw_payload=response.json(),
			category=template_category(whatsapp.get("category")),
		)

	# --- inbound ---------------------------------------------------------

	def _is_status_callback(self, payload: dict) -> bool:
		"""Tell a delivery receipt from an inbound message.

		Both arrive at the same URL, so this is the only thing separating
		them, and getting it wrong loses real messages rather than erroring.

		`SmsStatus` alone is not the discriminator: Twilio sends
		`SmsStatus=received` on **inbound** messages. Branching on its mere
		presence reads a customer's message as a delivery receipt for some
		other message, and drops it. Confirmed against a real inbound payload
		on this deployment, which carried `SmsStatus='received'` alongside
		`Body='Hello'`.

		A delivery receipt carries `MessageStatus`. Inbound never does.
		"""
		if payload.get("MessageStatus"):
			return True
		status = (payload.get("SmsStatus") or "").lower()
		return bool(status) and status != "received"

	def parse_inbound_webhook(self, payload: dict, account_name: str | None = None) -> InboundPayload:
		normalized = InboundPayload(account_name=account_name or "")

		if self._is_status_callback(payload):
			event = self._parse_status(payload)
			if event:
				normalized.status_events.append(event)
			return normalized

		message = self._parse_message(payload)
		if message:
			normalized.messages.append(message)
		return normalized

	def _parse_status(self, payload: dict) -> StatusEvent | None:
		sid = payload.get("MessageSid") or payload.get("SmsSid")
		if not sid:
			return None

		raw = payload.get("MessageStatus") or payload.get("SmsStatus") or ""
		# The handler branches on Relay statuses and never calls map_status
		# itself, so the mapping has to happen here. A status Relay cannot
		# store used to pass through into a Select that refused it,
		# 500-ing the webhook and losing the batch (#13): it is skipped and
		# named instead.
		status = self.map_status(raw)
		if status is None:
			frappe.log_error(
				title=f"Relay Twilio: status {raw!r} for {sid} is not one Relay can store",
				message=json.dumps(dict(payload)),
			)
			return None

		error = {}
		if payload.get("ErrorCode"):
			error = {"code": payload.get("ErrorCode"), "message": payload.get("ErrorMessage", "")}

		return StatusEvent(
			provider_message_id=sid,
			status=status,
			error_payload=error,
			raw_payload=dict(payload),
		)

	def _parse_message(self, payload: dict) -> InboundMessage | None:
		sid = payload.get("MessageSid") or payload.get("SmsMessageSid")
		if not sid:
			return None

		attachments = self._parse_media(payload)
		content_type = "text"
		message_type = "Freeform"
		if attachments:
			content_type = attachments[0].relay_kind
		reply = interactive_reply(payload)
		if reply:
			# #58: a tap on a list item or a quick-reply button. Consumers read
			# the chosen id from the message's interactive_payload.
			message_type, content_type = "Interactive", "interactive"

		return InboundMessage(
			provider_message_id=sid,
			from_identifier=self._sender_identifier(payload),
			message_type=message_type,
			content_type=content_type,
			# For a tap the body is the human title: Twilio's `Body` carries the
			# list item's id (live, rxflow-dev 2026-12-07), and the inbox must
			# not show an id (Name Tag Rule). The id lives in interactive_payload.
			body=(reply.get("title") if reply else "") or payload.get("Body") or "",
			attachments=[a.attachment for a in attachments],
			interactive_payload=reply,
			raw_payload=dict(payload),
		)

	def _sender_identifier(self, payload: dict) -> NormalizedRecipient:
		"""Who wrote: a phone number, or -- with WhatsApp usernames -- a BSUID.

		`WaId` is bare digits; `From` is `whatsapp:+...`. Using WaId keeps
		identifiers in the shape the rest of relay stores them, so no
		duplicate Contact is created.

		"If no phone number is present, Twilio populates the `to`, `from`,
		and `ExternalUserId` fields with the BSUID" (/docs/whatsapp/key-concepts,
		CONFIRMED; whether it is live for Dominica is UNCONFIRMED). A BSUID is
		stored as a `Chat ID` identifier, so the same user maps to the same
		contact without a phone number. Sending TO a BSUID is not documented,
		so outbound still requires a Phone identifier.
		"""
		display = payload.get("ProfileName") or ""
		phone = payload.get("WaId") or ""
		if not phone and _is_phone_address(payload.get("From") or ""):
			phone = payload.get("From")
		if phone:
			return NormalizedRecipient("Phone", self.normalize_identifier("Phone", phone), display)
		bsuid = payload.get("ExternalUserId") or self.normalize_identifier(
			"Chat ID", payload.get("From") or ""
		)
		return NormalizedRecipient("Chat ID", bsuid.strip(), display)

	def discard_provider_media(self, attachment) -> None:
		"""DELETE the inbound media from Twilio once relay has stored it.

		DELETE .../Messages/{MessageSid}/Media/{Sid}.json -> 204
		(https://www.twilio.com/docs/messaging/api/media-resource). Retention:
		relay's File row is the copy of record, so Twilio's is deleted as soon
		as that row is committed. Only URLs of Twilio's own media resource are
		touched; a failure is logged and the stored copy stands.
		"""
		url = (getattr(attachment, "file_url", "") or "").strip()
		if not _MEDIA_URL.match(url):
			return
		target = url if url.endswith(".json") else f"{url}.json"
		try:
			response = requests.delete(target, auth=self._auth(), timeout=30)
			if response.status_code not in (200, 204, 404):
				frappe.log_error(
					title="Relay Twilio Media Not Deleted",
					message=f"{target}\nHTTP {response.status_code} {response.text[:500]}",
				)
		except (requests.RequestException, frappe.ValidationError) as e:
			frappe.log_error(title="Relay Twilio Media Not Deleted", message=f"{target}\n{e}")

	def _parse_media(self, payload: dict) -> list:
		"""Twilio hosts media behind the same Basic auth as the API."""
		try:
			count = int(payload.get("NumMedia") or 0)
		except (TypeError, ValueError):
			count = 0

		found = []
		for index in range(count):
			url = payload.get(f"MediaUrl{index}")
			if not url:
				continue
			mime = payload.get(f"MediaContentType{index}") or ""
			found.append(
				_Media(
					attachment=Attachment(
						file_url=url,
						file_name=f"{payload.get('MessageSid', 'media')}-{index}",
						mime_type=mime,
						content=self._download(url),
					),
					relay_kind=self._relay_kind(mime),
				)
			)
		return found

	def _relay_kind(self, mime: str) -> str:
		for prefix, kind in MEDIA_KINDS:
			if mime.startswith(prefix):
				return kind
		return "document"

	def _download(self, url: str) -> bytes:
		try:
			response = requests.get(url, auth=self._auth(), timeout=30)
			response.raise_for_status()
			return response.content
		except requests.RequestException as e:
			# A message with an unfetchable attachment is still worth
			# recording, so this is logged rather than raised.
			frappe.log_error(title="Relay Twilio Media Download Failed", message=f"{url}\n{e}")
			return b""

	# --- contract --------------------------------------------------------

	def map_status(self, provider_status: str) -> str | None:
		"""Map a Twilio status to Relay's vocabulary, or None when Relay
		cannot store it -- the parser skips the event and names it (#13);
		guessing or passing an unmapped value through raised ValidationError
		at the Select and 500'd the webhook."""
		return STATUS_MAP.get((provider_status or "").lower())

	def normalize_identifier(self, identifier_type: str, value: str) -> str:
		bare = (value or "").strip()
		if bare.startswith("whatsapp:"):
			bare = bare[len("whatsapp:") :]
		return bare.lstrip("+")

	def supports(self, feature: str) -> bool:
		# `read_receipts` is deliberately absent. handler.py:299 calls
		# `adapter.mark_read(...)` on anything that claims it, and that
		# method is not on BaseChannelAdapter -- claiming the feature
		# without defining it raises AttributeError into a swallowed log.
		return feature in {"templates", "media", "webhooks", "status_callbacks"}

	def get_default_recipient_type(self) -> str:
		return "Phone"

	def webhook_ack(self) -> Response:
		"""Empty TwiML: acknowledged, send nothing.

		Twilio reads the webhook response as TwiML and acts on it. Relay's
		generic `OK` was delivered to the customer as a WhatsApp message
		reading "OK", once per inbound message -- observed on this
		deployment as SM<redacted>, and billable.

		An empty `<Response/>` is the documented way to say "handled, reply
		with nothing". Relay sends its own replies through the outbound
		queue, so the webhook response must never carry content.
		"""
		return Response(
			'<?xml version="1.0" encoding="UTF-8"?><Response></Response>',
			status=200,
			content_type="text/xml",
		)

	def signature_header(self) -> str:
		return "X-Twilio-Signature"

	def requires_valid_signature(self) -> bool:
		"""An unsigned request is refused whenever we could have checked one.

		The Auth Token is both the API credential and the signing key, so if
		sending works at all, verification is possible -- there is no
		configuration in which accepting an unsigned webhook is the right
		behaviour for this channel. (#12: this used to read the token here,
		which threw on an account without one; the presence check lives in
		`signature_configured`, so a missing token is a named 401, not a
		500 -- #13's item 2.)
		"""
		return True

	def signature_configured(self) -> bool:
		return bool(self.account.get("access_token"))

	def _signed_url(self, request) -> str:
		"""The URL Twilio signed, which is not the one we receive.

		Twilio signs the public URL it was configured with. What arrives here
		bears no resemblance to it -- captured from a real inbound message on
		this deployment:

		    Host                 198.51.100.35
		    X-Forwarded-Proto    http

		so `request.url` is `http://198.51.100.35/api/method/...` while Twilio
		signed `https://<the public host>/api/method/...`. Both the scheme
		and the host are wrong, and the resulting mismatch presents as a bad
		Auth Token rather than as a proxy problem.

		Repairing the received URL is the wrong shape -- there is no reliable
		way to undo an arbitrary proxy. The URL Twilio signed is the one we
		configured, so this rebuilds it from the site's canonical origin and
		keeps only the path and query string, which the proxy does preserve.
		`get_url()` reads `host_name` from site config; when that is unset it
		falls back to the request's own Host header, so the misconfiguration
		is named here (#13) instead of surfacing as mystery 401s.
		"""
		if not (frappe.local.conf.host_name or frappe.local.conf.hostname):
			frappe.log_error(
				title="Relay Twilio: site host_name is not set",
				message="site_config.json has no host_name/hostname, so the origin Twilio "
				"signed is rebuilt from the request's own Host header; a proxy rewrite "
				"will present as an invalid signature.",
			)
		origin = frappe.utils.get_url().rstrip("/")
		query = request.query_string.decode() if request.query_string else ""
		return f"{origin}{request.path}" + (f"?{query}" if query else "")

	def validate_webhook_signature(self, payload_bytes: bytes, signature: str) -> bool:
		"""Twilio signs the URL plus the POST parameters sorted by name.

		`payload_bytes` alone cannot reproduce that, so the request is read
		from `frappe.request`. Note `request.form` rather than
		`frappe.local.form_dict`: Frappe merges query-string arguments into
		form_dict, and Twilio signed only its own POST body, so validating
		against the merged dict would fail as soon as the callback URL grew
		a `?account=` parameter -- which it always has.
		"""
		if not self.signature_configured():
			return False
		token = self.account.get_access_token()
		if not token or not signature:
			return False

		request = getattr(frappe, "request", None)
		if request is None:
			return False

		params = request.form.to_dict() if request.form else {}
		body = "".join(f"{k}{params[k]}" for k in sorted(params))

		# Every candidate is compared (no short-circuit), each with compare_digest.
		matched = False
		for url in _signed_url_variants(self._signed_url(request)):
			expected = base64.b64encode(
				hmac.new(token.encode("utf-8"), (url + body).encode("utf-8"), hashlib.sha1).digest()
			).decode("utf-8")
			matched = hmac.compare_digest(expected, signature) or matched
		return matched


def interactive_reply(payload: dict) -> dict:
	"""The choice in an inbound list or quick-reply tap, or {} for anything else (#58).

	Returns {"type": "list_reply" | "button_reply", "id", "title"}, plus
	"description" for a list item that has one and "replied_to" (the SID of
	the message the tap answers) when Twilio sends it. Consumers read `id`,
	the id they supplied when sending. `title` is the human text; it falls
	back to `Body` only when Twilio sends no title field.

	Field names:
	- List reply -- `ListId`, `ListTitle`, `ListDescription` (with
	  `MessageType=interactive`): CONFIRMED, verified live on rxflow-dev
	  2026-12-07, relay#58. On that reply `Body` carried the item id, not its
	  title. No Twilio page names these fields (checked: the list-picker page
	  https://www.twilio.com/docs/content/twiliolist-picker and
	  https://www.twilio.com/docs/messaging/guides/webhook-request).
	- Quick reply -- `ButtonPayload`, `ButtonText`: documented for inbound
	  rich messages (webhook-request page above); the quick-reply page says
	  the button's `id` "is returned in the inbound ButtonPayload field" and
	  its title "in the inbound Body and ButtonText fields"
	  (https://www.twilio.com/docs/content/twilio-quick-reply).
	- `OriginalRepliedMessageSid`: documented on the webhook-request page and
	  present on the live list reply.
	"""
	list_id = (payload.get("ListId") or "").strip()
	if list_id:
		reply = {
			"type": "list_reply",
			"id": list_id,
			"title": payload.get("ListTitle") or payload.get("Body") or "",
		}
		if payload.get("ListDescription"):
			reply["description"] = payload["ListDescription"]
	else:
		button = (payload.get("ButtonPayload") or "").strip()
		if not button:
			return {}
		reply = {
			"type": "button_reply",
			"id": button,
			"title": payload.get("ButtonText") or payload.get("Body") or "",
		}
	if payload.get("OriginalRepliedMessageSid"):
		reply["replied_to"] = payload["OriginalRepliedMessageSid"]
	return reply


def _is_phone_address(value: str) -> bool:
	bare = (value or "").strip()
	if bare.startswith("whatsapp:"):
		bare = bare[len("whatsapp:") :]
	return bare.lstrip("+").isdigit()


class _Media:
	"""Pairs a normalized Attachment with the Relay content_type it implies."""

	__slots__ = ("attachment", "relay_kind")

	def __init__(self, attachment: Attachment, relay_kind: str):
		self.attachment = attachment
		self.relay_kind = relay_kind


register("Twilio", TwilioAdapter)
