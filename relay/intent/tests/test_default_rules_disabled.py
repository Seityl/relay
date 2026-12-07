# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Install-seeded auto-reply rules ship disabled (#50).

Operator ruling 2026-12-07: each pharmacy enables and edits the rules it
wants. Live, an inbound WhatsApp "hello" auto-queued the seeded Greeting
reply that nobody at the pharmacy had approved.
"""

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from relay.install.install import DEFAULT_AUTO_REPLY_RULES, seed_default_auto_reply_rules
from relay.intent.engine import classify_message
from relay.patches import disable_default_auto_reply_rules

SEEDED = [rule["rule_name"] for rule in DEFAULT_AUTO_REPLY_RULES]
ACCOUNT = "Default Rules Disabled Test Account"


def _fresh_seed():
	"""Replace this site's seeded rules with what the seeder creates today.

	The seeder skips rule names that already exist, so the seeded rows are
	deleted first -- by name, through the ORM. Callers run inside a
	savepoint that is rolled back, so the site's own rows come back.
	"""
	for name in SEEDED:
		if frappe.db.exists("Relay Auto Reply Rule", name):
			frappe.delete_doc("Relay Auto Reply Rule", name, ignore_permissions=True, force=True)
	with patch("frappe.db.commit"):
		seed_default_auto_reply_rules()


class TestDefaultRulesDisabled(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.contact = frappe.get_doc(
			{
				"doctype": "Relay Contact",
				"display_name": "Default Rules Disabled Test",
				"identifiers": [
					{
						"identifier_type": "Phone",
						"identifier_value": "15550005050",
						"is_primary": 1,
					}
				],
			}
		).insert(ignore_permissions=True)
		cls.account = frappe.get_doc(
			{
				"doctype": "Relay Account",
				"account_name": ACCOUNT,
				"status": "Active",
				"channel": "Twilio",
			}
		).insert(ignore_permissions=True)

	def setUp(self):
		# Rolled back per test: the tests below delete, reseed and edit the
		# site's seeded rules, and none of that may leak.
		frappe.db.savepoint("default_rules_disabled")
		self.addCleanup(frappe.db.rollback, save_point="default_rules_disabled")

	# --- (a) the seeder ---------------------------------------------------

	def test_the_seeder_creates_every_rule_disabled(self):
		_fresh_seed()

		for name in SEEDED:
			self.assertTrue(frappe.db.exists("Relay Auto Reply Rule", name), f"{name} was not seeded")
		enabled = frappe.get_all(
			"Relay Auto Reply Rule", filters={"name": ["in", SEEDED], "enabled": 1}, pluck="name"
		)
		self.assertEqual(enabled, [], f"the seeder enabled rules nobody approved: {enabled}")

	def test_the_seeder_seeds_only_generic_rules(self):
		"""#52: a consuming app seeds its own rules; relay's are generic."""
		self.assertEqual(
			sorted(SEEDED),
			sorted(
				[
					"Stop / Unsubscribe",
					"Start / Resubscribe",
					"Greeting",
					"Help Request",
					"Complaint / Issue",
					"Fallback",
				]
			),
		)

	def test_the_seeder_syncs_relay_s_intents_before_linking_rules_to_them(self):
		"""#52: install runs after_install BEFORE sync_fixtures, so the seeder
		syncs relay's own fixtures first -- otherwise a rule's intent Link
		points at a row that does not exist yet."""
		calls = []
		with patch(
			"relay.install.install.sync_fixtures", side_effect=lambda app: calls.append(("sync", app))
		):
			_fresh_seed()
		self.assertEqual(calls, [("sync", "relay")])
		for rule in DEFAULT_AUTO_REPLY_RULES:
			if rule.get("intent"):
				self.assertTrue(frappe.db.exists("Relay Intent", rule["intent"]), rule["intent"])

	# --- (b) a fresh seed replies to nothing ------------------------------

	def test_a_greeting_on_a_fresh_seed_queues_no_reply(self):
		_fresh_seed()
		thread = frappe.get_doc(
			{
				"doctype": "Relay Thread",
				"contact": self.contact.name,
				"account": self.account.name,
				"status": "Open",
			}
		).insert(ignore_permissions=True)
		held = frappe.get_doc("Relay Thread", thread.name)
		message = frappe.get_doc(
			{
				"doctype": "Relay Message",
				"thread": thread.name,
				"contact": self.contact.name,
				"account": self.account.name,
				"direction": "Incoming",
				"status": "Delivered",
				"content_type": "text",
				"message_body": "hello",
				"message_id": frappe.generate_hash(length=12),
			}
		).insert(ignore_permissions=True)

		# The send path is mocked: if a rule did fire, nothing leaves the site.
		sent = MagicMock(return_value={"success": True, "message_id": "stub"})
		with patch("relay.intent.engine.send_message", sent), patch("frappe.db.commit"):
			result = classify_message(message, held, self.contact)

		self.assertFalse(result.matched, f"rule {result.rule_name!r} matched on a fresh seed")
		sent.assert_not_called()
		self.assertEqual(frappe.db.count("Relay Outbound Queue", {"thread": thread.name}), 0)
		self.assertEqual(
			frappe.db.count("Relay Message", {"contact": self.contact.name, "direction": "Outgoing"}), 0
		)
		self.assertEqual(frappe.db.get_value("Relay Thread", thread.name, "status"), "Open")

	# --- (c) the patch ----------------------------------------------------

	def test_the_patch_disables_unedited_rules_and_leaves_edited_ones(self):
		_fresh_seed()
		frappe.db.set_value("Relay Auto Reply Rule", "Greeting", "enabled", 1)
		edited = frappe.get_doc("Relay Auto Reply Rule", "Complaint / Issue")
		edited.enabled = 1
		edited.response_body = "Our own complaint wording."
		edited.save(ignore_permissions=True)
		# An edit to a field the seed does not set is still an edit.
		frappe.db.set_value("Relay Auto Reply Rule", "Help Request", {"enabled": 1, "keywords": "assist"})

		disable_default_auto_reply_rules.execute()
		after_first = self._enabled_map()
		disable_default_auto_reply_rules.execute()

		self.assertEqual(after_first["Greeting"], 0, "an unedited seeded rule was left enabled")
		self.assertEqual(after_first["Complaint / Issue"], 1, "a rule the site edited was disabled")
		self.assertEqual(after_first["Help Request"], 1, "a rule with an added keyword was disabled")
		self.assertEqual(
			frappe.db.get_value("Relay Auto Reply Rule", "Complaint / Issue", "response_body"),
			"Our own complaint wording.",
		)
		self.assertEqual(self._enabled_map(), after_first, "running the patch twice changed something")

	def _enabled_map(self):
		return dict(
			frappe.get_all(
				"Relay Auto Reply Rule",
				filters={"name": ["in", SEEDED]},
				fields=["name", "enabled"],
				as_list=True,
			)
		)
