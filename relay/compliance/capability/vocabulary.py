# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The capability model's vocabulary and value types (#46). No framework imports."""

import re
from dataclasses import dataclass, field
from datetime import datetime

# --- vocabulary ---------------------------------------------------------

IDENTITY = "identity"
SENDER = "sender"
MESSAGING_LIMIT = "messaging_limit"
QUALITY = "quality"
SESSION_WINDOW = "session_window"
TEMPLATE = "template"
CONSENT = "consent"
SERVICE_TIER = "service_tier"
THROUGHPUT = "throughput"
MEDIA = "media"
#: 20003 while the identity profile is approved: credentials, region or subaccount.
CREDENTIALS = "credentials"

#: Every dimension, in report order. The Relay Account Capability Select
#: carries the same list; a test pins the two together.
DIMENSIONS = (
	IDENTITY,
	SENDER,
	MESSAGING_LIMIT,
	QUALITY,
	SESSION_WINDOW,
	TEMPLATE,
	CONSENT,
	SERVICE_TIER,
	THROUGHPUT,
	MEDIA,
	CREDENTIALS,
)

#: Not a stored dimension: `decide` names it when the account's Relay Channel
#: is disabled (WhatsApp-only ruling, 2026-12-07).
CHANNEL = "channel"

OK = "OK"
WARNING = "Warning"
BLOCKED = "Blocked"
UNKNOWN = "Unknown"
STATUSES = (OK, WARNING, BLOCKED, UNKNOWN)

#: Where an observation came from (the Relay Account Capability `source` Select).
SOURCE_POLL = "Poll"
SOURCE_CALLBACK = "Callback"
SOURCE_REFUSAL = "Refusal"
SOURCE_LOCAL = "Local"
SOURCE_DOCUMENTED = "Documented"
SOURCES = (SOURCE_POLL, SOURCE_CALLBACK, SOURCE_REFUSAL, SOURCE_LOCAL, SOURCE_DOCUMENTED)

TWILIO = "Twilio"
META = "Meta Cloud API"
#: Providers that are WhatsApp, so every rule in this module applies to them.
#: Relay's Twilio adapter sends only `whatsapp:` addresses.
WHATSAPP_PROVIDERS = frozenset({TWILIO, META})

KIND_REPLY = "reply"
KIND_MEDIA = "media"
KIND_TEMPLATE = "template"
#: An in-session interactive Content message: a `twilio/list-picker` or a
#: `twilio/quick-reply` of at most three buttons (#58). Only inside the 24h
#: window, never Meta-approved -- so it is not a template, and it never asks
#: the template dimension anything.
KIND_INTERACTIVE = "interactive"
TEMPLATE_CATEGORIES = ("UTILITY", "MARKETING", "AUTHENTICATION")

#: Meta: "each business phone number has one free tier of 1,000 delivered
#: service messages per month" and "If businesses do not have a payment
#: method… Meta will deliver service messages within the free tier but not
#: deliver them after the free tier has been used." (effective 2026-10-01)
#: https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing -- CONFIRMED.
#: Which calendar Meta's "month" follows is not stated (UNCONFIRMED); the
#: service counts the site's calendar month, the earlier of the plausible ends.
SERVICE_FREE_TIER = 1000

#: Meta: "Newly created business portfolios have a messaging limit of 250";
#: Twilio Self Sign-up: if Meta rejects the display name "the phone number is
#: limited to 250 business-initiated messages per 24-hour period".
#: https://developers.facebook.com/documentation/business-messaging/whatsapp/messaging-limits
#: https://www.twilio.com/docs/whatsapp/self-sign-up -- CONFIRMED.
STARTING_LIMIT = 250

MB = 1024 * 1024


# --- dataclasses --------------------------------------------------------


@dataclass(frozen=True)
class Observation:
	"""One thing known about one dimension of an account."""

	dimension: str
	status: str = UNKNOWN
	detail: str = ""
	provider_value: str = ""
	source: str = SOURCE_POLL
	code: str = ""
	#: When a refusal-derived fact stops being trusted. None: until replaced.
	expires_at: datetime | None = None
	#: Identity only: individual | business | unknown (display only).
	profile_type: str = ""
	#: What was observed, for the record: policy SID and friendly_name,
	#: end-user types, converting, the sender's raw limit and quality, ...
	facts: dict = field(default_factory=dict)


@dataclass
class Snapshot:
	"""What is known about an account when a send is decided."""

	provider: str = ""
	observations: dict = field(default_factory=dict)  # dimension -> Observation
	#: Business-initiated sends allowed per rolling 24h; None = unknown or unlimited.
	messaging_limit: int | None = None
	#: Distinct recipients of business-initiated sends in the last 24h (local count).
	distinct_recipients_24h: int = 0
	#: Service (non-template, in-window) messages this month on this number (local count).
	service_messages_month: int = 0
	billing_method_on_file: bool = False
	require_recorded_opt_in: bool = False
	#: individual | business | unknown (identity observation; display only).
	profile_type: str = ""
	#: The account's Relay Channel is enabled. Only Twilio WhatsApp is, by default.
	channel_enabled: bool = True

	@property
	def whatsapp(self) -> bool:
		return self.provider in WHATSAPP_PROVIDERS


@dataclass
class ContactState:
	"""What is known about the recipient when a send is decided."""

	blocked: bool = False
	#: None: the provider has no session window (e.g. Email).
	window_open: bool | None = None
	#: The session-window module's own refusal sentence, used verbatim.
	window_detail: str = ""
	#: Already a business-initiated recipient in the last 24h (so not a new one).
	counted_in_24h: bool = False
	marketing_opt_out: bool = False
	marketing_hold_until: datetime | None = None
	opt_in_recorded: bool = False


@dataclass
class TemplateState:
	name: str = ""
	status: str = ""  # a Relay Template status
	category: str = ""


@dataclass
class MediaSpec:
	mime_type: str = ""
	size: int | None = None  # bytes; None = not known to the caller
	has_caption: bool = False


@dataclass
class Decision:
	allowed: bool
	reason: str = ""
	code: str = ""
	dimension: str = ""

	def as_dict(self) -> dict:
		return {
			"allowed": self.allowed,
			"reason": self.reason,
			"code": self.code,
			"dimension": self.dimension,
		}


# --- kinds --------------------------------------------------------------


def parse_kind(kind: str) -> tuple[str, str]:
	"""`reply` | `media` | `interactive` | `template:<CATEGORY>` -> (base, category). Raises ValueError."""
	raw = (kind or "").strip()
	if raw in (KIND_REPLY, KIND_MEDIA, KIND_INTERACTIVE):
		return raw, ""
	base, _, category = raw.partition(":")
	if base == KIND_TEMPLATE and category.upper() in TEMPLATE_CATEGORIES:
		return KIND_TEMPLATE, category.upper()
	raise ValueError(
		f"kind {kind!r} is not one of reply, media, interactive, "
		+ ", ".join(f"template:{c}" for c in TEMPLATE_CATEGORIES)
	)
