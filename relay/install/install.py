# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Post-install setup for Relay."""

import frappe
from frappe.utils.fixtures import sync_fixtures

# Every rule ships disabled (operator ruling 2026-12-07, #50): each site
# enables and edits the ones it wants. Live, an inbound WhatsApp "hello"
# auto-queued this Greeting reply before anyone had approved it.
# Only generic rules live here (#52): an app that uses relay seeds its own
# domain rules, linked to the intents it ships as fixtures.
# relay.patches.disable_default_auto_reply_rules compared rows against this
# constant once, on sites that predate #50; it has run everywhere it will run.
DEFAULT_AUTO_REPLY_RULES = [
	{
		"rule_name": "Stop / Unsubscribe",
		"enabled": 0,
		"priority": 10,
		"match_type": "Intent",
		"intent": "Stop",
		"response_type": "Freeform",
		"response_body": "You have been unsubscribed from our messaging service. Reply START at any time to resubscribe.",
		"set_thread_status": "Closed",
		"add_tags": "opt-out",
	},
	{
		"rule_name": "Start / Resubscribe",
		"enabled": 0,
		"priority": 20,
		"match_type": "Intent",
		"intent": "Start",
		"response_type": "Freeform",
		"response_body": "Welcome back! How can we help you today?",
		"set_thread_status": "Open",
		"add_tags": "opt-in",
	},
	{
		"rule_name": "Greeting",
		"enabled": 0,
		"priority": 100,
		"match_type": "Intent",
		"intent": "Greeting",
		"response_type": "Freeform",
		"response_body": "Hello! Thanks for getting in touch. How can we assist you today?",
		"set_thread_status": "Bot Handling",
		"add_tags": "greeting",
	},
	{
		"rule_name": "Help Request",
		"enabled": 0,
		"priority": 140,
		"match_type": "Intent",
		"intent": "Help",
		"response_type": "Freeform",
		"response_body": "We're here to help. A team member will assist you shortly.",
		"set_thread_status": "Awaiting Agent",
		"add_tags": "support",
	},
	{
		"rule_name": "Complaint / Issue",
		"enabled": 0,
		"priority": 150,
		"match_type": "Intent",
		"intent": "Complaint",
		"response_type": "Freeform",
		"response_body": "We're sorry to hear that. A manager will look into this promptly.",
		"set_thread_status": "Escalated",
		"add_tags": "complaint",
	},
	{
		"rule_name": "Fallback",
		"enabled": 0,
		"priority": 1000,
		"match_type": "Always",
		"response_type": "Freeform",
		"response_body": "Sorry, we didn't understand. Reply HELP for assistance or STOP to unsubscribe.",
		"set_thread_status": "Awaiting Agent",
		"fallback_when_no_match": 1,
	},
]


CHANNELS = [
	{
		"channel_name": "Meta Cloud API",
		"provider": "Meta Cloud API",
		# Relay is WhatsApp-through-Twilio only for now (operator ruling
		# 2026-12-07): disabled, not deleted, so it can be switched back on.
		"enabled": 0,
		"adapter_class": "relay.integrations.meta_cloud_api.MetaCloudAPIAdapter",
		"handler_module": "relay.integrations.meta_cloud_api",
		"webhook_path": "/api/method/relay.webhooks.handler.receive",
		"supports_templates": 1,
		"supports_media": 1,
		"supports_interactive": 1,
	},
	{
		"channel_name": "Email",
		"provider": "Email",
		# WhatsApp only for now (operator ruling 2026-12-07); see above.
		"enabled": 0,
		"adapter_class": "relay.integrations.email_adapter.EmailAdapter",
		"handler_module": "relay.integrations.email_adapter",
		"webhook_path": "/api/method/relay.webhooks.handler.receive",
		"supports_templates": 1,
		"supports_media": 0,
		"supports_interactive": 0,
	},
	{
		"channel_name": "Twilio",
		"provider": "Twilio",
		"enabled": 1,
		"adapter_class": "relay.integrations.twilio_adapter.TwilioAdapter",
		"handler_module": "relay.integrations.twilio_adapter",
		"webhook_path": "/api/method/relay.webhooks.handler.receive",
		"supports_templates": 1,
		"supports_media": 1,
		# Twilio's WhatsApp interactive messages go through the Content API
		# as templates rather than the free-form interactive payload the
		# Meta adapter builds, so the adapter does not claim this.
		"supports_interactive": 0,
	},
]


def after_install():
	"""Seed default channels, roles and auto-reply rules if they do not exist."""
	create_roles()

	for channel_data in CHANNELS:
		if not frappe.db.exists("Relay Channel", channel_data["channel_name"]):
			frappe.get_doc({"doctype": "Relay Channel", **channel_data}).insert(ignore_permissions=True)

	seed_default_auto_reply_rules()
	frappe.db.commit()


def create_roles():
	"""Create Relay roles if they do not exist."""
	for role_name in ("Relay User", "Relay Manager"):
		if not frappe.db.exists("Role", role_name):
			frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert(
				ignore_permissions=True
			)


def seed_default_auto_reply_rules():
	"""Create the default auto-reply rules that do not exist yet, all disabled.

	Syncs relay's own fixtures first (#52): a rule's intent is a Link to a
	Relay Intent, and Frappe's install runs after_install BEFORE it syncs the
	app's fixtures, so on a fresh install the intents would not exist yet.
	sync_fixtures is idempotent (it overwrites relay's rows with themselves).
	"""
	sync_fixtures("relay")
	for rule_data in DEFAULT_AUTO_REPLY_RULES:
		if not frappe.db.exists("Relay Auto Reply Rule", rule_data["rule_name"]):
			frappe.get_doc({"doctype": "Relay Auto Reply Rule", **rule_data}).insert(ignore_permissions=True)
	frappe.db.commit()
