# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The six WhatsApp templates the operator approved on Seityl/relay#47, as Draft records.

    bench --site <site> execute relay.install.whatsapp_templates.create_approved_drafts
    bench --site <site> execute relay.install.whatsapp_templates.create_approved_drafts --kwargs '{"channel": "Twilio"}'

Creates Draft Relay Templates only: nothing is sent to Twilio or Meta.
Submission is a separate, deliberate step (relay.api.templates.submit).
A template that already exists is left as it is, with one exception: a
Draft that was never sent to Twilio (no provider id) has its body brought up
to the approved wording. A submitted template -- Pending, Approved, or any
template holding a ContentSid -- is never touched: Twilio content cannot be
edited once created, and its wording is what WhatsApp reviewed.

The wording is the operator's ruling of 2026-12-07, verbatim (T6 re-ruled the
same day: words after its last variable). Do not edit it here: a change of
wording is a new approval. `payment_request`'s button
points at a placeholder store domain, which every pharmacy replaces with its
own before submitting; until then submission is refused.
"""

import frappe

from relay.compliance.whatsapp_template import PLACEHOLDER_URL_BASE


def _params(*pairs) -> list:
	return [
		{"parameter_name": name, "parameter_index": index, "sample_value": sample}
		for index, (name, sample) in enumerate(pairs, start=1)
	]


_NAME = ("customer_name", "Ann")
_RX = ("prescription", "RX-2026-00012")

APPROVED = [
	{
		"template_name": "prescription_receipt",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, payment for prescription {{2}} has been received. Amount paid: {{3}}. Thank you.",
		"parameters": _params(_NAME, _RX, ("amount_paid", "EC$45.00")),
	},
	{
		"template_name": "refill_reminder",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, a refill for prescription {{2}} is due on {{3}}. Reply REFILL if you would like us to prepare it.",
		"parameters": _params(_NAME, _RX, ("due_date", "14 December 2026")),
	},
	{
		"template_name": "payment_request",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, prescription {{2}} is ready for payment. Please use the button below to pay securely.",
		# {{3}} is the button's URL suffix: the path of the store's order-pay page.
		"parameters": _params(
			_NAME, _RX, ("payment_path", "checkout/order-pay/1234/?pay_for_order=true&key=wc_order_abc123")
		),
		"buttons": [
			{
				"button_label": "Pay now",
				"button_type": "Visit Website",
				"url_type": "Dynamic",
				"website_url": PLACEHOLDER_URL_BASE + "/{{3}}",
			}
		],
	},
	{
		"template_name": "delivery_update",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, an update on prescription {{2}}: {{3}}. Reply to this message if you have any questions.",
		"parameters": _params(_NAME, _RX, ("update", "it is on its way")),
	},
	{
		"template_name": "prescription_not_filled",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, we were unable to fill prescription {{2}}. Please contact the pharmacy and we will help you with the next steps.",
		"parameters": _params(_NAME, _RX),
	},
	{
		"template_name": "prescription_ready",
		"category": "UTILITY",
		"body_text": "Hi {{1}}, prescription {{2}} is ready for collection at {{3}}. Reply to this message if you have any questions.",
		"parameters": _params(_NAME, _RX, ("location", "Roseau Branch")),
	},
]  # fmt: skip

LANGUAGE = "en"


def _default_channel() -> str:
	"""The one enabled Twilio channel, if there is exactly one; else none."""
	channels = frappe.get_all("Relay Channel", filters={"provider": "Twilio", "enabled": 1}, pluck="name")
	return channels[0] if len(channels) == 1 else ""


def create_approved_drafts(channel: str = "") -> dict:
	"""Create any of the six approved templates that do not exist yet, as Draft,
	and bring an unsubmitted Draft's body up to the approved wording.

	`channel` defaults to the site's only enabled Twilio channel. Returns
	{"created": [...], "updated": [...], "existing": [...]}; "existing" is every
	template left as it was. Commits when run from bench.
	"""
	channel = channel or _default_channel()
	created, updated, existing = [], [], []
	for definition in APPROVED:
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
