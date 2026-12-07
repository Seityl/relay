# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Send an in-session interactive WhatsApp message through Twilio (#58).

    from relay.integrations.interactive_messages import send_interactive

    send_interactive(
        account, contact, body="Choose one",
        items=[{"id": "a", "title": "Option A", "description": "..."}],
        button_text="See options",
        reference_doctype="...", reference_name="...",
    )
    send_interactive(account, contact, body="Confirm?", buttons=[{"id": "yes", "title": "Yes"}])

A `twilio/list-picker` (1-10 items) or `twilio/quick-reply` (1-3 buttons in
session). Neither is a template: both go only inside the contact's 24h
window, and neither is ever submitted to WhatsApp for approval. The
consumer supplies every word and id; relay attaches no meaning to them.

Order, so nothing is created at Twilio for a send that cannot go:
1. the definition is checked (relay.compliance.interactive_content) --
   any problem is refused before a call;
2. `can_send(kind="interactive")` -- outside the window it is refused
   before a call;
3. the ContentSid: reused from Relay Interactive Content when this account
   already created this exact definition, created (one Content API POST)
   and cached otherwise;
4. a Relay Message (Interactive) is created through `send_message`, which
   asks `can_send` again and queues it; the queue sends `ContentSid` and
   asks `can_send` a third time before dispatch.

The cache: one Relay Interactive Content row per (account, definition),
named by `definition_key` -- sha256 over the account and the exact JSON
Twilio receives. Any change to the body, the button text, an item or a
button is a new definition, so a stale ContentSid is never reused for
different words. Two first sends of a new definition racing can both create
at Twilio; the loser's insert hits the unique name, it re-reads the
winner's row and uses that SID, and its own resource is left unused at
Twilio (harmless: an unused Content resource sends nothing).
"""

import frappe

from relay.compliance import interactive_content as ic
from relay.compliance import send_policy
from relay.compliance.capability import KIND_INTERACTIVE
from relay.integrations.base_adapter import ProviderError
from relay.integrations.registry import get_adapter
from relay.integrations.twilio_content import TwilioContentClient

DOCTYPE = "Relay Interactive Content"


def _spec(body, items, buttons, button_text, language) -> ic.InteractiveSpec:
	try:
		spec = ic.build_spec(body, items=items, buttons=buttons, button_text=button_text, language=language)
	except ValueError as e:
		frappe.throw(str(e))
	found = ic.problems(spec)
	if found:
		frappe.throw(
			"This interactive message cannot be sent:<br>"
			+ "<br>".join(f"- {frappe.utils.escape_html(p)}" for p in found),
			title="Interactive message not sendable",
		)
	return spec


def _require_twilio(account: str) -> None:
	provider = send_policy.provider_of(account)
	if provider != "Twilio":
		frappe.throw(
			f"Relay Account {account} is on {provider or 'no provider'}; interactive Content messages "
			"are sent only through Twilio."
		)


def preview_interactive(
	account: str,
	body: str,
	items: list | None = None,
	buttons: list | None = None,
	button_text: str = "",
	language: str = "en",
) -> dict:
	"""What `send_interactive` would create at Twilio for this definition. No calls, no writes."""
	spec = ic.build_spec(body, items=items, buttons=buttons, button_text=button_text, language=language)
	key = ic.definition_key(account, spec)
	return {
		"problems": ic.problems(spec),
		"definition_key": key,
		"cached_content_sid": frappe.db.get_value(DOCTYPE, key, "content_sid") or "",
		"content": ic.content_payload(spec, ic.friendly_name_for(key)),
	}


def ensure_content(account: str, spec: ic.InteractiveSpec) -> tuple[str, str, bool]:
	"""(definition_key, ContentSid, created) for this account's definition.

	Reuses the cached ContentSid; otherwise creates the Content resource and
	caches it. A refused create caches nothing and is raised.
	"""
	key = ic.definition_key(account, spec)
	cached = frappe.db.get_value(DOCTYPE, key, "content_sid")
	if cached:
		return key, cached, False

	payload = ic.content_payload(spec, ic.friendly_name_for(key))
	client = TwilioContentClient(get_adapter("Twilio", frappe.get_doc("Relay Account", account)))
	try:
		created = client.create(payload)
	except ProviderError as e:
		frappe.throw(f"Twilio did not create the interactive message: {e}")
	sid = created.get("sid") or ""
	if not sid.startswith("HX"):
		frappe.throw(f"Twilio created the interactive message but returned no ContentSid: {created}")

	try:
		frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"definition_key": key,
				"account": account,
				"content_type": spec.content_type,
				"content_sid": sid,
				"friendly_name": payload["friendly_name"],
				"definition": frappe.as_json(payload),
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# A concurrent first send cached it first: use its SID (see module docstring).
		return key, frappe.db.get_value(DOCTYPE, key, "content_sid"), False
	return key, sid, True


def send_interactive(
	account: str,
	contact: str,
	body: str,
	items: list | None = None,
	buttons: list | None = None,
	button_text: str = "",
	reference_doctype: str = "",
	reference_name: str = "",
	language: str = "en",
) -> dict:
	"""Send a list (`items`) or quick reply (`buttons`) to a Relay Contact inside its 24h window.

	items: [{"id", "title", "description"}], 1-10; `button_text` opens the list.
	buttons: [{"id", "title"}], 1-3.
	The ids come back on the reply's Relay Message as interactive_payload.id.

	Raises a CapabilityRefusal (its `dimension` names why) when the send may
	not go -- outside the window, opted out, account blocked -- and a
	ValidationError for a definition Twilio would refuse. Neither creates
	anything at Twilio.

	Returns {"success", "message_id", "thread_id", "content_sid",
	"definition_key", "created"}.
	"""
	from relay.relay.doctype.relay_message.relay_message import send_message

	if not frappe.db.exists("Relay Contact", contact):
		frappe.throw(f"Relay Contact {contact} does not exist")
	_require_twilio(account)
	spec = _spec(body, items, buttons, button_text, language)
	send_policy.enforce(account, contact, KIND_INTERACTIVE)

	phone = frappe.get_doc("Relay Contact", contact).get_identifier("Phone")
	if not phone:
		frappe.throw(f"Relay Contact {contact} has no Phone identifier to send to")

	key, sid, created = ensure_content(account, spec)
	result = send_message(
		recipient_type="Phone",
		recipient_value=phone.identifier_value,
		message_body=spec.body,
		content_type="interactive",
		account=account,
		reference_doctype=reference_doctype,
		reference_name=reference_name,
		interactive_payload={
			"content_type": spec.content_type,
			"content_sid": sid,
			"body": spec.body,
			"button": spec.button_text,
			"items" if spec.content_type == ic.TYPE_LIST_PICKER else "buttons": [
				{"id": c.id, "title": c.title, **({"description": c.description} if c.description else {})}
				for c in spec.choices
			],
		},
	)
	return {**result, "content_sid": sid, "definition_key": key, "created": created}
