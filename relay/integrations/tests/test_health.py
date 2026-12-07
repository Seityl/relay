# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Channel health checks (Seityl/relay#34): the adapter probe, the default for
channels that cannot probe, the account-level resolver and the API gate."""

import unittest
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from relay.integrations.base_adapter import BaseChannelAdapter, HealthResult
from relay.integrations.meta_cloud_api import MetaCloudAPIAdapter


class _Account:
	name = "Health Test Account"
	phone_number_id = "123456789012345"

	def __init__(self, token="test-token", phone_id="123456789012345"):
		self._token = token
		self.phone_number_id = phone_id

	def get_access_token(self):
		return self._token

	def get_api_base_url(self):
		return "https://graph.facebook.com/v20.0"


class TestMetaCheckHealth(unittest.TestCase):
	def _adapter(self, **kw):
		return MetaCloudAPIAdapter(_Account(**kw))

	def test_http_200_is_ok(self):
		with patch(
			"relay.integrations.meta_cloud_api.requests.get", return_value=MagicMock(status_code=200)
		) as get:
			result = self._adapter().check_health()
		self.assertEqual(result.status, "OK")
		self.assertIn("123456789012345", get.call_args[0][0])
		self.assertEqual(get.call_args[1]["headers"]["Authorization"], "Bearer test-token")

	def test_other_http_status_is_failed_with_the_code(self):
		with patch("relay.integrations.meta_cloud_api.requests.get", return_value=MagicMock(status_code=401)):
			result = self._adapter().check_health()
		self.assertEqual(result.status, "Failed")
		self.assertIn("401", result.message)

	def test_network_error_is_failed_not_raised(self):
		with patch(
			"relay.integrations.meta_cloud_api.requests.get", side_effect=requests.ConnectionError("boom")
		):
			result = self._adapter().check_health()
		self.assertEqual(result.status, "Failed")
		self.assertIn("boom", result.message)

	def test_missing_phone_id_is_failed_without_any_request(self):
		with patch("relay.integrations.meta_cloud_api.requests.get") as get:
			result = self._adapter(phone_id=None).check_health()
		self.assertEqual(result.status, "Failed")
		get.assert_not_called()

	def test_missing_token_is_failed_without_any_request(self):
		with patch("relay.integrations.meta_cloud_api.requests.get") as get:
			result = self._adapter(token="").check_health()
		self.assertEqual(result.status, "Failed")
		get.assert_not_called()


class TestBaseDefault(unittest.TestCase):
	def test_a_channel_without_a_probe_reports_unknown_not_healthy(self):
		class _Bare(BaseChannelAdapter):
			def send(self, queue_doc):
				return ""

			def parse_inbound_webhook(self, *a, **k):
				return None

			def map_status(self, provider_status):
				return None

		result = _Bare(MagicMock()).check_health()
		self.assertEqual(result, HealthResult("Unknown", "This channel does not support health checks"))


class TestAccountHealth(IntegrationTestCase):
	def test_unknown_account_is_failed(self):
		from relay.integrations.health import check_account_health

		result = check_account_health("No Such Relay Account")
		self.assertEqual(result.status, "Failed")

	def test_empty_account_name_is_failed(self):
		from relay.integrations.health import check_account_health

		self.assertEqual(check_account_health("").status, "Failed")

	def test_existing_account_resolves_through_the_adapter(self):
		from relay.integrations.health import check_account_health

		name = frappe.db.get_value("Relay Account", {"status": "Active"}, "name")
		if not name:
			self.skipTest("no active Relay Account on this site")
		with patch("relay.integrations.health.get_adapter") as get_adapter:
			get_adapter.return_value.check_health.return_value = HealthResult("OK", "fine")
			result = check_account_health(name)
		self.assertEqual(result, HealthResult("OK", "fine"))

	def test_an_adapter_that_cannot_be_built_is_failed_not_raised(self):
		from relay.integrations.health import check_account_health

		name = frappe.db.get_value("Relay Account", {"status": "Active"}, "name")
		if not name:
			self.skipTest("no active Relay Account on this site")
		with patch("relay.integrations.health.get_adapter", side_effect=Exception("no token")):
			result = check_account_health(name)
		self.assertEqual(result.status, "Failed")
		self.assertIn("no token", result.message)


class TestHealthApiGate(IntegrationTestCase):
	def test_a_user_who_cannot_read_the_account_is_refused(self):
		from relay.api.health import check_account

		name = frappe.db.get_value("Relay Account", {}, "name")
		if not name:
			self.skipTest("no Relay Account on this site")
		user = "test-relay-health-nobody@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "nobody", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(user)
		self.assertRaises(frappe.PermissionError, check_account, name)

	def test_administrator_gets_the_result_shape(self):
		from relay.api.health import check_account

		name = frappe.db.get_value("Relay Account", {}, "name")
		if not name:
			self.skipTest("no Relay Account on this site")
		frappe.set_user("Administrator")
		with patch("relay.api.health.check_account_health", return_value=HealthResult("OK", "fine")):
			self.assertEqual(
				check_account(name), {"account": name, "status": "OK", "message": "fine", "capabilities": []}
			)
