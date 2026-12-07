# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from relay.retention import purge

#: No send will happen for these again on its own. A Failed row has used up its retries and is
#: re-queued only by a person (relay.queue.outbound_queue.retry_failed).
TERMINAL_STATUSES = ("Sent", "Failed", "Refused", "Cancelled")


class RelayOutboundQueue(Document):
	@staticmethod
	def clear_old_logs(days=30):
		"""Core Log Settings: a row is purged `days` after it last changed, and only once terminal.
		Queued and Pending rows are kept at any age."""
		purge("Relay Outbound Queue", days, age_field="modified", statuses=TERMINAL_STATUSES)
