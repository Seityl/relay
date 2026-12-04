# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Account-level health checks: resolve the adapter, ask it, never raise."""

import frappe

from relay.integrations.base_adapter import HealthResult
from relay.integrations.registry import get_adapter


def check_account_health(account: str) -> HealthResult:
	"""Return the health of one Relay Account."""
	if not account or not frappe.db.exists("Relay Account", account):
		return HealthResult("Failed", f"Relay Account {account!r} does not exist")

	doc = frappe.get_doc("Relay Account", account)
	provider = frappe.db.get_value("Relay Channel", doc.channel, "provider") if doc.channel else None
	if not provider:
		return HealthResult("Failed", "The account has no channel")

	try:
		adapter = get_adapter(provider, doc)
	except Exception as e:
		# An adapter that cannot even be built (e.g. no token stored) is a
		# configuration failure of the account, not a crash of the check.
		return HealthResult("Failed", f"Account is not configured: {e}")
	return adapter.check_health()
