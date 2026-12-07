# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Seed WhatsApp templates as Draft Relay Templates, from definitions the caller owns.

Relay holds no template wording of its own (#52): an app that uses relay
keeps its approved definitions and calls `create_drafts` (the six templates
approved on Seityl/relay#47 move to rxflow: Seityl/RxFlow#291):

    bench --site <site> execute relay.install.whatsapp_templates.create_drafts \\
        --kwargs '{"definitions": [...], "channel": "Twilio"}'

Creates Draft Relay Templates only: nothing is sent to Twilio or Meta.
Submission is a separate, deliberate step (relay.api.templates.submit).
A template that already exists is left as it is, with one exception: a
Draft that was never sent to Twilio (no provider id) has its body brought up
to its definition. A submitted template -- Pending, Approved, or any
template holding a ContentSid -- is never touched: Twilio content cannot be
edited once created, and its wording is what WhatsApp reviewed. A URL button
left on relay.compliance.whatsapp_template.PLACEHOLDER_URL_BASE is refused at
submission until the business sets its own store domain.
"""

import frappe


def params(*pairs) -> list:
	"""Template parameter rows from (name, sample) pairs, indexed from 1.

	Example: params(("customer_name", "Ann"), ("order", "SO-0001"))
	"""
	return [
		{"parameter_name": name, "parameter_index": index, "sample_value": sample}
		for index, (name, sample) in enumerate(pairs, start=1)
	]


LANGUAGE = "en"


def _default_channel() -> str:
	"""The one enabled Twilio channel, if there is exactly one; else none."""
	channels = frappe.get_all("Relay Channel", filters={"provider": "Twilio", "enabled": 1}, pluck="name")
	return channels[0] if len(channels) == 1 else ""


def create_drafts(definitions: list[dict], channel: str = "") -> dict:
	"""Create any of `definitions` that do not exist yet, as Draft Relay
	Templates, and bring an unsubmitted Draft's body up to its definition.

	Each definition is a Relay Template's fields: template_name, category,
	body_text, parameters (see `params`), optionally buttons. `channel`
	defaults to the site's only enabled Twilio channel. Returns
	{"created": [...], "updated": [...], "existing": [...]}; "existing" is every
	template left as it was. Commits when run from bench.
	"""
	channel = channel or _default_channel()
	created, updated, existing = [], [], []
	for definition in definitions:
		name = f"{definition['template_name']}-{LANGUAGE}"
		if frappe.db.exists("Relay Template", name):
			current = frappe.db.get_value(
				"Relay Template", name, ["status", "provider_template_id", "body_text"], as_dict=True
			)
			if (
				current.status == "Draft"
				and not current.provider_template_id
				and current.body_text != definition["body_text"]
			):
				doc = frappe.get_doc("Relay Template", name)
				doc.body_text = definition["body_text"]
				doc.save(ignore_permissions=True)
				updated.append(name)
			else:
				existing.append(name)
			continue
		doc = frappe.get_doc(
			{
				"doctype": "Relay Template",
				"status": "Draft",
				"language_code": LANGUAGE,
				"channel": channel or None,
				**definition,
			}
		).insert(ignore_permissions=True)
		created.append(doc.name)
	return {"created": created, "updated": updated, "existing": existing}
