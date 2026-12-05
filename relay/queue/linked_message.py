# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Which Relay Message a queue row sends (Seityl/relay#38, finding M3).

A queue row links its message in ``relay_message``, set when the row is
queued. Rows queued before that field existed carry no link; for them the old
lookup -- the newest Pending outgoing message on the row's thread -- is the
only clue, and it is wrong whenever two messages wait on one thread. It is kept
for those rows alone, and every use of it is logged so the residue is visible.

Only frappe is imported here: the queue and the channel adapters both need
this, and an adapter must not import the queue (the queue imports the adapters).
"""

import frappe

logger = frappe.logger("relay.queue.linked_message")


def linked_message(queue_doc) -> str | None:
	"""Name of the Relay Message this queue row sends, or None."""
	name = queue_doc.get("relay_message")
	if name and isinstance(name, str):
		return name

	if not queue_doc.thread or not isinstance(queue_doc.thread, str):
		return None

	guess = frappe.get_all(
		"Relay Message",
		filters={"thread": queue_doc.thread, "direction": "Outgoing", "status": "Pending"},
		pluck="name",
		order_by="creation desc",
		limit=1,
	)
	logger.warning(
		"Relay Outbound Queue %s has no relay_message link (queued before #38); "
		"fell back to the newest Pending message on thread %s: %s",
		queue_doc.name,
		queue_doc.thread,
		guess[0] if guess else "none found",
	)
	return guess[0] if guess else None
