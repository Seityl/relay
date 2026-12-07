"""Purging old rows for core Log Settings (#42).

Core's Log Settings calls `clear_old_logs(days)` daily on every doctype registered in
`default_log_clearing_doctypes` whose controller implements it. Core's own log doctypes do
it with one bulk delete; relay's logs track changes, so a bulk delete of the rows alone
would orphan their Version and Comment rows. `purge` deletes those with the rows.

Nothing links to Relay Webhook Log or Relay Outbound Queue rows, and neither has a child
table; an Error Log's reference to a webhook log is cleared by core's own retention.
"""

import frappe
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now

BATCH = 1000


def purge(
	doctype: str, days: int, age_field: str = "creation", statuses: tuple[str, ...] | None = None
) -> int:
	"""Delete `doctype` rows whose `age_field` is older than `days`, and the Version and
	Comment rows that belong to them. `statuses` limits it to rows in those statuses.
	Returns how many rows were deleted.
	"""
	table = frappe.qb.DocType(doctype)
	condition = table[age_field] < (Now() - Interval(days=days))
	if statuses:
		condition &= table.status.isin(statuses)
	deleted = 0
	while names := frappe.qb.from_(table).select(table.name).where(condition).limit(BATCH).run(pluck=True):
		frappe.db.delete("Version", {"ref_doctype": doctype, "docname": ("in", names)})
		frappe.db.delete("Comment", {"reference_doctype": doctype, "reference_name": ("in", names)})
		frappe.db.delete(doctype, {"name": ("in", names)})
		deleted += len(names)
	return deleted
