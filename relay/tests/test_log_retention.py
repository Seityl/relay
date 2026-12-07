"""Log cleanup that works (#42): core Log Settings purges what relay registers, and nothing else.

Core's Log Settings clears a doctype only if its controller implements
`clear_old_logs(days)` (frappe.core.doctype.log_settings.log_settings.LogType); without it the
registration in `default_log_clearing_doctypes` is silently refused.

Clauses guarded here:
- Relay Webhook Log and Relay Outbound Queue implement core's interface and are registered
  for 30 days (`test_registered_logs_support_core_clearing`);
- a webhook log older than the window is purged whatever its status, a newer one is kept
  (`test_webhook_logs_older_than_the_window_are_purged`);
- an outbound queue row is purged only in a terminal status, judged by when it last changed;
  a queued, pending or retrying row survives at any age
  (`test_only_terminal_queue_rows_are_purged`);
- a purged row takes its own Version rows with it, none of anyone else's
  (`test_a_purged_row_leaves_no_version_behind`);
- Relay Consent Log and Relay Message are kept permanently: never registered, and their
  controllers cannot clear (`test_consent_and_messages_are_never_purged`).
"""

import frappe
from frappe.core.doctype.log_settings.log_settings import LogType
from frappe.model.base_document import get_controller
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

APP = "relay"
WEBHOOK_LOG = "Relay Webhook Log"
QUEUE = "Relay Outbound Queue"
KEPT = ("Relay Consent Log", "Relay Message")


def _row(doctype, age_days, **fields):
	"""Insert a bare row (no hooks) and backdate both creation and modified by `age_days`."""
	doc = frappe.get_doc({"doctype": doctype, **fields})
	doc.db_insert()
	when = add_days(now_datetime(), -age_days)
	frappe.db.set_value(doctype, doc.name, {"creation": when, "modified": when}, update_modified=False)
	return doc.name


def _queue_row(status, age_days):
	return _row(QUEUE, age_days, status=status, account="_t-acct", contact="_t-contact")


class TestLogRetention(IntegrationTestCase):
	def test_registered_logs_support_core_clearing(self):
		registered = frappe.get_hooks("default_log_clearing_doctypes", app_name=APP)
		self.assertEqual(
			{dt: registered.get(dt) for dt in (WEBHOOK_LOG, QUEUE)}, {WEBHOOK_LOG: [30], QUEUE: [30]}
		)
		for doctype in (WEBHOOK_LOG, QUEUE):
			self.assertTrue(issubclass(get_controller(doctype), LogType), doctype)

	def test_webhook_logs_older_than_the_window_are_purged(self):
		old = [_row(WEBHOOK_LOG, 31, status=s) for s in ("Received", "Processed", "Failed", "Ignored")]
		new = _row(WEBHOOK_LOG, 29, status="Processed")
		get_controller(WEBHOOK_LOG).clear_old_logs(30)
		self.assertEqual([n for n in old if frappe.db.exists(WEBHOOK_LOG, n)], [])
		self.assertTrue(frappe.db.exists(WEBHOOK_LOG, new))

	def test_only_terminal_queue_rows_are_purged(self):
		old_terminal = [_queue_row(s, 31) for s in ("Sent", "Failed", "Refused", "Cancelled")]
		old_live = [_queue_row(s, 400) for s in ("Queued", "Pending")]
		new_terminal = _queue_row("Sent", 29)
		get_controller(QUEUE).clear_old_logs(30)
		self.assertEqual([n for n in old_terminal if frappe.db.exists(QUEUE, n)], [])
		self.assertEqual([n for n in old_live if frappe.db.exists(QUEUE, n)], old_live)
		self.assertTrue(frappe.db.exists(QUEUE, new_terminal))

	def test_a_terminal_row_is_aged_from_its_last_change(self):
		# Created long ago, retried until it failed yesterday: not yet 30 days a dead row.
		name = _queue_row("Failed", 90)
		frappe.db.set_value(QUEUE, name, "modified", add_days(now_datetime(), -1), update_modified=False)
		get_controller(QUEUE).clear_old_logs(30)
		self.assertTrue(frappe.db.exists(QUEUE, name))

	def test_a_purged_row_leaves_no_version_behind(self):
		purged, kept = _queue_row("Sent", 31), _queue_row("Queued", 31)
		for name in (purged, kept):
			frappe.get_doc(
				{"doctype": "Version", "ref_doctype": QUEUE, "docname": name, "data": '{"changed": []}'}
			).insert(ignore_permissions=True)
		get_controller(QUEUE).clear_old_logs(30)
		self.assertFalse(frappe.db.exists("Version", {"ref_doctype": QUEUE, "docname": purged}))
		self.assertTrue(frappe.db.exists("Version", {"ref_doctype": QUEUE, "docname": kept}))

	def test_consent_and_messages_are_never_purged(self):
		registered = frappe.get_hooks("default_log_clearing_doctypes", app_name=APP) or {}
		self.assertEqual([dt for dt in KEPT if dt in registered], [])
		self.assertEqual([dt for dt in KEPT if hasattr(get_controller(dt), "clear_old_logs")], [])
