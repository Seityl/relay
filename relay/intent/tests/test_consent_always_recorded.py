# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""STOP is always an opt-out and START always an opt-in (#50).

Operator ruling 2026-12-07: recording consent is core compliance, and no
rule's enabled flag can switch it off. Only the confirmation REPLY is a
rule, and it ships disabled until the pharmacy approves the wording.

Before this, the opt-out was the Stop rule's side effect. With the seeded
rules disabled (#50), a customer replying STOP was never unsubscribed.

These tests drive the real inbound path (`_persist_inbound_message`). The
send path, the provider adapter and the downstream-app hooks are mocked, so
nothing can leave the site.
"""

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.compliance import send_policy
from relay.compliance.capability.vocabulary import CONSENT
from relay.install.install import DEFAULT_AUTO_REPLY_RULES
from relay.integrations.base_adapter import InboundMessage, NormalizedRecipient
from relay.intent.engine import classify_message
from relay.webhooks.handler import _persist_inbound_message

ACCOUNT = "Consent Always Recorded Test Account"
PHONE = "15550005151"
SEEDED = [rule["rule_name"] for rule in DEFAULT_AUTO_REPLY_RULES]


class TestConsentAlwaysRecorded(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.account = frappe.get_doc(
			{
				"doctype": "Relay Account",
				"account_name": ACCOUNT,
				"status": "Active",
				"channel": "Twilio",
				"allow_auto_read_receipt": 0,
			}
		).insert(ignore_permissions=True)

	def setUp(self):
		frappe.db.savepoint("consent_always_recorded")
		self.addCleanup(frappe.db.rollback, save_point="consent_always_recorded")
		# Every rule off, whatever this site's rules happen to be.
		for name in frappe.get_all("Relay Auto Reply Rule", filters={"enabled": 1}, pluck="name"):
			frappe.db.set_value("Relay Auto Reply Rule", name, "enabled", 0)
		self.sent = MagicMock(return_value={"success": True, "message_id": "stub"})
		for target, mock in (
			("relay.intent.engine.send_message", self.sent),
			("relay.webhooks.handler.get_adapter", MagicMock()),
			("relay.webhooks.handler.run_hooks", MagicMock()),
			("frappe.db.commit", MagicMock()),
		):
			patcher = patch(target, mock)
			patcher.start()
			self.addCleanup(patcher.stop)

	def _inbound(self, body):
		_persist_inbound_message(
			InboundMessage(
				provider_message_id=frappe.generate_hash(length=16),
				from_identifier=NormalizedRecipient(identifier_type="Phone", identifier_value=PHONE),
				body=body,
			),
			self.account.name,
		)
		return frappe.get_all(
			"Relay Message",
			filters={"account": self.account.name, "direction": "Incoming", "message_body": body},
			fields=["name", "contact", "thread"],
			order_by="creation desc",
			limit=1,
		)[0]

	def _consent_events(self, contact):
		return frappe.get_all(
			"Relay Consent Log",
			filters={"contact": contact},
			fields=["event_type", "source", "source_message"],
			order_by="creation asc",
		)

	def _assert_nothing_sent(self, contact):
		self.sent.assert_not_called()
		self.assertEqual(frappe.db.count("Relay Outbound Queue", {"contact": contact}), 0)
		self.assertEqual(frappe.db.count("Relay Message", {"contact": contact, "direction": "Outgoing"}), 0)

	# --- every rule disabled ----------------------------------------------

	def test_stop_with_every_rule_disabled_records_the_opt_out_and_sends_nothing(self):
		message = self._inbound("STOP")

		self.assertTrue(
			frappe.db.get_value("Relay Contact", message.contact, "is_blocked"),
			"a contact who replied STOP is still messageable",
		)
		events = self._consent_events(message.contact)
		self.assertEqual([e.event_type for e in events], ["Opt-Out"])
		self.assertEqual(events[0].source, "Inbound")
		self.assertEqual(events[0].source_message, message.name)
		self._assert_nothing_sent(message.contact)

	def test_start_after_stop_with_every_rule_disabled_records_the_opt_in(self):
		self._inbound("STOP")
		message = self._inbound("START")

		self.assertFalse(frappe.db.get_value("Relay Contact", message.contact, "is_blocked"))
		self.assertEqual([e.event_type for e in self._consent_events(message.contact)], ["Opt-Out", "Opt-In"])
		self._assert_nothing_sent(message.contact)

	def test_after_stop_can_send_refuses_on_the_consent_dimension(self):
		message = self._inbound("STOP")

		decision = send_policy.can_send(self.account.name, message.contact, "reply")

		self.assertFalse(decision.allowed, "can_send allowed a reply to a contact who replied STOP")
		self.assertEqual(decision.dimension, CONSENT, decision.reason)

	# --- the Stop rule enabled --------------------------------------------

	def test_with_the_stop_rule_enabled_the_opt_out_is_recorded_once_and_the_reply_queued(self):
		frappe.db.set_value("Relay Auto Reply Rule", "Stop / Unsubscribe", "enabled", 1)

		message = self._inbound("STOP")

		self.assertEqual(
			[e.event_type for e in self._consent_events(message.contact)],
			["Opt-Out"],
			"the opt-out was recorded more than once",
		)
		self.sent.assert_called_once()
		seeded = next(r for r in DEFAULT_AUTO_REPLY_RULES if r["rule_name"] == "Stop / Unsubscribe")
		self.assertEqual(self.sent.call_args.kwargs["message_body"], seeded["response_body"])
		self.assertEqual(frappe.db.get_value("Relay Thread", message.thread, "status"), "Closed")

	# --- a claimed message ------------------------------------------------

	def test_stop_on_a_message_an_integration_claimed_is_still_an_opt_out(self):
		"""The claim (#25) silences the RULES, never consent."""
		frappe.db.set_value("Relay Auto Reply Rule", "Stop / Unsubscribe", "enabled", 1)
		contact = frappe.get_doc(
			{
				"doctype": "Relay Contact",
				"display_name": "Consent Claimed Test",
				"identifiers": [{"identifier_type": "Phone", "identifier_value": PHONE, "is_primary": 1}],
			}
		).insert(ignore_permissions=True)
		thread = frappe.get_doc(
			{
				"doctype": "Relay Thread",
				"contact": contact.name,
				"account": self.account.name,
				"status": "Open",
			}
		).insert(ignore_permissions=True)
		message = frappe.get_doc(
			{
				"doctype": "Relay Message",
				"thread": thread.name,
				"contact": contact.name,
				"account": self.account.name,
				"direction": "Incoming",
				"status": "Delivered",
				"content_type": "text",
				"message_body": "STOP",
				"message_id": frappe.generate_hash(length=12),
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Relay Message", message.name, "handled_by", "rxflow")

		classify_message(message, frappe.get_doc("Relay Thread", thread.name), contact)

		self.assertTrue(frappe.db.get_value("Relay Contact", contact.name, "is_blocked"))
		self.assertEqual([e.event_type for e in self._consent_events(contact.name)], ["Opt-Out"])
		self._assert_nothing_sent(contact.name)

	# --- whole-message matching (#54) -------------------------------------

	def test_a_stop_with_whitespace_and_punctuation_is_an_opt_out(self):
		for body in (" stop. ", "Stop!"):
			with self.subTest(body=body):
				frappe.db.savepoint("each_body")
				message = self._inbound(body)
				self.assertTrue(frappe.db.get_value("Relay Contact", message.contact, "is_blocked"))
				self.assertEqual([e.event_type for e in self._consent_events(message.contact)], ["Opt-Out"])
				frappe.db.rollback(save_point="each_body")

	def test_an_ordinary_message_containing_a_keyword_is_not_an_opt_out(self):
		"""#54 ruling: only the WHOLE message is a consent keyword. Before,
		substring scoring unsubscribed the patient who wrote "don't stop my
		refill", and they silently stopped getting prescription messages."""
		for body in ("don't stop my refill", "cancel my appointment"):
			with self.subTest(body=body):
				message = self._inbound(body)
				self.assertFalse(frappe.db.get_value("Relay Contact", message.contact, "is_blocked"))
				self.assertEqual(self._consent_events(message.contact), [])
