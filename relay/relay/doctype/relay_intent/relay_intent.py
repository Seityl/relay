# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Intent controller (#52): keeps the registry's invariants on every write path."""

import frappe
from frappe import _
from frappe.model.document import Document

from relay.intent import registry
from relay.intent.keywords import CONSENT_INTENTS, parse_keywords


class RelayIntent(Document):
	"""An intent a rule can match; relay's generic ones and any an app ships as fixtures."""

	def validate(self):
		self.keywords = "\n".join(parse_keywords(self.keywords))
		if self.name in CONSENT_INTENTS or self.intent_name in CONSENT_INTENTS:
			if self.keywords:
				frappe.throw(
					_(
						"{0} takes no keywords: opt-out and opt-in are decided by relay's built-in "
						"whole-message keywords."
					).format(self.intent_name)
				)

	def on_update(self):
		_forget_specs()

	def on_trash(self):
		_forget_specs()


def _forget_specs():
	"""Clear the cached specs now, and again if this transaction rolls back --
	otherwise the cache would serve a row the database no longer has."""
	registry.clear_cache()
	frappe.db.after_rollback.add(registry.clear_cache)
