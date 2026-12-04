# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Honest status for email sent through Relay.

Relay's Email adapter hands the mail to Frappe's Email Queue and Relay marks the
message Accepted, which only means "Frappe has it". Whether it left, or failed,
is the Email Queue's to say. Frappe changes a queue row's status with a direct
update (no document event fires), so Relay asks on its scheduler tick: every
outgoing message still Accepted that carries a Message-ID is looked up in the
Email Queue and moved to Sent (the queue sent it) or Failed (the queue errored).
Anything else is left alone; a terminal status never regresses.
"""

import frappe

from relay.hooks_registry import run_hooks

LOOKBACK_DAYS = 7
BATCH = 200
# Email Queue status -> Relay Message status. Sending / Not Sent / Partially Sent are not final.
QUEUE_TO_MESSAGE = {"Sent": "Sent", "Error": "Failed"}
MOVABLE_FROM = ("Pending", "Accepted")


def reconcile_email_statuses() -> dict:
	"""Move Accepted email messages to what the Email Queue says. Returns counts."""
	since = frappe.utils.add_days(frappe.utils.now_datetime(), -LOOKBACK_DAYS)
	rows = frappe.get_all(
		"Relay Message",
		filters={
			"direction": "Outgoing",
			"status": ["in", list(MOVABLE_FROM)],
			"email_message_id": ["is", "set"],
			"modified": [">", since],
		},
		fields=["name", "email_message_id"],
		order_by="modified asc",
		limit=BATCH,
	)
	counts = {"checked": len(rows), "sent": 0, "failed": 0}
	for row in rows:
		outcome = apply_queue_status(row.name, row.email_message_id)
		if outcome:
			counts[outcome] += 1
	return counts


def apply_queue_status(message_name: str, email_message_id: str) -> str | None:
	"""Apply the Email Queue's verdict to one Relay Message. Returns 'sent', 'failed' or None."""
	queue = frappe.db.get_value(
		"Email Queue",
		{"message_id": ["in", _id_variants(email_message_id)]},
		["status", "error"],
		as_dict=True,
	)
	target = QUEUE_TO_MESSAGE.get(queue.status) if queue else None
	if not target:
		return None

	current = frappe.db.get_value("Relay Message", message_name, "status")
	if current not in MOVABLE_FROM:
		return None  # already settled by something else; never regress it

	updates = {"status": target}
	if target == "Sent":
		updates["sent_at"] = frappe.utils.now()
	else:
		updates["error_log"] = (queue.error or "Frappe's Email Queue reported an error")[:1000]
	frappe.db.set_value("Relay Message", message_name, updates, update_modified=True)

	try:
		run_hooks("message_status", frappe.get_doc("Relay Message", message_name))
	except Exception:
		frappe.log_error(title="Relay Email Status Hook Failed")
	return target.lower()


def _id_variants(message_id: str) -> list[str]:
	bare = message_id.strip("<> \t\n")
	return list({message_id, bare, f"<{bare}>"})
