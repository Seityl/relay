# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Opt-in / opt-out consent management with audit logging.

Contacts can opt out of messaging by sending stop keywords ("stop",
"unsubscribe", etc.). Once opted out, Relay refuses to send them outbound
messages until they explicitly opt back in ("start", "subscribe", etc.). Every
consent change is written to ``Relay Consent Log`` for compliance auditing.
"""

import frappe
from frappe import _


def process_stop_request(
	contact_doc,
	channel: str = "",
	account: str = "",
	message_doc=None,
	notes: str = "",
	source: str = "Inbound",
):
	"""Block a contact and record an opt-out event.

	`source` is Inbound for a STOP keyword, Provider when a provider refusal
	(Twilio 21610) revealed the opt-out (#46).
	"""
	contact_doc = _resolve_contact(contact_doc)
	contact_doc.is_blocked = 1
	contact_doc.save(ignore_permissions=True)

	log_consent_event(
		"Opt-Out",
		contact_doc,
		channel=channel,
		account=account,
		source_message=_message_name(message_doc),
		source=source,
		notes=notes or _("User requested to stop messaging"),
	)
	frappe.db.commit()


def process_opt_in(
	contact_doc,
	channel: str = "",
	account: str = "",
	message_doc=None,
	notes: str = "",
):
	"""Unblock a contact and record an opt-in event."""
	contact_doc = _resolve_contact(contact_doc)
	contact_doc.is_blocked = 0
	contact_doc.save(ignore_permissions=True)

	log_consent_event(
		"Opt-In",
		contact_doc,
		channel=channel,
		account=account,
		source_message=_message_name(message_doc),
		source="Inbound",
		notes=notes or _("User requested to resubscribe"),
	)
	frappe.db.commit()


def record_inbound_consent(event_type: str, contact_doc, message_doc):
	"""Record the opt-out or opt-in an inbound message's own text asked for.

	The one call site is inbound processing (relay.intent.engine
	.classify_message), which runs it for every STOP/START regardless of
	rules or claims (#50). `event_type` is "Opt-Out" or "Opt-In"; anything
	else is a programming error.
	"""
	account = getattr(message_doc, "account", "") or ""
	channel = (frappe.db.get_value("Relay Account", account, "channel") or "") if account else ""
	if event_type == "Opt-Out":
		process_stop_request(contact_doc, channel=channel, account=account, message_doc=message_doc)
	elif event_type == "Opt-In":
		process_opt_in(contact_doc, channel=channel, account=account, message_doc=message_doc)
	else:
		raise ValueError(f"not a consent event: {event_type!r}")


def is_opt_out_confirmation_row(queue_doc) -> bool:
	"""Whether an outbound queue row is the STOP confirmation (#54).

	Gathers the facts for the pure predicate in
	relay.compliance.opt_out_confirmation, whose docstring says why this
	single exemption from the consent check exists and why it is narrow.
	"""
	from relay.compliance.opt_out_confirmation import is_opt_out_confirmation

	if queue_doc.reference_doctype != "Relay Message" or not queue_doc.reference_name:
		return False
	inbound = frappe.db.get_value(
		"Relay Message",
		queue_doc.reference_name,
		["direction", "contact", "message_body"],
		as_dict=True,
	)
	if not inbound:
		return False
	latest = frappe.get_all(
		"Relay Consent Log",
		filters={"contact": queue_doc.contact},
		fields=["event_type", "source_message"],
		order_by="creation desc",
		limit=1,
	)
	opted_out_by = latest[0].source_message if latest and latest[0].event_type == "Opt-Out" else ""
	return is_opt_out_confirmation(
		reference_doctype=queue_doc.reference_doctype,
		reference_name=queue_doc.reference_name,
		row_contact=queue_doc.contact,
		inbound_direction=inbound.direction,
		inbound_contact=inbound.contact,
		inbound_text=inbound.message_body or "",
		opted_out_by=opted_out_by or "",
		replies_to_inbound=frappe.db.count(
			"Relay Outbound Queue",
			{"reference_doctype": "Relay Message", "reference_name": queue_doc.reference_name},
		),
	)


def check_can_send(contact_doc, raise_error: bool = False) -> bool:
	"""Return True if Relay is allowed to message the contact."""
	contact_doc = _resolve_contact(contact_doc)
	allowed = not bool(contact_doc.is_blocked)

	if not allowed and raise_error:
		frappe.throw(_("This contact has opted out of messaging."))

	return allowed


def log_consent_event(
	event_type: str,
	contact_doc,
	channel: str = "",
	account: str = "",
	source_message: str = "",
	source: str = "Manual",
	notes: str = "",
):
	"""Write a consent change to the audit log."""
	contact_doc = _resolve_contact(contact_doc)

	frappe.get_doc(
		{
			"doctype": "Relay Consent Log",
			"event_type": event_type,
			"contact": contact_doc.name,
			"channel": channel,
			"account": account,
			"source_message": source_message,
			"source": source,
			"notes": notes,
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()


def _resolve_contact(contact_doc):
	"""Ensure we have a Relay Contact document."""
	if isinstance(contact_doc, str):
		return frappe.get_doc("Relay Contact", contact_doc)
	return contact_doc


def _message_name(message_doc):
	"""Return a message document name or empty string."""
	if not message_doc:
		return ""
	if isinstance(message_doc, str):
		return message_doc
	return message_doc.name
