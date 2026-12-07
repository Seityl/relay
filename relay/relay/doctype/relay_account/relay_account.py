# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Account controller."""

import json

import frappe
from frappe.model.document import Document


class RelayAccount(Document):
	"""A configured messaging channel account."""

	def validate(self):
		if not self.api_url:
			self.api_url = "https://graph.facebook.com"
		if not self.api_version:
			self.api_version = "v20.0"
		if self._provider() == "Twilio":
			self._validate_twilio_credentials()

	def _provider(self) -> str:
		if not self.channel:
			return ""
		return frappe.get_cached_value("Relay Channel", self.channel, "provider") or ""

	def _validate_twilio_credentials(self):
		"""Refuse a malformed Account SID or Auth Token on save (#49).

		Here rather than in a service because it must hold on every write path
		(Desk, REST, import), which is what a controller is for. The token is
		checked only when set or changed: a stored one reads back masked
		(`*****`), and validate() runs before Frappe encrypts a new one.
		"""
		from relay.compliance.capability.credentials import twilio_credential_problems

		credentials = self.credentials or {}
		if isinstance(credentials, str):
			try:
				credentials = json.loads(credentials)
			except ValueError:
				credentials = None
		if not isinstance(credentials, dict):
			frappe.throw(
				'Credentials must be a JSON object such as {"account_sid": "AC..."}.',
				title="Invalid Twilio credentials",
			)
		sid = credentials.get("account_sid")
		token = (
			self.access_token if self.access_token and not self.is_dummy_password(self.access_token) else None
		)
		problems = twilio_credential_problems(None if sid is None else str(sid), token)
		if problems:
			frappe.throw("<br>".join(problems), title="Invalid Twilio credentials")

	@property
	def inbound_webhook_url(self) -> str:
		"""The URL to paste into the Twilio sender's webhook (virtual field, #49).

		Built by the same helper as the StatusCallback relay sends, so an
		operator copies the encoded URL instead of hand-typing the account name.
		"""
		if not self.name or self.is_new() or self._provider() != "Twilio":
			return ""
		from relay.integrations.twilio_adapter import webhook_url

		return webhook_url(self.name)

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
	"""Name of the Active account on a channel of this provider.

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
		.where((channel.provider == provider) & (account.status == "Active"))
		.orderby(account[flag], order=Order.desc)
		.orderby(account.creation)
		.limit(1)
		.run()
	)
	return rows[0][0] if rows else None
