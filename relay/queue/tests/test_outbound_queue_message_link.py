# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""A queue row knows which Relay Message it sends (Seityl/relay#38, finding M3).

Before #38 a queue row carried no link to its message. The success path, the
refusal path and the Email adapter each picked "the newest Pending outgoing
message in the thread", so two messages queued on one thread swapped
Message-IDs and statuses: the first send stamped the second message.

The messages are inserted Outgoing/Pending, which is what queues them
(RelayMessage.after_insert); send_message is avoided because it commits.
The send path is mocked at frappe.sendmail -- nothing leaves the site.
"""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.integrations.base_adapter import PermanentRejection
from relay.integrations.tests._email_fixtures import email_account, isolate_email_accounts

TO = "queue-link-test@example.com"


class TestOutboundQueueMessageLink(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("queue_link_test")
		self.addCleanup(frappe.db.rollback, save_point="queue_link_test")
		isolate_email_accounts()
		self.account = email_account("Queue Link Test Account", default_out=1, sender="relay@example.com")

		from relay.relay.doctype.relay_contact.relay_contact import RelayContact
		from relay.relay.doctype.relay_thread.relay_thread import RelayThread

		self.contact = RelayContact.get_or_create("Email", TO).name
		self.thread = RelayThread.get_or_create(self.contact, self.account).name

	def _outgoing(self, body):
		"""An outgoing Pending email message; inserting it queues it."""
		name = (
			frappe.get_doc(
				{
					"doctype": "Relay Message",
					"thread": self.thread,
					"contact": self.contact,
					"account": self.account,
					"direction": "Outgoing",
					"status": "Pending",
					"message_type": "Freeform",
					"content_type": "text",
					"subject": body,
					"message_body": body,
					"recipient_data": frappe.as_json({"to": TO}),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		queue = frappe.get_all(
			"Relay Outbound Queue",
			filters={"thread": self.thread, "subject": body},
			pluck="name",
		)
		self.assertEqual(len(queue), 1, "inserting an outgoing Pending message queues exactly one row")
		return name, queue[0]

	def _process(self, queue_name, send=None):
		from relay.queue.outbound_queue import _process_single

		with ExitStack() as stack:
			stack.enter_context(patch("frappe.db.commit"))
			sendmail = stack.enter_context(patch("relay.integrations.email_adapter.frappe.sendmail"))
			if send is not None:
				stack.enter_context(
					patch("relay.queue.outbound_queue.get_adapter", return_value=MagicMock(send=send))
				)
			return _process_single(queue_name), sendmail

	def _message(self, name):
		return frappe.db.get_value(
			"Relay Message", name, ["status", "message_id", "email_message_id"], as_dict=True
		)

	def test_a_queue_row_records_the_message_it_sends(self):
		message, queue = self._outgoing("link one")
		self.assertEqual(frappe.db.get_value("Relay Outbound Queue", queue, "relay_message"), message)

	def test_two_messages_on_one_thread_keep_their_own_ids_and_statuses(self):
		first, first_queue = self._outgoing("first")
		second, second_queue = self._outgoing("second")

		result, _sendmail = self._process(first_queue)
		self.assertEqual(result, "sent")
		self.assertEqual(self._message(first).status, "Accepted", "the first send settles the first message")
		self.assertEqual(
			self._message(first).email_message_id,
			f"relay-{first_queue}@{frappe.local.site}",
			"the id survives the save of the message (a bracketed id was sanitised to '')",
		)
		self.assertEqual(self._message(first).message_id, self._message(first).email_message_id)
		self.assertEqual(self._message(second).status, "Pending", "and leaves the second one alone")
		self.assertFalse(self._message(second).email_message_id)

		self._process(second_queue)
		self.assertEqual(self._message(second).status, "Accepted")
		self.assertIn(second_queue, self._message(second).email_message_id)
		self.assertIn(first_queue, self._message(first).email_message_id, "the first keeps its own id")
		self.assertNotEqual(self._message(first).message_id, self._message(second).message_id)

	def test_a_refusal_fails_its_own_message_not_the_newest(self):
		first, first_queue = self._outgoing("refused first")
		second, _second_queue = self._outgoing("still waiting")

		def refuse(queue_doc):
			raise PermanentRejection("refused for the test")

		result, _ = self._process(first_queue, send=refuse)
		self.assertEqual(result, "refused")
		self.assertEqual(self._message(first).status, "Failed")
		self.assertEqual(self._message(second).status, "Pending")

	def test_a_legacy_row_without_a_link_still_finds_its_message_and_says_so(self):
		"""Rows queued before the link existed keep the old lookup, with a warning."""
		message, queue = self._outgoing("legacy")
		frappe.db.set_value("Relay Outbound Queue", queue, "relay_message", None)

		with patch("relay.queue.linked_message.logger") as logger:
			result, _ = self._process(queue)
		self.assertEqual(result, "sent")
		self.assertEqual(self._message(message).status, "Accepted")
		self.assertTrue(logger.warning.called, "the fallback to the thread heuristic is logged")

	def test_a_linked_message_that_is_no_longer_pending_is_not_moved(self):
		message, queue = self._outgoing("cancelled meanwhile")
		frappe.db.set_value("Relay Message", message, "status", "Failed")

		result, _ = self._process(queue)
		self.assertEqual(result, "sent")
		self.assertEqual(self._message(message).status, "Failed", "a settled message never regresses")
