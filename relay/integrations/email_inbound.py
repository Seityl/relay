# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Inbound email becomes a Relay thread and message.

Frappe receives mail into Communication; this turns each received one into a
Relay Contact, Thread and incoming Message on the site's Email account, so email
sits in the same inbox as every other channel. Frappe stays the transport (IMAP
and the Email Account are Frappe's); Relay only reads what Frappe stored.
"""

import re

import frappe

from relay.relay.doctype.relay_account.relay_account import get_account_for_provider


def handle_inbound_email(communication_doc, method=None):
	"""Doc-event entry point: after a Communication is inserted. Never raises."""
	if communication_doc.sent_or_received != "Received":
		return

	sender_raw = communication_doc.sender or ""
	sender_email = _extract_email(sender_raw)
	if not sender_email or _is_own_address(sender_email):
		return  # nothing to thread, or an outbound copy / system mail looping back

	# Doc events can fire twice for one mail (retries, re-imports): one message per Communication.
	if frappe.db.exists(
		"Relay Message", {"email_message_id": communication_doc.name, "direction": "Incoming"}
	):
		return

	try:
		from relay.relay.doctype.relay_contact.relay_contact import RelayContact
		from relay.relay.doctype.relay_thread.relay_thread import RelayThread

		account = get_account_for_provider("Email", "incoming") or get_account_for_provider("Email", "outgoing")
		if not account:
			frappe.log_error(title="Relay inbound email: no Active Email account configured")
			return

		contact = RelayContact.get_or_create(
			"Email", sender_email, display_name=_extract_name(sender_raw) or sender_email
		)
		thread = RelayThread.get_or_create(contact.name, account)

		frappe.get_doc(
			{
				"doctype": "Relay Message",
				"thread": thread.name,
				"contact": contact.name,
				"account": account,
				"direction": "Incoming",
				"status": "Delivered",
				"message_type": "Freeform",
				"content_type": "html" if communication_doc.content_type == "HTML" else "text",
				"subject": communication_doc.subject or "",
				"message_body": communication_doc.content or "",
				"html_body": communication_doc.content_html or "",
				"email_message_id": communication_doc.name,
				"reference_doctype": communication_doc.reference_doctype or "",
				"reference_name": communication_doc.reference_name or "",
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Relay inbound email: failed to create the Relay message")


def _is_own_address(address: str) -> bool:
	"""True for any address this site mails from: its Email Accounts and Relay email senders."""
	address = (address or "").lower()
	own = {(a or "").lower() for a in frappe.get_all("Email Account", pluck="email_id")}
	own |= {
		(a or "").lower()
		for a in frappe.get_all(
			"Relay Account", filters={"default_sender_address": ["is", "set"]}, pluck="default_sender_address"
		)
	}
	return address in own


def _extract_email(raw: str) -> str:
	"""The address from a 'Name <email>' or plain email string."""
	match = re.search(r"<([^>]+)>", raw)
	if match:
		return match.group(1).strip().lower()
	return raw.strip().lower() if "@" in raw else ""


def _extract_name(raw: str) -> str:
	"""The display name from a 'Name <email>' string."""
	match = re.search(r"^([^<]+)\s*<", raw)
	return match.group(1).strip() if match else ""
