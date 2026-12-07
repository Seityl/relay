# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

from frappe.model.document import Document

from relay.retention import purge


class RelayWebhookLog(Document):
	@staticmethod
	def clear_old_logs(days=30):
		"""Core Log Settings: a received payload is kept `days` from receipt, whatever its status."""
		purge("Relay Webhook Log", days)
