# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Message controller."""

import frappe
from frappe import _
from frappe.model.document import Document

from relay.compliance import send_policy
from relay.compliance.consent import check_can_send
from relay.queue.outbound_queue import queue_outgoing_message
from relay.relay.doctype.relay_contact.relay_contact import (
	RelayContact,
)
from relay.relay.doctype.relay_thread.relay_thread import (
	RelayThread,
)


class RelayMessage(Document):
	"""A single inbound or outbound message."""

	def validate(self):
		if not self.contact and self.thread:
			thread = frappe.get_doc("Relay Thread", self.thread)
			self.contact = thread.contact
		if not self.thread and self.contact:
			thread = RelayThread.get_or_create(self.contact, self.account)
			self.thread = thread.name

	def after_insert(self):
		if self.direction == "Outgoing" and self.status == "Pending":
			queue_outgoing_message(self)

		if self.thread:
			thread = frappe.get_doc("Relay Thread", self.thread)
			thread.update_timestamps(self.creation, self.direction)


@frappe.whitelist()
def send_message(
	recipient_type: str = "",
	recipient_value: str = "",
	message_body: str = "",
	subject: str = "",
	html_body: str = "",
	recipient_data: dict | None = None,
	attachments: list | None = None,
	phone_number: str = "",
	template: str = "",
	template_parameters: dict | None = None,
	content_type: str = "text",
	account: str = "",
	thread: str = "",
	reference_doctype: str = "",
	reference_name: str = "",
	interactive_payload: dict | None = None,
	media_url: str = "",
) -> dict:
	"""Create an outgoing message and queue it for delivery.

	Either `message_body` (free-form) or `template` must be provided.

	`thread` pins the message to an existing conversation (used by the
	auto-reply engine so a rule's reply lands on the thread it answers).
	It is an ownership boundary: a message may only be pinned to a thread
	that belongs to the recipient's contact and to the sending account.
	"""
	# Backward compatibility: legacy phone_number parameter
	if phone_number and not recipient_value:
		recipient_type = "Phone"
		recipient_value = phone_number

	if not recipient_type or not recipient_value:
		frappe.throw("Recipient type and value are required")

	contact = RelayContact.get_or_create(recipient_type, recipient_value)
	check_can_send(contact, raise_error=True)

	if not account:
		from relay.relay.doctype.relay_account.relay_account import (
			get_default_account,
		)

		account = get_default_account("outgoing")
		if not account:
			frappe.throw("No default outgoing account configured")

	if thread:
		thread_doc = frappe.get_doc("Relay Thread", thread)
		if thread_doc.contact != contact.name:
			frappe.throw(
				_("Thread {0} belongs to contact {1}, so a message for {2} cannot be sent on it").format(
					thread, thread_doc.contact, contact.name
				)
			)
		if thread_doc.account and thread_doc.account != account:
			frappe.throw(
				_("Thread {0} is on account {1}, so a message via {2} cannot be sent on it").format(
					thread, thread_doc.account, account
				)
			)
	else:
		thread_doc = RelayThread.get_or_create(contact.name, account)

	message_type = "Freeform"
	if template:
		message_type = "Template"
	elif interactive_payload:
		message_type = "Interactive"

	# Consulted before queueing (#7, #46): `can_send` is the one predicate --
	# the session window (#7) and every capability dimension (compliance
	# profile, sender, messaging limit, template state, consent, free tier,
	# media limits). A refusal is raised with its reason, dimension and the
	# provider code it pre-empts, instead of a doomed queue row.
	kind = send_policy.kind_for(message_type, content_type, template)
	media = None
	if kind == "media":
		first = (attachments or [{}])[0] or {}
		media = send_policy.media_spec(
			media_url=media_url or first.get("file_url") or "",
			mime_type=first.get("mime_type") or "",
			size=first.get("file_size"),
			caption=message_body,
		)
	send_policy.enforce(account, contact.name, kind, template=template, media=media)
	business_initiated = send_policy.is_business_initiated(account, contact.name, message_type)

	doc = frappe.get_doc(
		{
			"doctype": "Relay Message",
			"thread": thread_doc.name,
			"contact": contact.name,
			"account": account,
			"direction": "Outgoing",
			"status": "Pending",
			"message_type": message_type,
			"outside_service_window": 1 if business_initiated else 0,
			"content_type": content_type,
			"subject": subject,
			"message_body": message_body,
			"html_body": html_body,
			"template": template,
			"template_parameters": frappe.as_json(template_parameters or {}),
			"interactive_payload": frappe.as_json(interactive_payload or {}),
			"media_url": media_url,
			"recipient_data": frappe.as_json(recipient_data or {}),
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
		}
	)

	for attachment in attachments or []:
		doc.append(
			"attachments",
			{
				"file_url": attachment.get("file_url"),
				"file_name": attachment.get("file_name"),
				"mime_type": attachment.get("mime_type"),
				"caption": attachment.get("caption"),
			},
		)

	doc.insert(ignore_permissions=True)
	frappe.db.commit()

	return {
		"success": True,
		"message_id": doc.name,
		"thread_id": thread_doc.name,
	}
