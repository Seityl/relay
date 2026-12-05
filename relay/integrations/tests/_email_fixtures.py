"""Shared helpers for the email-through-Relay tests (Seityl/relay#36).

Every test using these runs inside a savepoint that is rolled back, so the
channel, accounts, contacts and messages created here never persist.
"""

import frappe


def email_channel() -> str:
	"""The site's Email channel, enabled for the test (rolled back): accounts on a
	disabled channel are not offered (#38), whatever state the site left it in."""
	name = frappe.db.get_value("Relay Channel", {"provider": "Email"}, "name")
	if name:
		frappe.db.set_value("Relay Channel", name, "enabled", 1)
		return name
	return frappe.get_doc(
		{"doctype": "Relay Channel", "channel_name": "Email Fixture Channel", "provider": "Email", "enabled": 1}
	).insert(ignore_permissions=True).name


def email_account(name: str, *, status="Active", default_out=0, default_in=0, sender=None) -> str:
	return frappe.get_doc(
		{
			"doctype": "Relay Account",
			"account_name": name,
			"channel": email_channel(),
			"status": status,
			"identifier_type": "Email",
			"is_default_outgoing": default_out,
			"is_default_incoming": default_in,
			"default_sender_address": sender,
		}
	).insert(ignore_permissions=True).name


def isolate_email_accounts() -> None:
	"""Deactivate every existing Email account for the length of the test (rolled back)."""
	frappe.db.sql(
		"UPDATE `tabRelay Account` SET status = 'Inactive' "
		"WHERE channel IN (SELECT name FROM `tabRelay Channel` WHERE provider = 'Email')"
	)


def outgoing_email_message(account: str, to: str, status: str, message_id: str) -> str:
	"""An outgoing email Relay Message without send_message (which commits).

	Inserted as Incoming so no outbound queue row or commit is triggered, then
	flipped to the outgoing state the reconciler looks at.
	"""
	from relay.relay.doctype.relay_contact.relay_contact import RelayContact
	from relay.relay.doctype.relay_thread.relay_thread import RelayThread

	contact = RelayContact.get_or_create("Email", to)
	thread = RelayThread.get_or_create(contact.name, account)
	name = frappe.get_doc(
		{
			"doctype": "Relay Message",
			"thread": thread.name,
			"contact": contact.name,
			"account": account,
			"direction": "Incoming",
			"status": "Delivered",
			"message_type": "Freeform",
			"content_type": "text",
			"subject": "s",
			"message_body": "b",
		}
	).insert(ignore_permissions=True).name
	frappe.db.set_value(
		"Relay Message", name, {"direction": "Outgoing", "status": status, "email_message_id": message_id}
	)
	return name
