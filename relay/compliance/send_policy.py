# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""`can_send`: THE predicate for whether relay may send one message (#46).

The rules are in relay.compliance.capability (pure). This module is their
framework adapter: it loads the account's capability rows, the local
counters, and the contact's state -- through the existing consent and
session-window modules, not a copy of them -- and asks `decide`.

Both send paths use it: `send_message` before a message is created, and the
outbound queue again before dispatch (a row can wait while the state
changes). Callers such as RxFlow ask the same thing through
relay.api.capability.can_send.
"""

import dataclasses
import mimetypes
from datetime import timedelta

import frappe

from relay.compliance import capability as rules
from relay.compliance.consent import check_can_send
from relay.compliance.session_window import window_state
from relay.integrations.base_adapter import PermanentRejection

#: Outgoing messages that did not reach the provider do not count toward
#: either counter. Pending/Accepted ones do: they are expected to deliver, and
#: over-counting refuses early where under-counting would be refused by Meta.
_NOT_SENT = ("Failed", "Cancelled")


class CapabilityRefusal(PermanentRejection):
	"""A send `can_send` refused, carrying the dimension and pre-empted code."""

	def __init__(self, decision: rules.Decision):
		self.decision = decision
		self.code = decision.code
		self.dimension = decision.dimension
		suffix = f" ({decision.dimension}{', ' + decision.code if decision.code else ''})"
		super().__init__(decision.reason + suffix)


# --- loading ------------------------------------------------------------


def provider_of(account: str) -> str:
	channel = frappe.db.get_value("Relay Account", account, "channel")
	return (frappe.db.get_value("Relay Channel", channel, "provider") if channel else "") or ""


def channel_enabled(account: str) -> bool:
	"""The account's Relay Channel is enabled. Relay is WhatsApp-only for now
	(operator ruling 2026-12-07): Email and Meta Cloud API ship disabled."""
	channel = frappe.db.get_value("Relay Account", account, "channel")
	return bool(channel and frappe.db.get_value("Relay Channel", channel, "enabled"))


def load_observations(account: str) -> dict:
	"""dimension -> Observation from the account's Relay Account Capability rows."""
	found = {}
	for row in frappe.get_all(
		"Relay Account Capability",
		filters={"account": account},
		fields=[
			"dimension",
			"status",
			"detail",
			"provider_value",
			"source",
			"code",
			"expires_at",
			"profile_type",
		],
	):
		found[row.dimension] = rules.Observation(
			dimension=row.dimension,
			status=row.status or rules.UNKNOWN,
			detail=row.detail or "",
			provider_value=row.provider_value or "",
			source=row.source or rules.SOURCE_POLL,
			code=row.code or "",
			expires_at=frappe.utils.get_datetime(row.expires_at) if row.expires_at else None,
			profile_type=row.profile_type or "",
		)
	return found


def messaging_limit_of(observations: dict) -> int | None:
	"""The limit the latest poll reported; None when unknown or unlimited."""
	observation = observations.get(rules.MESSAGING_LIMIT)
	if not observation:
		return None
	_known, limit = rules.parse_messaging_limit(observation.provider_value)
	return limit


def _business_initiated_filters(account: str, since) -> dict:
	return {
		"account": account,
		"direction": "Outgoing",
		"outside_service_window": 1,
		"status": ["not in", _NOT_SENT],
		"creation": [">=", since],
	}


def distinct_business_initiated(account: str, now=None) -> set:
	"""Contacts sent a business-initiated message on this account in the last 24h.

	Meta: "the maximum number of unique WhatsApp user phone numbers your
	business can deliver messages to, outside of a customer service window,
	within a moving 24-hour period", shared by the business portfolio
	(/whatsapp/messaging-limits, CONFIRMED). Relay models ONE portfolio per
	Relay Account: accounts sharing a portfolio would each get the full limit
	(recorded as an open question on #46).
	"""
	now = now or frappe.utils.now_datetime()
	return set(
		frappe.get_all(
			"Relay Message",
			filters=_business_initiated_filters(account, now - timedelta(hours=24)),
			pluck="contact",
		)
	)


def service_messages_this_month(account: str, now=None) -> int:
	"""Freeform/interactive messages sent inside a window this calendar month."""
	now = now or frappe.utils.now_datetime()
	return frappe.db.count(
		"Relay Message",
		{
			"account": account,
			"direction": "Outgoing",
			"message_type": ["in", ("Freeform", "Interactive")],
			"outside_service_window": 0,
			"status": ["not in", _NOT_SENT],
			"creation": [">=", now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)],
		},
	)


def build_snapshot(account: str, now=None) -> rules.Snapshot:
	now = now or frappe.utils.now_datetime()
	observations = load_observations(account)
	flags = (
		frappe.db.get_value(
			"Relay Account", account, ["billing_method_on_file", "require_recorded_opt_in"], as_dict=True
		)
		or frappe._dict()
	)
	identity = observations.get(rules.IDENTITY)
	return rules.Snapshot(
		provider=provider_of(account),
		observations=observations,
		messaging_limit=messaging_limit_of(observations),
		distinct_recipients_24h=len(distinct_business_initiated(account, now)),
		service_messages_month=service_messages_this_month(account, now),
		billing_method_on_file=bool(flags.billing_method_on_file),
		require_recorded_opt_in=bool(flags.require_recorded_opt_in),
		profile_type=(identity.profile_type if identity else "") or "",
		channel_enabled=channel_enabled(account),
	)


