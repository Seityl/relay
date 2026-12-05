# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.utils import FrappeTestCase


class TestRelayAccount(FrappeTestCase):
	pass


class TestAccountForProvider(IntegrationTestCase):
	"""get_account_for_provider (Seityl/relay#36): a channel's own account, not the site default."""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("account_for_provider")
		self.addCleanup(frappe.db.rollback, save_point="account_for_provider")

	def test_none_when_the_provider_has_no_active_account(self):
		from relay.relay.doctype.relay_account.relay_account import get_account_for_provider

		self.assertIsNone(get_account_for_provider("No Such Provider"))

	def test_the_flagged_default_wins_and_inactive_is_ignored(self):
		from relay.integrations.tests._email_fixtures import email_account, isolate_email_accounts
		from relay.relay.doctype.relay_account.relay_account import get_account_for_provider

		isolate_email_accounts()
		email_account("Prov Plain", default_out=0)
		flagged = email_account("Prov Default", default_out=1)
		email_account("Prov Inactive", status="Inactive", default_out=1)
		self.assertEqual(get_account_for_provider("Email", "outgoing"), flagged)

	def test_incoming_uses_the_incoming_flag(self):
		from relay.integrations.tests._email_fixtures import email_account, isolate_email_accounts
		from relay.relay.doctype.relay_account.relay_account import get_account_for_provider

		isolate_email_accounts()
		email_account("Prov Out", default_out=1)
		incoming = email_account("Prov In", default_in=1)
		self.assertEqual(get_account_for_provider("Email", "incoming"), incoming)

	def test_an_account_on_a_disabled_channel_is_not_returned(self):
		"""Seityl/relay#38, finding L7: a disabled channel sends nothing, so its accounts are not offered."""
		from relay.integrations.tests._email_fixtures import (
			email_account,
			email_channel,
			isolate_email_accounts,
		)
		from relay.relay.doctype.relay_account.relay_account import get_account_for_provider

		isolate_email_accounts()
		flagged = email_account("Prov On Disabled Channel", default_out=1)
		self.assertEqual(get_account_for_provider("Email", "outgoing"), flagged)

		frappe.db.set_value("Relay Channel", email_channel(), "enabled", 0)
		self.assertIsNone(get_account_for_provider("Email", "outgoing"))
