# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Capability API (#46): transport only -- coerce, check permission, call one service."""

import frappe
from frappe import _

from relay.compliance import capability as rules
from relay.compliance import send_policy
from relay.integrations import capability as capability_service


def _require(account: str, ptype: str = "read") -> None:
	if not account or not frappe.db.exists("Relay Account", account):
		frappe.throw(_("Relay Account {0} does not exist").format(account or "''"))
	if not frappe.has_permission("Relay Account", ptype, account):
		frappe.throw(_("Not permitted to {0} this account").format(ptype), frappe.PermissionError)


@frappe.whitelist()
def can_send(
	account: str,
	kind: str = "reply",
	contact: str = "",
	recipient_type: str = "",
	recipient_value: str = "",
	template: str = "",
	media_url: str = "",
	mime_type: str = "",
	size: int | None = None,
	caption: str = "",
) -> dict:
	"""Whether `account` may send `kind` now: {allowed, reason, code, dimension}.

	kind: reply | media | interactive | template:UTILITY | template:MARKETING | template:AUTHENTICATION.
	`interactive` is an in-session list or quick-reply (#58): inside the 24h window only.
	The recipient is a Relay Contact name, or an identifier (type + value); a
	recipient relay has never seen is decided as a first contact. `reason` is
	user-facing copy, to be shown verbatim.

	Example: relay.api.capability.can_send?account=Pharmacy WA&recipient_type=Phone
	&recipient_value=17675551234&kind=template:UTILITY
	"""
	_require(account)
	if not contact and recipient_value:
		value = recipient_value.strip()
		if (recipient_type or "Phone") == "Phone":
			value = value.lstrip("+")
		contact = (
			frappe.db.get_value(
				"Relay Contact Identifier",
				{"identifier_type": recipient_type or "Phone", "identifier_value": value},
				"parent",
			)
			or ""
		)
	if contact and not frappe.has_permission("Relay Contact", "read", contact):
		frappe.throw(_("Not permitted to read this contact"), frappe.PermissionError)
	media = None
	if kind == rules.KIND_MEDIA:
		media = send_policy.media_spec(media_url=media_url, mime_type=mime_type, size=size, caption=caption)
	return send_policy.can_send(account, contact, kind, template=template, media=media).as_dict()


@frappe.whitelist()
def get_capability(account: str) -> dict:
	"""The account's capability report, its profile type's capability table, and destination facts."""
	_require(account)
	return capability_service.capability_summary(account)


@frappe.whitelist(methods=["POST"])
def refresh(account: str) -> dict:
	"""Re-read the account's capability from its provider now (read-only calls)."""
	_require(account, "write")
	capability_service.refresh_capability(account)
	return capability_service.capability_summary(account)
