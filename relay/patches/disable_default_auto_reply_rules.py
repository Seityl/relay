# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Disable the install-seeded auto-reply rules nobody has edited (#50).

Operator ruling 2026-12-07: the seeded rules ship disabled and each site
enables and edits the ones it wants. The install now seeds them disabled;
this brings existing sites in line.

A rule is disabled only when it is still enabled AND every content field
still equals what the install seeded -- every field the seed sets, and every
field it leaves empty (a keyword or condition an operator added is an edit).
A rule a site has edited is its own and is left alone, enabled or not.

This changes default behaviour on any site that relied on the unedited
seeded replies, including the Stop goodbye and the opt-out it triggers
(the engine applies the opt-out only when the Stop rule matches).

Frappe records the patch in Patch Log and runs it once per site; a fresh
install marks it run (the seed is already disabled there). Since #52 the
seed holds only relay's generic rules: a site that never ran this patch
would leave the domain rules relay used to seed (now an app's to seed)
as they are -- every existing site ran it before #52 (Patch Log). Re-running it by
hand is harmless: a rule it disabled is no longer enabled, so it is skipped.
"""

import frappe
from frappe.model import no_value_fields

from relay.install.install import DEFAULT_AUTO_REPLY_RULES

DOCTYPE = "Relay Auto Reply Rule"
#: Not content: the name is the match key, and `enabled` is what this sets.
NOT_CONTENT = {"rule_name", "enabled"}


def execute():
	content_fields = [
		df.fieldname
		for df in frappe.get_meta(DOCTYPE).fields
		if df.fieldtype not in no_value_fields and df.fieldname not in NOT_CONTENT
	]
	for seed in DEFAULT_AUTO_REPLY_RULES:
		name = seed["rule_name"]
		if not frappe.db.exists(DOCTYPE, name):
			continue
		doc = frappe.get_doc(DOCTYPE, name)
		if not doc.enabled or not is_unedited(doc, seed, content_fields):
			continue
		# A full save, not set_value: the controller validates and the
		# DocType's track_changes writes a Version row recording who
		# disabled it and why it changed.
		doc.enabled = 0
		doc.save(ignore_permissions=True)


def is_unedited(doc, seed: dict, content_fields: list[str]) -> bool:
	"""True when every content field of `doc` equals the seeded default."""
	return all(_norm(doc.get(field)) == _norm(seed.get(field)) for field in content_fields)


def _norm(value) -> str:
	# The database returns None, "" or 0 for a field the seed omits.
	return "" if value in (None, "", 0) else str(value)
