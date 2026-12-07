# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay Interactive Content: the ContentSid relay created for one interactive definition (#58).

A cache, written only by relay.integrations.interactive_messages: one row per
(account, definition), named by the definition's sha256 key, so a list or a
quick reply is created at Twilio once and every later send reuses its
ContentSid. No behaviour lives here.
"""

from frappe.model.document import Document


class RelayInteractiveContent(Document):
	pass
