# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Intent: the registry a consuming app extends with fixtures (#52).

A rule's intent is a Link to a Relay Intent row. Relay ships its generic
intents as fixtures; a consuming app ships its own the same way. The engine
reads the rows through a cached registry and hands them to the pure
`detect_intent`.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.fixtures import sync_fixtures

from relay.intent import registry
from relay.intent.keywords import detect_intent
from relay.patches import create_relay_intents_for_rule_values

TEST_INTENT = "_Test Order Status"
#: The generic intents relay ships; nothing a consuming app owns.
RELAY_INTENTS = {"Help", "Greeting", "Complaint", "Question", "Other", "Stop", "Start", "Fallback"}


def _intent(name=TEST_INTENT, keywords="order status\nwhere is my order", priority=25, app=""):
	return frappe.get_doc(
		{
			"doctype": "Relay Intent",
			"intent_name": name,
			"keywords": keywords,
			"priority": priority,
			"app": app,
		}
	).insert(ignore_permissions=True)


def _rule(intent, name=None):
	return frappe.get_doc(
		{
			"doctype": "Relay Auto Reply Rule",
			"rule_name": name or f"_Test Intent Rule {frappe.generate_hash(length=6)}",
			"enabled": 0,
			"priority": 500,
			"match_type": "Intent",
			"intent": intent,
			"response_type": "None",
		}
	).insert(ignore_permissions=True)


class TestRelayIntent(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("relay_intent")
		self.addCleanup(registry.clear_cache)
		self.addCleanup(frappe.db.rollback, save_point="relay_intent")
		registry.clear_cache()

	# --- the doctype --------------------------------------------------------

	def test_keywords_are_normalised_one_per_line(self):
		doc = _intent(keywords="  Order Status\n\nWHERE is my order \norder status\n")
		self.assertEqual(
			frappe.db.get_value("Relay Intent", doc.name, "keywords"), "order status\nwhere is my order"
		)

	def test_stop_and_start_take_no_keywords(self):
		"""Consent is decided in code (#50, #54); a keyword on Stop or Start
		would suggest otherwise and change nothing."""
		for name in ("Stop", "Start"):
			doc = frappe.get_doc("Relay Intent", name)
			doc.keywords = "halt"
			with self.assertRaises(frappe.ValidationError, msg=name):
				doc.save(ignore_permissions=True)

	def test_a_rule_cannot_name_an_intent_that_does_not_exist(self):
		with self.assertRaises(frappe.LinkValidationError):
			_rule("_Test No Such Intent")

	# --- relay's fixture ------------------------------------------------------

	def test_relay_ships_only_its_generic_intents(self):
		owned = set(frappe.get_all("Relay Intent", filters={"app": "relay"}, pluck="name"))
		self.assertEqual(owned, RELAY_INTENTS)
		self.assertIn("help", frappe.db.get_value("Relay Intent", "Help", "keywords").splitlines())
		self.assertFalse(frappe.db.get_value("Relay Intent", "Stop", "keywords"))

	def test_relay_keeps_today_s_generic_tie_order(self):
		priorities = dict(
			frappe.get_all(
				"Relay Intent",
				filters={"name": ["in", ["Help", "Greeting", "Complaint"]]},
				fields=["name", "priority"],
				as_list=True,
			)
		)
		self.assertLess(priorities["Help"], priorities["Greeting"])
		self.assertLess(priorities["Greeting"], priorities["Complaint"])

	# --- the registry -----------------------------------------------------------

	def test_the_registry_serves_an_intent_a_consuming_app_adds(self):
		self.assertEqual(detect_intent("where is my order", registry.get_intent_specs()), "Other")
		_intent()
		self.assertEqual(detect_intent("where is my order", registry.get_intent_specs()), TEST_INTENT)

	def test_the_registry_cache_is_cleared_on_update_and_on_delete(self):
		doc = _intent(keywords="order status")
		self.assertEqual(detect_intent("parcel?", registry.get_intent_specs()), "Question")

		doc.keywords = "parcel"
		doc.save(ignore_permissions=True)
		self.assertEqual(detect_intent("parcel?", registry.get_intent_specs()), TEST_INTENT)

		frappe.delete_doc("Relay Intent", doc.name, ignore_permissions=True, force=True)
		self.assertEqual(detect_intent("parcel?", registry.get_intent_specs()), "Question")

	def test_the_registry_is_cached(self):
		registry.get_intent_specs()
		with patch("frappe.get_all", side_effect=AssertionError("the registry hit the database")):
			registry.get_intent_specs()

	# --- the placeholder patch --------------------------------------------------

	def test_the_patch_gives_every_rule_intent_a_row(self):
		rule = _rule("Help")
		# A rule written before the Link existed: its intent has no row.
		frappe.db.set_value("Relay Auto Reply Rule", rule.name, "intent", "_Test Legacy Intent")

		create_relay_intents_for_rule_values.execute()
		create_relay_intents_for_rule_values.execute()

		row = frappe.db.get_value("Relay Intent", "_Test Legacy Intent", ["app", "keywords"], as_dict=True)
		self.assertIsNotNone(row, "the patch left a rule pointing at a missing intent")
		self.assertEqual((row.app or "", row.keywords or ""), ("", ""))
		self.assertEqual(frappe.db.count("Relay Intent", {"name": "_Test Legacy Intent"}), 1)
		dangling = frappe.db.sql(
			"""select rule.name from `tabRelay Auto Reply Rule` rule
			left join `tabRelay Intent` intent on intent.name = rule.intent
			where ifnull(rule.intent, '') != '' and intent.name is null"""
		)
		self.assertEqual(dangling, ())

	# --- fixture re-sync over rows rules link to (the plan's unproven assumption) ---

	def test_re_syncing_the_fixture_under_linked_rules_raises_nothing(self):
		"""Frappe's fixture import deletes and reinserts each row
		(modules/import_file.py delete_old_doc + insert). A rule linking to the
		row must not make that a LinkExistsError."""
		rule = _rule("Help")
		with patch("frappe.db.commit"):
			sync_fixtures("relay")
		self.assertEqual(frappe.db.get_value("Relay Auto Reply Rule", rule.name, "intent"), "Help")
		self.assertEqual(frappe.db.get_value("Relay Intent", "Help", "app"), "relay")

	def test_re_syncing_overwrites_a_placeholder_with_the_app_s_row(self):
		"""The migration order: the patch leaves a keyword-less site row, then
		sync_fixtures replaces it with the owning app's row."""
		rule = _rule("Greeting")
		frappe.db.set_value("Relay Intent", "Greeting", {"app": "", "keywords": ""})
		with patch("frappe.db.commit"):
			sync_fixtures("relay")
		row = frappe.db.get_value("Relay Intent", "Greeting", ["app", "keywords"], as_dict=True)
		self.assertEqual(row.app, "relay")
		self.assertIn("hello", row.keywords.splitlines())
		self.assertEqual(frappe.db.get_value("Relay Auto Reply Rule", rule.name, "intent"), "Greeting")
