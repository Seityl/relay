# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The STOP confirmation reaches the provider; nothing else does (#54).

Proven on rxflow-dev before this fix: with the Stop rule enabled, the
goodbye was queued, the contact was then opted out, and the queue's
send-time consent check cancelled the goodbye ("Contact has opted out of
messaging"). The patient never learned the STOP had worked.

The provider adapter is mocked at the registry; nothing leaves the site.
"""

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.integrations.base_adapter import InboundMessage, NormalizedRecipient
from relay.queue.outbound_queue import _process_single
from relay.webhooks.handler import _persist_inbound_message

ACCOUNT = "Opt Out Confirmation Test Account"
PHONE = "15550005454"


class TestOptOutConfirmationDispatch(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.account = frappe.get_doc(
			{
				"doctype": "Relay Account",
				"account_name": ACCOUNT,
				"status": "Active",
				"channel": "Twilio",
				"allow_auto_read_receipt": 0,
			}
		).insert(ignore_permissions=True)

	def setUp(self):
		frappe.db.savepoint("opt_out_confirmation")
		self.addCleanup(frappe.db.rollback, save_point="opt_out_confirmation")
		for name in frappe.get_all("Relay Auto Reply Rule", filters={"enabled": 1}, pluck="name"):
			frappe.db.set_value("Relay Auto Reply Rule", name, "enabled", 0)
		frappe.db.set_value("Relay Auto Reply Rule", "Stop / Unsubscribe", "enabled", 1)
		self.provider_send = MagicMock(return_value="SM-fake-provider-id")
		for target, mock in (
			(
				"relay.queue.outbound_queue.get_adapter",
				MagicMock(return_value=MagicMock(send=self.provider_send)),
			),
			("relay.queue.outbound_queue.run_hooks", MagicMock()),
			("relay.webhooks.handler.get_adapter", MagicMock()),
			("relay.webhooks.handler.run_hooks", MagicMock()),
			("frappe.db.commit", MagicMock()),
		):
			patcher = patch(target, mock)
			patcher.start()
			self.addCleanup(patcher.stop)

	def _stop(self, body="STOP"):
		_persist_inbound_message(
			InboundMessage(
				provider_message_id=frappe.generate_hash(length=16),
				from_identifier=NormalizedRecipient(identifier_type="Phone", identifier_value=PHONE),
				body=body,
			),
			self.account.name,
		)
		inbound = frappe.get_all(
			"Relay Message",
			filters={"account": self.account.name, "direction": "Incoming"},
			fields=["name", "contact", "thread"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertTrue(frappe.db.get_value("Relay Contact", inbound.contact, "is_blocked"))
		return inbound

	def _rows(self, contact):
		return frappe.get_all(
			"Relay Outbound Queue",
			filters={"contact": contact},
			fields=["name", "status", "reference_name", "error_log"],
			order_by="creation asc",
		)

	def test_the_stop_confirmation_reaches_the_provider_exactly_once(self):
		inbound = self._stop()
		rows = self._rows(inbound.contact)
		self.assertEqual(len(rows), 1, "the Stop rule queued no confirmation, or more than one")
		self.assertEqual(rows[0].reference_name, inbound.name)

		result = _process_single(rows[0].name)

		self.assertEqual(
			result,
			"sent",
			f"the confirmation was not sent: {frappe.db.get_value('Relay Outbound Queue', rows[0].name, 'error_log')}",
		)
		self.provider_send.assert_called_once()
		self.assertEqual(frappe.db.get_value("Relay Outbound Queue", rows[0].name, "status"), "Sent")

	def test_any_other_message_to_the_opted_out_contact_is_still_refused(self):
		inbound = self._stop()
		other = frappe.get_doc(
			{
				"doctype": "Relay Outbound Queue",
				"status": "Queued",
				"account": self.account.name,
				"contact": inbound.contact,
				"thread": inbound.thread,
				"message_type": "Freeform",
				"content_type": "text",
				"message_body": "Your prescription is ready",
				"attempts": 0,
			}
		).insert(ignore_permissions=True)

		self.assertEqual(_process_single(other.name), "skipped")
		self.assertEqual(frappe.db.get_value("Relay Outbound Queue", other.name, "status"), "Cancelled")
		self.provider_send.assert_not_called()

	def test_a_second_reply_referencing_the_same_stop_is_refused_and_so_is_the_first(self):
		"""The exemption is for THE single reply. Two rows referencing the STOP
		means something other than the Stop rule wrote one, and neither can be
		told apart from the other, so neither passes."""
		inbound = self._stop()
		frappe.get_doc(
			{
				"doctype": "Relay Outbound Queue",
				"status": "Queued",
				"account": self.account.name,
				"contact": inbound.contact,
				"thread": inbound.thread,
				"message_type": "Freeform",
				"content_type": "text",
				"message_body": "A second reply to the STOP",
				"reference_doctype": "Relay Message",
				"reference_name": inbound.name,
				"attempts": 0,
			}
		).insert(ignore_permissions=True)

		for row in self._rows(inbound.contact):
			self.assertEqual(_process_single(row.name), "skipped", row)
		self.provider_send.assert_not_called()

	def test_a_reply_to_an_older_stop_is_refused_once_a_later_opt_out_is_in_force(self):
		first = self._stop()
		first_row = self._rows(first.contact)[0]
		# START, then STOP again: the opt-out now in force is the second one.
		with patch("relay.intent.engine.send_message", MagicMock(return_value={"success": True})):
			_persist_inbound_message(
				InboundMessage(
					provider_message_id=frappe.generate_hash(length=16),
					from_identifier=NormalizedRecipient(identifier_type="Phone", identifier_value=PHONE),
					body="START",
				),
				self.account.name,
			)
			self._stop()

		self.assertEqual(_process_single(first_row.name), "skipped")
		self.provider_send.assert_not_called()
