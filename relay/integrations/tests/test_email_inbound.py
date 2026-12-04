# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Inbound email becomes a Relay thread and message (Seityl/relay#36)."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.integrations import email_inbound
from relay.integrations.tests._email_fixtures import email_account, isolate_email_accounts

SENDER = "Pat Customer <pat-inbound-36@example.com>"


def _communication(name="COMM-INBOUND-36", sender=SENDER, sent_or_received="Received"):
	return frappe._dict(
		name=name,
		sent_or_received=sent_or_received,
		sender=sender,
		subject="Where is my order",
		content="plain",
		content_html="<p>plain</p>",
		content_type="HTML",
		reference_doctype="",
		reference_name="",
	)


class TestInboundEmail(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("email_inbound_test")
		self.addCleanup(frappe.db.rollback, save_point="email_inbound_test")
		isolate_email_accounts()
		self.account = email_account("Inbound Test Email Account", default_out=1, sender="shop-inbound-36@rxflow.dev")

	def _incoming(self, name="COMM-INBOUND-36"):
		return frappe.get_all(
			"Relay Message", filters={"email_message_id": name, "direction": "Incoming"}, fields=["*"]
		)

	def test_a_received_email_becomes_a_message_on_the_email_account(self):
		email_inbound.handle_inbound_email(_communication())
		rows = self._incoming()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].account, self.account)
		self.assertEqual(rows[0].subject, "Where is my order")
		self.assertEqual(rows[0].content_type, "html")
		contact = frappe.get_doc("Relay Contact", rows[0].contact)
		self.assertEqual(contact.display_name, "Pat Customer")
		self.assertEqual(contact.get_identifier("Email").identifier_value, "pat-inbound-36@example.com")

	def test_the_same_communication_twice_makes_one_message(self):
		email_inbound.handle_inbound_email(_communication())
		email_inbound.handle_inbound_email(_communication())
		self.assertEqual(len(self._incoming()), 1)

	def test_an_email_the_site_sent_is_ignored(self):
		email_inbound.handle_inbound_email(_communication(sent_or_received="Sent"))
		self.assertEqual(self._incoming(), [])

	def test_mail_from_the_relay_senders_own_address_is_ignored(self):
		email_inbound.handle_inbound_email(_communication(sender="shop-inbound-36@rxflow.dev"))
		self.assertEqual(self._incoming(), [])

	def test_mail_from_a_frappe_email_account_address_is_ignored(self):
		with patch.object(email_inbound.frappe, "get_all", side_effect=self._own_lists):
			self.assertTrue(email_inbound._is_own_address("Own@Example.com"))

	def _own_lists(self, doctype, **kwargs):
		return ["own@example.com"] if doctype == "Email Account" else []

	def test_without_an_active_email_account_nothing_is_created_and_it_is_logged(self):
		with (
			patch.object(email_inbound, "get_account_for_provider", return_value=None),
			patch.object(email_inbound.frappe, "log_error") as log,
		):
			email_inbound.handle_inbound_email(_communication())
		self.assertEqual(self._incoming(), [])
		log.assert_called_once()

	def test_a_failure_inside_is_logged_not_raised(self):
		with (
			patch("relay.relay.doctype.relay_contact.relay_contact.RelayContact.get_or_create", side_effect=RuntimeError("x")),
			patch.object(email_inbound.frappe, "log_error") as log,
		):
			email_inbound.handle_inbound_email(_communication())  # must not raise
		log.assert_called_once()

	def test_address_parsing(self):
		self.assertEqual(email_inbound._extract_email("A B <A.B@X.com>"), "a.b@x.com")
		self.assertEqual(email_inbound._extract_email("plain@x.com"), "plain@x.com")
		self.assertEqual(email_inbound._extract_email("no address"), "")
		self.assertEqual(email_inbound._extract_name("A B <a@x.com>"), "A B")
		self.assertEqual(email_inbound._extract_name("a@x.com"), "")

	def test_the_hook_is_registered_on_communication_after_insert(self):
		hooks = frappe.get_hooks("doc_events", {}).get("Communication", {})
		self.assertIn("relay.integrations.email_inbound.handle_inbound_email", str(hooks.get("after_insert")))