def build_contact_state(contact: str, account: str, now=None) -> rules.ContactState:
	"""The contact's state; a recipient relay has never seen (contact "") has
	no window, no consent events and has never been counted."""
	now = now or frappe.utils.now_datetime()
	if not contact:
		provider = provider_of(account)
		return rules.ContactState(
			window_open=False if provider in rules.WHATSAPP_PROVIDERS else None,
			window_detail="relay has no message from this recipient"
			if provider in rules.WHATSAPP_PROVIDERS
			else "",
		)
	doc = frappe.get_doc("Relay Contact", contact)
	is_open, detail = window_state(contact, account)
	return rules.ContactState(
		blocked=not check_can_send(doc),
		window_open=is_open,
		window_detail=detail,
		counted_in_24h=contact in distinct_business_initiated(account, now),
		marketing_opt_out=bool(doc.get("marketing_opt_out")),
		marketing_hold_until=frappe.utils.get_datetime(doc.marketing_hold_until)
		if doc.get("marketing_hold_until")
		else None,
		opt_in_recorded=_opt_in_recorded(contact),
	)


def _opt_in_recorded(contact: str) -> bool:
	"""True when the latest consent event for the contact is an Opt-In."""
	latest = frappe.get_all(
		"Relay Consent Log",
		filters={"contact": contact},
		fields=["event_type"],
		order_by="creation desc",
		limit=1,
	)
	return bool(latest) and latest[0].event_type == "Opt-In"


def template_state(template: str) -> rules.TemplateState | None:
	if not template:
		return None
	row = frappe.db.get_value("Relay Template", template, ["name", "status", "category"], as_dict=True)
	if not row:
		frappe.throw(f"Relay Template {template} does not exist")
	return rules.TemplateState(name=row.name, status=row.status or "", category=row.category or "")


def media_spec(media_url: str = "", mime_type: str = "", size=None, caption: str = "") -> rules.MediaSpec:
	"""What is known about one outbound media item.

	The MIME type is the caller's, else guessed from the URL's extension; the
	size is the caller's, else the File row's when the URL is a local file.
	"""
	if not mime_type and media_url:
		mime_type = mimetypes.guess_type(media_url.split("?")[0])[0] or ""
	if size in (None, "") and media_url:
		size = frappe.db.get_value("File", {"file_url": media_url}, "file_size")
	return rules.MediaSpec(
		mime_type=mime_type or "",
		size=int(size) if size not in (None, "") else None,
		has_caption=bool((caption or "").strip()),
	)


# --- the predicate ------------------------------------------------------


def kind_for(message_type: str, content_type: str = "text", template: str = "") -> str:
	"""The `can_send` kind of a Relay Message / queue row.

	Interactive messages are session messages: "When the window closes, you
	can only send pre-approved template messages" (Meta send-messages,
	CONFIRMED). They are their own kind, `interactive` (#58), which is
	allowed only inside a known-open window and never consults a template.
	"""
	if message_type == "Template":
		category = (frappe.db.get_value("Relay Template", template, "category") if template else "") or ""
		return f"template:{category.upper() or 'UTILITY'}"
	if message_type == "Interactive":
		return rules.KIND_INTERACTIVE
	if content_type and content_type not in ("text", "html", "interactive"):
		return rules.KIND_MEDIA
	return rules.KIND_REPLY


def can_send(
	account: str,
	contact: str,
	kind: str,
	template: str = "",
	media: rules.MediaSpec | None = None,
	consent_exempt: bool = False,
) -> rules.Decision:
	"""Whether `account` may send `kind` to `contact` now. Never raises on a refusal.

	`consent_exempt` is for the queue's STOP confirmation only (#54,
	relay.compliance.opt_out_confirmation): the contact's opt-out is set
	aside for that one row and every other dimension is still decided.
	"""
	try:
		rules.parse_kind(kind)
	except ValueError as e:
		frappe.throw(str(e))
	now = frappe.utils.now_datetime()
	contact_state = build_contact_state(contact, account, now)
	if consent_exempt:
		contact_state = dataclasses.replace(contact_state, blocked=False)
	return rules.decide(
		build_snapshot(account, now),
		contact_state,
		kind,
		now,
		template=template_state(template),
		media=media,
	)


def enforce(account: str, contact: str, kind: str, template: str = "", media=None) -> rules.Decision:
	"""can_send, raising CapabilityRefusal (a PermanentRejection) when refused."""
	decision = can_send(account, contact, kind, template=template, media=media)
	if not decision.allowed:
		raise CapabilityRefusal(decision)
	return decision


def is_business_initiated(account: str, contact: str, message_type: str) -> bool:
	"""A template sent with no window open counts against the messaging limit."""
	if message_type != "Template":
		return False
	is_open, _detail = window_state(contact, account)
	return is_open is False
