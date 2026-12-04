# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Honest status for email sent through Relay (Seityl/relay#36): an Accepted
message follows the Email Queue to Sent or Failed, never regresses, and says so
to the registered message_status hooks."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.integrations import email_status
from relay.integrations.tests._email_fixtures import (
	email_account,
	isolate_email_accounts,
	outgoing_email_message,
)


class TestEmailStatus(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("email_status_test")
		self.addCleanup(frappe.db.rollback, save_point="email_status_test")
		isolate_email_accounts()
		self.account = email_account("Status Test Email Account", default_out=1)

	def _message(self, status="Accepted", message_id="<relay-status-test@site>"):
		return outgoing_email_message(self.account, "status-test@example.com", status, message_id)

	def _queue(self, status, message_id="<relay-status-test@site>", error=None, keep_brackets=False):
		"""An Email Queue row. Given '<id>' (what the adapter passes) Frappe's builder stores
		'<id>' again; given a bare id it stores it bare. keep_brackets mirrors the first."""
		doc = frappe.get_doc(
			{
				"doctype": "Email Queue",
				"status": status,
				"sender": "test@rxflow.dev",
				"message": "x",
				"error": error,
				"recipients": [{"recipient": "status-test@example.com"}],
			}
		).insert(ignore_permissions=True)
		# a hand-built row loses message_id on insert; Frappe's own builder stores it bare
		frappe.db.set_value("Email Queue", doc.name, "message_id", message_id if keep_brackets else message_id.strip("<> "))
		return doc

	def _status(self, name):
		return frappe.db.get_value("Relay Message", name, ["status", "error_log"], as_dict=True)

	def test_a_sent_queue_row_moves_the_message_to_sent_and_runs_the_hooks(self):
		message = self._message()
		self._queue("Sent")
		with patch.object(email_status, "run_hooks") as hooks:
			self.assertEqual(email_status.apply_queue_status(message, "<relay-status-test@site>"), "sent")
		self.assertEqual(self._status(message).status, "Sent")
		event, doc = hooks.call_args[0]
		self.assertEqual((event, doc.name, doc.status), ("message_status", message, "Sent"))

	def test_an_errored_queue_row_fails_the_message_with_the_queues_error(self):
		message = self._message()
		self._queue("Error", error="550 mailbox unavailable")
		with patch.object(email_status, "run_hooks"):
			self.assertEqual(email_status.apply_queue_status(message, "<relay-status-test@site>"), "failed")
		row = self._status(message)
		self.assertEqual(row.status, "Failed")
		self.assertIn("550", row.error_log)

	def test_a_queue_row_still_sending_changes_nothing(self):
		message = self._message()
		self._queue("Sending")
		with patch.object(email_status, "run_hooks") as hooks:
			self.assertIsNone(email_status.apply_queue_status(message, "<relay-status-test@site>"))
		self.assertEqual(self._status(message).status, "Accepted")
		hooks.assert_not_called()

	def test_no_queue_row_changes_nothing(self):
		message = self._message()
		self.assertIsNone(email_status.apply_queue_status(message, "<relay-no-such@site>"))
		self.assertEqual(self._status(message).status, "Accepted")

	def test_a_settled_message_never_regresses(self):
		for settled in ("Delivered", "Failed", "Read"):
			message = self._message(status=settled, message_id=f"<relay-{settled}@site>")
			self._queue("Sent", message_id=f"<relay-{settled}@site>")
			with patch.object(email_status, "run_hooks") as hooks:
				self.assertIsNone(email_status.apply_queue_status(message, f"<relay-{settled}@site>"))
			self.assertEqual(self._status(message).status, settled)
			hooks.assert_not_called()

	def test_the_id_matches_with_or_without_angle_brackets(self):
		message = self._message(message_id="relay-bare@site")
		self._queue("Sent", message_id="<relay-bare@site>")
		with patch.object(email_status, "run_hooks"):
			self.assertEqual(email_status.apply_queue_status(message, "relay-bare@site"), "sent")

	def test_the_form_frappe_really_stores_for_an_adapter_id_matches(self):
		"""Verified against Frappe's QueueBuilder: passing '<relay-X@site>' stores '<relay-X@site>'."""
		message = self._message(message_id="<relay-real@site>")
		self._queue("Sent", message_id="<relay-real@site>", keep_brackets=True)
		with patch.object(email_status, "run_hooks"):
			self.assertEqual(email_status.apply_queue_status(message, "<relay-real@site>"), "sent")

	def test_a_failing_hook_does_not_undo_the_status(self):
		message = self._message()
		self._queue("Sent")
		with (
			patch.object(email_status, "run_hooks", side_effect=RuntimeError("hook blew up")),
			patch.object(email_status.frappe, "log_error") as log,
		):
			email_status.apply_queue_status(message, "<relay-status-test@site>")
		self.assertEqual(self._status(message).status, "Sent")
		log.assert_called_once()

	def test_reconcile_counts_what_it_moved_and_ignores_non_email_messages(self):
		sent = self._message(message_id="<relay-r1@site>")
		failed = self._message(message_id="<relay-r2@site>")
		self._queue("Sent", message_id="<relay-r1@site>")
		self._queue("Error", message_id="<relay-r2@site>", error="boom")
		with patch.object(email_status, "run_hooks"):
			counts = email_status.reconcile_email_statuses()
		self.assertGreaterEqual(counts["sent"], 1)
		self.assertGreaterEqual(counts["failed"], 1)
		self.assertEqual(self._status(sent).status, "Sent")
		self.assertEqual(self._status(failed).status, "Failed")
