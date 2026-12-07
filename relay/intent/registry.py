# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The intent registry: Relay Intent rows, as the specs `detect_intent` takes (#52).

Relay ships its generic intents as fixtures; a consuming app ships its own the
same way (Frappe `fixtures`, re-synced on every migrate). This service loads
the rows once into the site cache (Redis, shared by every worker) and the
Relay Intent controller clears it on every change, so the pure
`relay.intent.keywords.detect_intent` never touches the database.
"""

import frappe

from relay.intent.keywords import IntentSpec, parse_keywords

CACHE_KEY = "relay:intent_specs"


def get_intent_specs() -> tuple[IntentSpec, ...]:
	"""Every Relay Intent as an IntentSpec, from the site cache when warm."""
	rows = frappe.cache.get_value(CACHE_KEY)
	if rows is None:
		rows = [
			[row.name, row.keywords or "", row.priority or 0]
			for row in frappe.get_all(
				"Relay Intent", fields=["name", "keywords", "priority"], order_by="priority asc, name asc"
			)
		]
		frappe.cache.set_value(CACHE_KEY, rows)
	return tuple(IntentSpec(name, parse_keywords(keywords), priority) for name, keywords, priority in rows)


def clear_cache() -> None:
	"""Forget the cached specs; the next read reloads them from the database."""
	frappe.cache.delete_value(CACHE_KEY)
