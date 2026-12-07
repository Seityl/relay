# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Give every intent a rule names a Relay Intent row, so no rule links to nothing (#52).

Relay Auto Reply Rule.intent was a Select with a fixed list; it is now a
Link to Relay Intent. A site's existing rules hold whatever the Select
offered -- including intents relay no longer ships, which the app that owns
them ships as its own fixtures. This creates a site-owned (app empty),
keyword-less row for every distinct intent a rule names that has no row yet.

Runs post_model_sync, before `bench migrate` syncs fixtures: the fixtures
then overwrite these placeholders with the owning app's rows and keywords
(Frappe's fixture import deletes and reinserts a row without link checks;
proven by test_relay_intent). On a site without the owning app the
placeholder stays: the rule stays valid, the intent simply has no keywords.

Idempotent: a value that already has a row is skipped.
"""

import frappe


def execute():
	values = frappe.get_all(
		"Relay Auto Reply Rule", filters={"intent": ["is", "set"]}, pluck="intent", distinct=True
	)
	for value in sorted(set(values)):
		if frappe.db.exists("Relay Intent", value):
			continue
		frappe.get_doc({"doctype": "Relay Intent", "intent_name": value, "app": ""}).insert(
			ignore_permissions=True
		)
