# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.utils import FrappeTestCase


class TestRelayAccount(FrappeTestCase):
	pass


GOOD_SID = "AC" + "0123456789abcdef" * 2
GOOD_TOKEN = "0123456789abcdef" * 2


def _twilio_account(name, sid=GOOD_SID, token=GOOD_TOKEN, channel="Twilio"):
	doc = {
		"doctype": "Relay Account",
		"account_name": name,
		"status": "Inactive",
		"channel": channel,
		"identifier_value": "17675550000",
	}
	if sid is not None:
		doc["credentials"] = json.dumps({"account_sid": sid})
	if token is not None:
		doc["access_token"] = token
	return frappe.get_doc(doc)


class TestTwilioCredentialsOnSave(IntegrationTestCase):
	"""#49: a malformed Twilio SID or Auth Token is refused on save, by name,
	without the value -- Desk and REST both go through validate()."""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("twilio_credentials")
		self.addCleanup(frappe.db.rollback, save_point="twilio_credentials")

	def test_a_well_formed_sid_and_token_save(self):
		doc = _twilio_account("Creds Good").insert(ignore_permissions=True)
		self.assertEqual(doc.get_access_token(), GOOD_TOKEN)

	def test_the_placeholder_sid_is_refused_by_name_without_its_value(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			_twilio_account("Creds Placeholder", sid="AC…").insert(ignore_permissions=True)
		message = str(raised.exception)
		self.assertIn("Account SID", message)
		self.assertIn("AC followed by 32 hexadecimal", message)
		self.assertNotIn("AC…", message)

	def test_a_malformed_token_is_refused_by_name_without_its_value(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			_twilio_account("Creds Bad Token", token="test-auth-token").insert(ignore_permissions=True)
		message = str(raised.exception)
		self.assertIn("Auth Token", message)
		self.assertNotIn("test-auth-token", message)

	def test_an_unchanged_token_is_not_re_checked_on_save(self):
		"""The token is checked when set or changed. A stored token reads back
		masked, so a save that does not touch it must not be refused."""
		from frappe.utils.password import set_encrypted_password

		doc = _twilio_account("Creds Legacy").insert(ignore_permissions=True)
		set_encrypted_password("Relay Account", doc.name, "legacy-non-hex", "access_token")
		doc = frappe.get_doc("Relay Account", doc.name)
		doc.status = "Active"
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Relay Account", doc.name, "status"), "Active")

	def test_other_channels_are_not_held_to_twilio_shapes(self):
		from relay.integrations.tests._email_fixtures import email_channel

		doc = _twilio_account("Creds Email", sid="not-a-sid", token="smtp-secret", channel=email_channel())
		doc.insert(ignore_permissions=True)
		self.assertTrue(frappe.db.exists("Relay Account", doc.name))
