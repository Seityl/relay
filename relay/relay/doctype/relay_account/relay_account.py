# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Account controller."""

import frappe
from frappe.model.document import Document


class RelayAccount(Document):
	"""A configured messaging channel account."""

	def validate(self):
		if not self.api_url:
			self.api_url = "https://graph.facebook.com"
		if not self.api_version:
			self.api_version = "v20.0"

	def get_access_token(self) -> str:
		"""Return decrypted access token."""
		return self.get_password("access_token")

	def get_app_secret(self) -> str:
		"""Return decrypted app secret for webhook validation."""
		return self.get_password("app_secret")

	def get_api_base_url(self) -> str:
		"""Return provider API base URL."""
		return f"{self.api_url.rstrip('/')}/{self.api_version}"


@frappe.whitelist()
def get_default_account(direction: str = "outgoing") -> str | None:
	"""Return name of the default account for the given direction."""
	field = "is_default_incoming" if direction == "incoming" else "is_default_outgoing"
	return frappe.db.get_value(
		"Relay Account",
		{field: 1, "status": "Active"},
		"name",
	)


def get_account_for_provider(provider: str, direction: str = "outgoing") -> str | None:
	"""Name of the Active account on an enabled channel of this provider.

	The global default account is one account for the whole site, which on a site
	that also runs WhatsApp is a WhatsApp account. Callers that need a specific
	channel (email, SMS) ask for it by provider. The account flagged default for
	the direction wins; otherwise the oldest Active one.
	"""
	from frappe.query_builder import Order

	flag = "is_default_incoming" if direction == "incoming" else "is_default_outgoing"
	account, channel = frappe.qb.DocType("Relay Account"), frappe.qb.DocType("Relay Channel")
	rows = (
		frappe.qb.from_(account)
		.join(channel)
		.on(channel.name == account.channel)
		.select(account.name)
		.where((channel.provider == provider) & (channel.enabled == 1) & (account.status == "Active"))
		.orderby(account[flag], order=Order.desc)
		.orderby(account.creation)
		.limit(1)
		.run()
	)
	return rows[0][0] if rows else None
