# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Health API for Relay accounts."""

import frappe
from frappe import _

from relay.integrations.health import check_account_health


@frappe.whitelist()
def check_account(account: str = "") -> dict:
	"""Whether a Relay Account can reach its provider: {status, message}."""
	if not account:
		account = (
			frappe.db.get_value("Relay Account", {"is_default_outgoing": 1, "status": "Active"}, "name") or ""
		)
	if account and not frappe.has_permission("Relay Account", "read", account):
		frappe.throw(_("Not permitted to read this account"), frappe.PermissionError)
	result = check_account_health(account)
	return {"account": account, "status": result.status, "message": result.message}
