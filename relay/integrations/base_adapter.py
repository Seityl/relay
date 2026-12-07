# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Abstract base class and dataclasses for Relay channel adapters.

A channel adapter translates between Relay's generic messaging model and a
specific provider (WhatsApp/Meta, Email, SMS, Telegram, etc.). New adapters are
registered in relay.integrations.registry and referenced by Relay Channel records.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import frappe
from werkzeug.wrappers import Response


class ProviderError(frappe.ValidationError):
	"""A provider refused a request and said why (#46).

	`code` is the provider's error code (Twilio 63018, Meta 131047, ...) so
	the refusal can update the capability dimension it reveals. Subclassing
	frappe.ValidationError keeps every existing caller's handling unchanged.
	"""

	def __init__(self, message: str = "", code=None, provider: str = ""):
		super().__init__(message)
		self.code = code
		self.provider = provider


class PermanentRejection(ProviderError):
	"""A refusal that will not change by retrying (Seityl/relay#7).

	Adapters raise it when the provider refuses a send for a reason that is
	a property of the request or the account -- a compliance gate, an invalid
	recipient, an unsubscribed contact, a closed session window -- rather
	than of the moment. The outbound queue treats it as terminal (no backoff,
	no retry); callers see a clean ValidationError with the reason named.

	Subclassing frappe.ValidationError is deliberate: the queue must catch
	this class BEFORE its bare `except Exception`, while every caller of
	`send_message` -- the SPA API, rxflow's sender, the auto-reply engine --
	keeps receiving the ordinary handled-refusal shape they already handle.
	"""


@dataclass
class NormalizedRecipient:
	"""A normalized recipient address for any channel."""

	identifier_type: str  # e.g. Phone, Email, Chat ID
	identifier_value: str
	display_name: str = ""
	channel: str = ""  # optional channel link


@dataclass
class Attachment:
	"""Generic attachment metadata."""

	file_url: str = ""
	file_name: str = ""
	mime_type: str = ""
	content: bytes = b""


@dataclass
class InboundMessage:
	"""Provider-agnostic inbound message."""

	provider_message_id: str = ""
	conversation_id: str = ""
	from_identifier: NormalizedRecipient = field(default_factory=NormalizedRecipient)
	message_type: str = "Freeform"  # Freeform, Template, Interactive, Notification
	content_type: str = "text"  # text, html, image, document, audio, video, location, etc.
	body: str = ""
	subject: str = ""
	html_body: str = ""
	recipient_data: dict = field(default_factory=dict)
	attachments: list[Attachment] = field(default_factory=list)
	interactive_payload: dict = field(default_factory=dict)
	reply_to_message_id: str = ""
	is_reply: bool = False
	raw_payload: dict = field(default_factory=dict)


@dataclass
class StatusEvent:
	"""Provider-agnostic status update for an outbound message."""

	provider_message_id: str = ""
	status: str = ""  # mapped to Relay status by adapter
	conversation_id: str = ""
	error_payload: dict = field(default_factory=dict)
	raw_payload: dict = field(default_factory=dict)


@dataclass
class TemplateStatusEvent:
	"""Provider-agnostic template approval status event."""

	provider_template_id: str = ""
	status: str = ""  # a Relay Template status, mapped by the adapter; "" = leave it as it is
	provider_status: str = ""  # what the provider said, for the record
	raw_payload: dict = field(default_factory=dict)
	#: The category the provider holds the template under (UTILITY/MARKETING/
	#: AUTHENTICATION); "" = not reported. WhatsApp may recategorise (#47).
	category: str = ""


@dataclass
class HealthResult:
	"""Outcome of asking a channel account whether it can reach its provider."""

	status: str = "Unknown"  # "OK" | "Failed" | "Unknown" (the channel cannot say)
	message: str = ""
	#: The capability report (#46): one dict per dimension, when the channel has one.
	capabilities: list = field(default_factory=list)


def _observation_dict(observation) -> dict:
	return {
		"dimension": observation.dimension,
		"status": observation.status,
		"detail": observation.detail,
		"provider_value": observation.provider_value,
		"source": observation.source,
		"code": observation.code,
		"profile_type": observation.profile_type,
	}


@dataclass
class InboundPayload:
	"""Normalized result of parsing a provider webhook payload."""

	messages: list[InboundMessage] = field(default_factory=list)
	status_events: list[StatusEvent] = field(default_factory=list)
	template_status_events: list[TemplateStatusEvent] = field(default_factory=list)
	account_name: str = ""  # resolved Relay Account


