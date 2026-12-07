# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Disable the Email and Meta Cloud API channels (#46).

Relay is WhatsApp-through-Twilio only for now (operator ruling 2026-12-07).
The channels and their adapters are disabled, not deleted, so they can be
switched back on from Desk.

Runs once per site. Frappe records each patch in Patch Log and never runs it
again, and a fresh install marks every listed patch as already run (the
install seeds these rows disabled instead). So if an operator re-enables one of
these channels after this has run, a later migrate leaves it alone. Re-running
it by hand is harmless: it only sets enabled=0 on rows that exist.
"""

import frappe

DISABLED_CHANNELS = ("Email", "Meta Cloud API")


def execute():
	for name in DISABLED_CHANNELS:
		if frappe.db.exists("Relay Channel", name):
			frappe.db.set_value("Relay Channel", name, "enabled", 0, update_modified=False)
