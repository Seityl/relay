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

Two properties keep that honest (Seityl/relay#38, finding M8):

- Only messages the Email Queue has already settled are selected (an indexed
  equality join on the bare id), so every row taken moves. Before #38 the 200 oldest Accepted rows were taken whatever their
  queue said; rows still Not Sent (or with no queue row) were never modified,
  stayed oldest, and once there were 200 of them nothing behind them was ever
  reconciled. There is no look-back window either: a message untouched for a
  week was previously never looked at again, silently.
- A message still unsettled STUCK_AFTER_HOURS after it was created is reported
  once, as an Error Log on the message. It keeps its status: Relay does not know
  what happened to it, and an alert is not a verdict.
"""

import frappe
from frappe.query_builder.functions import Count

from relay.hooks_registry import run_hooks

BATCH = 200
# Email Queue status -> Relay Message status. Sending / Not Sent / Partially Sent are not final.
QUEUE_TO_MESSAGE = {"Sent": "Sent", "Error": "Failed"}
MOVABLE_FROM = ("Pending", "Accepted")
STUCK_AFTER_HOURS = 24
STUCK_TITLE = "Relay Email Not Settled"
# At most this many per-message alerts per tick; the rest of that tick's stuck
# messages get one summary entry and their own alerts on later ticks. A site
# with a backlog would otherwise write one Error Log per message in one tick.
ALERT_CAP = 20
STUCK_SUMMARY_TITLE = "Relay Email Not Settled: more waiting"


def reconcile_email_statuses() -> dict:
	"""Move settled email messages to what the Email Queue says; report stuck ones. Returns counts."""
	rows = _settled_messages(BATCH)
	counts = {"checked": len(rows), "sent": 0, "failed": 0, "alerted": 0}
	for row in rows:
		outcome = apply_queue_status(row.name, row.email_message_id)
		if outcome:
			counts[outcome] += 1

	# A full batch may have left settled messages for the next tick; they are
	# not stuck, so nothing is reported until the settled backlog is drained.
	if len(rows) < BATCH:
		counts["alerted"] = alert_stuck_messages()
	return counts


def _settled_messages(limit: int) -> list:
	"""Outgoing messages still Pending/Accepted whose Email Queue row is final, oldest first.

	A join, because only a join can filter on the queue's status before the limit
	is applied. It is a plain equality on the id so that Email Queue is read
	through its message_id index (one lookup per message): since #38 Relay and
	the Email Queue both hold the bare id. Before #38 both held '<id>', which is
	equal too; but the message's copy was usually sanitised to '' on save, and
	such a message can only be reported, by alert_stuck_messages.
	"""
	message, queue = frappe.qb.DocType("Relay Message"), frappe.qb.DocType("Email Queue")
	return (
		frappe.qb.from_(message)
		.join(queue)
		.on(queue.message_id == message.email_message_id)
		.select(message.name, message.email_message_id, message.modified)
		.distinct()
		.where(message.direction == "Outgoing")
		.where(message.status.isin(MOVABLE_FROM))
		.where(message.email_message_id.notnull() & (message.email_message_id != ""))
		.where(queue.status.isin(list(QUEUE_TO_MESSAGE)))
		.orderby(message.modified)
		.limit(limit)
		.run(as_dict=True)
	)


def alert_stuck_messages() -> int:
	"""Report, once each, email messages unsettled STUCK_AFTER_HOURS after creation.

	Returns how many messages were alerted individually: at most ALERT_CAP per
	tick. If more are waiting, one STUCK_SUMMARY_TITLE entry says how many and
	names the oldest; they are alerted individually on later ticks.

	An email message is one sent from an account on an Email channel, whether or
	not it carries a Message-ID: a message that never got one (its send never
	ran), or lost it (before #38 a bracketed id was sanitised to '' on save), can
	never be reconciled and is exactly the case that must not stay silent.
	"""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-STUCK_AFTER_HOURS)
	message, log = frappe.qb.DocType("Relay Message"), frappe.qb.DocType("Error Log")
	account, channel = frappe.qb.DocType("Relay Account"), frappe.qb.DocType("Relay Channel")
	email_accounts = (
		frappe.qb.from_(account)
		.join(channel)
		.on(channel.name == account.channel)
		.select(account.name)
		.where(channel.provider == "Email")
	)
	already = (
		frappe.qb.from_(log)
		.select(log.reference_name)
		.where((log.method == STUCK_TITLE) & (log.reference_doctype == "Relay Message"))
		.where(log.reference_name.notnull())  # a NULL here would make NOT IN match nothing
	)
	unalerted = (
		frappe.qb.from_(message)
		.where(message.direction == "Outgoing")
		.where(message.status.isin(MOVABLE_FROM))
		.where(message.account.isin(email_accounts))
		.where(message.creation < cutoff)
		.where(message.name.notin(already))
	)
	stuck = (
		unalerted.select(message.name, message.status, message.email_message_id, message.creation)
		.orderby(message.creation)
		.limit(ALERT_CAP + 1)
		.run(as_dict=True)
	)
	if len(stuck) > ALERT_CAP:
		stuck = stuck[:ALERT_CAP]
		total = unalerted.select(Count("*")).run()[0][0]
		frappe.log_error(
			title=STUCK_SUMMARY_TITLE,
			message=(
				f"{total} email messages have been unsettled for more than {STUCK_AFTER_HOURS} hours "
				f"and not yet reported. {ALERT_CAP} are reported individually this tick under "
				f"'{STUCK_TITLE}'; the other {total - ALERT_CAP} will be on later ticks. "
				"Check the Email Queue and the outgoing email account."
			),
		)
	for row in stuck:
		queue_status = row.email_message_id and frappe.db.get_value(
			"Email Queue", {"message_id": ["in", _id_variants(row.email_message_id)]}, "status"
		)
		frappe.log_error(
			title=STUCK_TITLE,
			message=(
				f"Relay Message {row.name} has been {row.status} since it was created at {row.creation}, "
				f"more than {STUCK_AFTER_HOURS} hours. Message-ID: {row.email_message_id or 'none'}; "
				f"Email Queue row: {queue_status or 'none found'}. Its status is left as it is; "
				"check the Email Queue and the outgoing email account."
			),
			reference_doctype="Relay Message",
			reference_name=row.name,
		)
	return len(stuck)


def apply_queue_status(message_name: str, email_message_id: str) -> str | None:
	"""Apply the Email Queue's verdict to one Relay Message. Returns 'sent', 'failed' or None."""
	# Only a final row is a verdict; if a message somehow has several queue rows,
	# the newest final one speaks for it.
	queue = frappe.db.get_value(
		"Email Queue",
		{"message_id": ["in", _id_variants(email_message_id)], "status": ["in", list(QUEUE_TO_MESSAGE)]},
		["status", "error"],
		as_dict=True,
		order_by="modified desc",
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
	"""Every stored form of one id. Since #38 Relay and the Email Queue both hold the
	bare id; rows queued earlier hold '<id>' in the Email Queue."""
	bare = message_id.strip("<> \t\n")
	return list({message_id, bare, f"<{bare}>"})
