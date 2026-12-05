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
		"""An Email Queue row, stored the way Frappe's QueueBuilder stores it.

		Frappe stores exactly the id it was given (the text between the outermost
		brackets of the header it builds as '<' + id + '>'). The adapter now passes
		the bare id (#38), so the default stores the bare form. keep_brackets stores
		'<id>': the form rows queued before #38 carry, when the adapter passed '<id>'."""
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
		# message_id is set after insert, as on a hand-built row it does not survive insert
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

	def test_a_row_queued_before_the_bare_id_still_matches(self):
		"""Rows queued before #38: the adapter passed '<relay-X@site>' and Frappe stored that."""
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
		sent = self._message(message_id="relay-r1@site")
		failed = self._message(message_id="relay-r2@site")
		self._queue("Sent", message_id="relay-r1@site")
		self._queue("Error", message_id="relay-r2@site", error="boom")
		with patch.object(email_status, "run_hooks"):
			counts = email_status.reconcile_email_statuses()
		self.assertGreaterEqual(counts["sent"], 1)
		self.assertGreaterEqual(counts["failed"], 1)
		self.assertEqual(self._status(sent).status, "Sent")
		self.assertEqual(self._status(failed).status, "Failed")


class TestReconcileDoesNotStarve(IntegrationTestCase):
	"""Seityl/relay#38, finding M8: the reconciler takes the oldest rows first and
	only moves rows whose Email Queue row is final. Before #38 a row still Not Sent
	(or with no queue row) was never modified, so a batch of them pinned the head
	of the queue for ever; and a row not modified for seven days was never looked
	at again. Nothing said either had happened."""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("reconcile_starve_test")
		self.addCleanup(frappe.db.rollback, save_point="reconcile_starve_test")
		isolate_email_accounts()
		self.account = email_account("Starve Test Email Account", default_out=1)

	def _message(self, message_id, status="Accepted", age_days=0):
		name = outgoing_email_message(self.account, "starve-test@example.com", status, message_id)
		if age_days:
			then = frappe.utils.add_days(frappe.utils.now_datetime(), -age_days)
			frappe.db.set_value(
				"Relay Message", name, {"creation": then, "modified": then, "sent_at": then},
				update_modified=False,
			)
		return name

	def _queue(self, status, message_id, keep_brackets=False):
		doc = frappe.get_doc(
			{
				"doctype": "Email Queue",
				"status": status,
				"sender": "test@rxflow.dev",
				"message": "x",
				"recipients": [{"recipient": "starve-test@example.com"}],
			}
		).insert(ignore_permissions=True)
		stored = message_id if keep_brackets else message_id.strip("<>")
		frappe.db.set_value("Email Queue", doc.name, "message_id", stored)
		return doc

	def _reconcile(self, batch):
		with patch.object(email_status, "BATCH", batch), patch.object(email_status, "run_hooks"):
			return email_status.reconcile_email_statuses()

	def _status(self, name):
		return frappe.db.get_value("Relay Message", name, "status")

	def _alerts(self, name):
		return frappe.get_all(
			"Error Log",
			filters={"method": email_status.STUCK_TITLE, "reference_doctype": "Relay Message", "reference_name": name},
			pluck="name",
		)

	def test_unsettled_rows_at_the_head_do_not_starve_a_settled_one(self):
		for i in range(3):
			self._message(f"relay-starve-{i}@site", age_days=3 - i)
			self._queue("Not Sent", f"<relay-starve-{i}@site>")
		settled = self._message("relay-starve-settled@site")
		self._queue("Sent", "<relay-starve-settled@site>")

		self._reconcile(batch=2)
		self.assertEqual(self._status(settled), "Sent")

	def test_a_message_untouched_for_more_than_a_week_still_reconciles(self):
		old = self._message("relay-starve-old@site", age_days=10)
		self._queue("Error", "<relay-starve-old@site>")

		self._reconcile(batch=200)
		self.assertEqual(self._status(old), "Failed")

	def test_a_message_stuck_past_the_limit_is_alerted_once(self):
		stuck = self._message("relay-starve-stuck@site", age_days=2)
		self._queue("Not Sent", "<relay-starve-stuck@site>")
		missing = self._message("relay-starve-missing@site", age_days=2)  # no queue row at all

		self._reconcile(batch=200)
		self._reconcile(batch=200)
		self.assertEqual(len(self._alerts(stuck)), 1, "one alert, not one per tick")
		self.assertEqual(len(self._alerts(missing)), 1, "a message with no queue row is stuck too")
		self.assertEqual(self._status(stuck), "Accepted", "an alert does not invent a status")

	def test_an_old_email_message_with_no_id_is_alerted(self):
		"""Its send never ran, or (before #38) its bracketed id was sanitised to ''."""
		lost = self._message("", age_days=2)

		self._reconcile(batch=200)
		self.assertEqual(len(self._alerts(lost)), 1)

	def test_an_old_message_on_another_channel_is_not_alerted(self):
		lost = self._message("", age_days=2)
		twilio = frappe.db.get_value("Relay Channel", {"provider": ["!=", "Email"]}, "name")
		self.assertTrue(twilio, "the site has a non-Email channel")
		other = frappe.get_doc(
			{"doctype": "Relay Account", "account_name": "Starve Test Other", "channel": twilio, "status": "Active"}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Relay Message", lost, "account", other.name, update_modified=False)

		self._reconcile(batch=200)
		self.assertEqual(self._alerts(lost), [])

	def test_the_alerts_are_capped_per_tick_with_one_summary_for_the_rest(self):
		stuck = [self._message(f"relay-starve-cap-{i}@site", age_days=2) for i in range(5)]
		summaries = lambda: frappe.get_all(  # noqa: E731
			"Error Log", filters={"method": email_status.STUCK_SUMMARY_TITLE}, fields=["name", "error"]
		)
		before = {s.name for s in summaries()}

		with patch.object(email_status, "ALERT_CAP", 2):
			first = self._reconcile(batch=200)
			new = [s for s in summaries() if s.name not in before]
			self.assertEqual(first["alerted"], 2)
			self.assertEqual(sum(len(self._alerts(m)) for m in stuck), 2)
			self.assertEqual(len(new), 1, "one summary for the remainder, not one per message")
			self.assertIn("5 email messages", new[0].error)

			self._reconcile(batch=200)
			self._reconcile(batch=200)
		self.assertEqual([len(self._alerts(m)) for m in stuck], [1] * 5, "each alerted once, on later ticks")
		self.assertEqual(
			len([s for s in summaries() if s.name not in before]), 2, "no summary once the rest fits under the cap"
		)

	def test_a_bracketed_pair_from_before_38_still_reconciles(self):
		"""Before #38 both sides held '<id>' (when the message kept it at all): equal, so matched."""
		legacy = self._message("<relay-starve-legacy@site>", age_days=10)
		self._queue("Sent", "<relay-starve-legacy@site>", keep_brackets=True)

		self._reconcile(batch=200)
		self.assertEqual(self._status(legacy), "Sent")

	def test_a_recent_unsettled_message_is_not_alerted(self):
		recent = self._message("relay-starve-recent@site")
		self._queue("Not Sent", "<relay-starve-recent@site>")

		self._reconcile(batch=200)
		self.assertEqual(self._alerts(recent), [])

	def test_no_alert_is_raised_while_settled_messages_wait_their_turn(self):
		"""A full batch means settled messages may remain; they are not stuck."""
		for i in range(2):
			self._message(f"relay-starve-full-{i}@site")
			self._queue("Sent", f"<relay-starve-full-{i}@site>")
		waiting = self._message("relay-starve-waiting@site", age_days=2)
		self._queue("Sent", "<relay-starve-waiting@site>")
		frappe.db.set_value("Relay Message", waiting, "modified", frappe.utils.now_datetime(), update_modified=False)

		self._reconcile(batch=2)
		self.assertEqual(self._alerts(waiting), [])
