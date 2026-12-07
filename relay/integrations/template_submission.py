# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Submit a Relay Template to WhatsApp through Twilio's Content API (#47).

    bench --site <site> execute relay.integrations.template_submission.problems_for --args '["<template>"]'
    bench --site <site> execute relay.integrations.template_submission.preview --args '["<template>"]'
    bench --site <site> execute relay.integrations.template_submission.submit_template --args '["<template>"]'

The first two never call anyone. `submit_template` checks the template
against relay.compliance.whatsapp_template first and refuses on any problem,
so a template WhatsApp would reject never reaches Twilio. Then it creates the
Content resource (twilio/text, or twilio/call-to-action for a URL button),
stores the ContentSid in `provider_template_id`, and requests WhatsApp
approval under `template_name` and `category`. From then on the template's
status follows Twilio (relay.integrations.template_status).

Sample values are the `parameters` rows: `parameter_index` is the variable
number, `sample_value` its example. A URL button is a Relay Button of type
"Visit Website" whose `website_url` is the full URL, variable included.
"""

import json

import frappe

from relay.compliance import whatsapp_template as wt
from relay.integrations.base_adapter import ProviderError
from relay.integrations.registry import get_adapter
from relay.integrations.template_status import _account_for
from relay.integrations.twilio_adapter import TEMPLATE_STATUS_MAP, template_category
from relay.integrations.twilio_content import TwilioContentClient

#: Relay Button.button_type -> the rule's button kind.
_BUTTON_KINDS = {"Visit Website": wt.BUTTON_URL, "Quick Reply": "QUICK_REPLY", "Call Phone": "PHONE"}


def spec_for(doc) -> wt.TemplateSpec:
	"""A Relay Template as the template rules take it."""
	return wt.TemplateSpec(
		name=doc.template_name or "",
		language=(doc.language_code or "").strip(),
		category=doc.category or "",
		body=doc.body_text or "",
		samples={int(p.parameter_index): p.sample_value or "" for p in doc.parameters},
		buttons=tuple(
			wt.ButtonSpec(
				label=b.button_label or "",
				kind=_BUTTON_KINDS.get(b.button_type, b.button_type or ""),
				url=(b.website_url or "").strip(),
			)
			for b in doc.buttons
		),
		header_type=doc.header_type or "",
		footer_text=doc.footer_text or "",
	)


def problems_for(template: str) -> list:
	"""Why WhatsApp would refuse this Relay Template; [] when it is submittable. No calls."""
	return wt.problems(spec_for(frappe.get_doc("Relay Template", template)))


def preview(template: str) -> dict:
	"""What `submit_template` WOULD send for this template, and what it would refuse. No calls."""
	spec = spec_for(frappe.get_doc("Relay Template", template))
	return {
		"template": template,
		"problems": wt.problems(spec),
		"content_type": wt.content_type(spec),
		"content": wt.content_payload(spec),
		"approval": wt.approval_payload(spec),
	}


def _twilio_account(doc) -> str:
	if not doc.channel:
		frappe.throw(
			f"Relay Template {doc.name} has no channel, so there is no WhatsApp sender to submit it under."
		)
	provider = frappe.db.get_value("Relay Channel", doc.channel, "provider")
	if provider != "Twilio":
		frappe.throw(
			f"Relay Template {doc.name} is on channel {doc.channel} ({provider}); only Twilio "
			"templates are submitted through the Content API."
		)
	account = _account_for(doc.channel)
	if not account:
		frappe.throw(
			f"Relay Template {doc.name} is on channel {doc.channel}, which has no Active Relay Account "
			"to submit it with."
		)
	return account


def submit_template(template: str) -> dict:
	"""Create the template at Twilio and request WhatsApp approval.

	Refuses -- before any call -- a template that is not Draft, is not on a
	Twilio channel, or breaks a template rule. A create that fails stores
	nothing and is raised. An approval request that fails after the create
	succeeded keeps the ContentSid (the template stays Draft) and is
	reported in the result, so a retry asks for approval only rather than
	creating a duplicate Content resource.

	Returns {"template", "submitted", "provider_template_id", "status", "error"}.
	"""
	doc = frappe.get_doc("Relay Template", template)
	if doc.status != "Draft":
		frappe.throw(
			f"Relay Template {doc.name} is {doc.status}; only a Draft is submitted. "
			"A submitted template cannot be edited at Twilio -- make a new one instead."
		)
	account = _twilio_account(doc)
	spec = spec_for(doc)
	problems = wt.problems(spec)
	if problems:
		frappe.throw(
			f"Relay Template {doc.name} cannot be submitted to WhatsApp:<br>"
			+ "<br>".join(f"- {frappe.utils.escape_html(p)}" for p in problems),
			title="Template not submittable",
		)

	client = TwilioContentClient(get_adapter("Twilio", frappe.get_doc("Relay Account", account)))
	sid = doc.provider_template_id
	if not sid:
		try:
			created = client.create(wt.content_payload(spec))
		except ProviderError as e:
			frappe.throw(f"Twilio did not create Relay Template {doc.name}: {e}")
		sid = created.get("sid") or ""
		if not sid.startswith("HX"):
			frappe.throw(f"Twilio created Relay Template {doc.name} but returned no ContentSid: {created}")
		doc.provider_template_id = sid

	config = _config(doc)
	config["requested_category"] = spec.category
	config["content_type"] = wt.content_type(spec)
	doc.channel_config = config
	doc.actual_name = spec.name

	try:
		approval = client.request_whatsapp_approval(sid, wt.approval_payload(spec))
	except ProviderError as e:
		doc.save(ignore_permissions=True)
		return {
			"template": doc.name,
			"submitted": False,
			"provider_template_id": sid,
			"status": doc.status,
			"error": f"Created at Twilio as {sid}, but the WhatsApp approval request was refused: {e}",
		}

	raw = (approval.get("status") or "received").lower()
	doc.status = TEMPLATE_STATUS_MAP.get(raw, "Pending")
	doc.category = template_category(approval.get("category")) or doc.category
	doc.save(ignore_permissions=True)
	return {
		"template": doc.name,
		"submitted": True,
		"provider_template_id": sid,
		"status": doc.status,
		"error": "",
	}


def _config(doc) -> dict:
	config = doc.channel_config or {}
	if isinstance(config, str):
		try:
			config = json.loads(config)
		except ValueError:
			config = {}
	return dict(config or {})