class BaseChannelAdapter(ABC):
	"""Every messaging provider implements this interface."""

	def __init__(self, account_doc):
		self.account = account_doc

	@abstractmethod
	def send(self, queue_doc) -> str:
		"""Dispatch a queue entry and return the provider message id."""

	@abstractmethod
	def parse_inbound_webhook(self, payload: dict, account_name: str | None = None) -> InboundPayload:
		"""Normalize a provider webhook payload into Relay dataclasses."""

	def verify_webhook(self, request_args: dict) -> Response | None:
		"""Optional provider handshake. Return None if not supported."""
		return None

	def webhook_ack(self) -> Response:
		"""What to answer a provider's webhook with.

		Not every provider ignores the response body. Meta does, so this
		default -- a plain `OK` -- was invisible for as long as Meta was the
		only channel. Twilio does not: it read the literal string `OK` as a
		message to send and delivered it to the customer, once per inbound
		message. An adapter whose provider ascribes meaning to the body must
		say so here.
		"""
		return Response("OK", status=200)

	def signature_header(self) -> str:
		"""The request header carrying this provider's signature.

		The webhook handler is shared by every provider, so it cannot know
		the header name -- Meta sends `X-Hub-Signature-256`, Twilio sends
		`X-Twilio-Signature`. It was hardcoded to Meta's, which meant any
		other provider's signature was never read and, because the check is
		skipped when no signature is found, never verified either.
		"""
		return "X-Hub-Signature-256"

	def signature_configured(self) -> bool:
		"""Whether the account carries the secret this adapter verifies with.

		Checked without decrypting: a Password field reads back as the
		masked value when set and None when not, so a missing secret is
		visible without `get_password`'s throw. The handler refuses a
		signed request naming the account when this is False (#12, #13).
		"""
		return True

	def requires_valid_signature(self) -> bool:
		"""Whether an unsigned request must be rejected.

		The handler only validates when a signature is present, so returning
		False means an attacker can skip verification by omitting the header
		on a guest-callable endpoint. The default is False because adapters
		with no signature scheme at all have nothing to require; Meta (#12)
		and Twilio return True.
		"""
		return False

	def validate_webhook_signature(self, payload_bytes: bytes, signature: str) -> bool:
		"""Validate an incoming webhook signature. Return True if valid."""
		return False

	@abstractmethod
	def map_status(self, provider_status: str) -> str | None:
		"""Map a provider status to a Relay Message status, or None when
		Relay cannot store it -- the parser then skips the event and names
		it (#13). Passing an unmapped value through raised ValidationError
		at the Select and 500'd the webhook."""

	def check_health(self) -> HealthResult:
		"""Ask the provider whether this account is reachable and authorised.

		Adapters override it. The default is honest about not knowing, so a
		channel without a probe is reported Unknown rather than healthy.
		Implementations return a result; they never raise.
		"""
		return HealthResult("Unknown", "This channel does not support health checks")

	def fetch_capabilities(self) -> list:
		"""Read what the provider says the account can do (#46).

		Returns relay.compliance.capability.Observation values, read-only
		calls only. The default reads nothing: a channel with no capability
		model (Email) reports no dimensions. Implementations never raise; a
		provider they cannot reach is an Unknown observation naming why.
		"""
		return []

	def capability_health(self) -> HealthResult:
		"""check_health built from fetch_capabilities: the capability report."""
		from relay.compliance.capability import summarize

		observations = self.fetch_capabilities()
		status, message = summarize(observations)
		return HealthResult(status, message, capabilities=[_observation_dict(o) for o in observations])

	def discard_provider_media(self, attachment) -> None:
		"""Delete an inbound media item from the provider once relay stored it.

		Twilio keeps inbound media "until you delete the related Media
		subresource instance" (/docs/messaging/api/media-resource), and a
		prescription photo is PHI. The default does nothing: Meta's media
		expires by itself ("Media IDs in webhooks expire after 7 days").
		"""
		return None

	def supports(self, feature: str) -> bool:
		"""Return whether this adapter supports a capability.

		Features: templates, media, interactive, read_receipts, webhooks, status_callbacks
		"""
		return False

	def normalize_identifier(self, identifier_type: str, value: str) -> str:
		"""Normalize an identifier value for this provider."""
		return value.strip()

	def validate_template(self, template_doc) -> list[str]:
		"""Return a list of validation errors for a template. Empty if valid."""
		return []

	def fetch_template_status(self, template_doc) -> TemplateStatusEvent | None:
		"""Ask the provider for one template's approval status.

		None means this provider tells relay by webhook instead (Meta's
		`message_template_status_update`), so there is nothing to ask. An
		adapter whose provider has no such webhook -- Twilio has three
		webhook slots and none of them is this (#6) -- must override it, or
		a template on that channel never leaves Pending.
		"""
		return None

	def format_template(self, template_doc, parameters: dict, recipient: NormalizedRecipient) -> dict:
		"""Build provider-specific payload for a template message."""
		return {}

	def get_default_recipient_type(self) -> str:
		"""Return the default identifier type for this channel."""
		return "Phone"
