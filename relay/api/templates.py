# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""WhatsApp template API (#47): transport only -- check permission, call one service."""

import frappe
from frappe import _

from relay.integrations import template_status, template_submission


def _require(doctype: str, name: str) -> None:
	if not name or not frappe.db.exists(doctype, name):
		frappe.throw(_("{0} {1} does not exist").format(_(doctype), name or "''"))
	if not frappe.has_permission(doctype, "write", name):
		frappe.throw(_("Not permitted to change {0} {1}").format(_(doctype), name), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def submit(template: str) -> dict:
	"""Create a Draft Relay Template at Twilio and request WhatsApp approval.

	Refused, before any call to Twilio, when the template breaks a WhatsApp
	template rule. Example: POST relay.api.templates.submit {"template": "prescription_receipt-en"}
	"""
	_require("Relay Template", template)
	return template_submission.submit_template(template)


@frappe.whitelist(methods=["POST"])
def sync(account: str) -> dict:
	"""Read the approval status of every template the account has submitted, now.

	Example: POST relay.api.templates.sync {"account": "Pharmacy WhatsApp"}
	"""
	_require("Relay Account", account)
	return template_status.sync_account_templates(account)
