# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Intent classification and automated reply engine.

Rules are configured in the Relay Auto Reply Rule DocType and evaluated in
priority order. The first matching rule decides the response and any side
effects (assignment, status change, tags).
"""

import re
from dataclasses import dataclass, field
from typing import Any

import frappe
from frappe.utils.safe_exec import get_safe_globals, safe_exec

from relay.compliance.consent import record_inbound_consent
from relay.intent.keywords import OPT_IN, OPT_OUT, consent_event_for, detect_intent
from relay.intent.registry import get_intent_specs
from relay.relay.doctype.relay_message.relay_message import send_message


@dataclass
class IntentResult:
	"""Result of intent classification."""

	rule_name: str = ""
	intent: str = ""
	matched: bool = False
	response_sent: bool = False
	response_message_id: str = ""
	actions: dict = field(default_factory=dict)


def classify_message(message_doc, thread_doc=None, contact_doc=None) -> IntentResult:
	"""Record consent, then classify an inbound message and execute the matching rule.

	Consent is core compliance, not a rule (operator ruling 2026-12-07, #50):
	an inbound STOP is ALWAYS recorded as an opt-out and START as an opt-in,
	whether or not any rule is enabled or matches, and whether or not an
	integration claimed the message. The ordering is the one the Start and
	Stop rules used to apply: the opt-in lands before any rule, so a welcome
	reply is not refused by the consent check, and the opt-out lands after
	the rules -- in a `finally`, so a rule that raises cannot lose it -- so
	the goodbye can still be queued.
	"""
	thread_doc = thread_doc or _get_thread(message_doc.thread)
	contact_doc = contact_doc or _get_contact(message_doc.contact)

	consent_event = consent_event_for(message_doc.message_body or "")
	if consent_event == OPT_IN and contact_doc:
		record_inbound_consent(OPT_IN, contact_doc, message_doc)
	try:
		return _apply_rules(message_doc, thread_doc, contact_doc)
	finally:
		if consent_event == OPT_OUT and contact_doc:
			record_inbound_consent(OPT_OUT, contact_doc, message_doc)


def _apply_rules(message_doc, thread_doc, contact_doc) -> IntentResult:
	"""Run the first matching enabled rule (or the fallback) for an inbound message."""
	detected_intent = detect_intent(message_doc.message_body or "", get_intent_specs())

	# Do not auto-respond to blocked contacts unless they are trying to opt back in.
	if contact_doc and contact_doc.is_blocked and detected_intent != "Start":
		return IntentResult(matched=False, intent=detected_intent)

	# An integrating app that fully handled this inbound (answered the patient,
	# recorded the outcome) claims it during the inbound's insert transaction;
	# the handler commits before classification, so read the claim FRESH -- the
	# caller's copy predates the write. No rule runs for a claimed message:
	# no reply, no thread move, no tags -- not even the fallback
	# (Seityl/relay#25; the rxflow double-reply coordination).
	if message_doc.name and frappe.db.get_value("Relay Message", message_doc.name, "handled_by"):
		return IntentResult(matched=False, intent=detected_intent)

	rules = _get_active_rules(message_doc.account)

	for rule in rules:
		if _rule_matches(rule, message_doc, thread_doc, contact_doc, detected_intent):
			return _execute_rule(rule, message_doc, thread_doc, contact_doc)

	# Evaluate fallback rules last
	for rule in rules:
		if rule.fallback_when_no_match:
			return _execute_rule(rule, message_doc, thread_doc, contact_doc)

	return IntentResult(matched=False, intent=detected_intent)


def send_auto_reply(
	message_doc,
	response_type: str,
	template: str = "",
	response_subject: str = "",
	response_body: str = "",
) -> dict:
	"""Send an automated reply to the contact.

	The reply goes out on the ACCOUNT the conversation is on (the inbound's
	account), not the default outgoing account: WhatsApp's session belongs
	to (customer, business number), and a reply through another number can
	be refused out of window. The reply is pinned to the inbound's thread so
	a rule that just moved that thread (Stop -> Closed) does not have its
	goodbye open a fresh one (Seityl/relay#22).
	"""
	contact_doc = _get_contact(message_doc.contact)
	identifier = contact_doc.get_primary_identifier()
	if not identifier:
		return {"success": False, "error": "No primary identifier on contact"}

	if response_type == "Template" and template:
		return send_message(
			recipient_type=identifier.identifier_type,
			recipient_value=identifier.identifier_value,
			template=template,
			reference_doctype="Relay Message",
			reference_name=message_doc.name,
			account=message_doc.account,
			thread=message_doc.thread,
		)

	if response_type == "Freeform":
		# Coerce the rule's empty fields to real strings: send_message is
		# whitelisted, and Frappe v16 type-validates whitelisted calls in
		# requests and tests alike, so a rule without response_subject
		# crashed the whole classification -- the reply was lost and, for
		# Stop, the opt-out never ran (Seityl/relay#22).
		return send_message(
			recipient_type=identifier.identifier_type,
			recipient_value=identifier.identifier_value,
			subject=response_subject or "",
			message_body=_strip_html(response_body) or (response_body or ""),
			html_body=response_body or "",
			reference_doctype="Relay Message",
			reference_name=message_doc.name,
			account=message_doc.account,
			thread=message_doc.thread,
		)

	return {"success": False, "error": "No response configured"}


def _get_active_rules(account_name: str):
	"""Return enabled auto-reply rules for an account, ordered by priority."""
	filters = {"enabled": 1}
	if account_name:
		account = frappe.get_doc("Relay Account", account_name)
		filters["channel"] = ["in", [account.channel, ""]]

	return frappe.get_all(
		"Relay Auto Reply Rule",
		filters=filters,
		fields=["*"],
		order_by="priority asc, creation asc",
	)


def _rule_matches(rule, message_doc, thread_doc, contact_doc, detected_intent: str) -> bool:
	"""Check if a rule matches the inbound message."""
	if rule.fallback_when_no_match:
		return False

	if rule.business_hours_only and not _is_business_hours():
		return False

	text = (message_doc.message_body or "") + " " + (message_doc.subject or "")

	if rule.match_type == "Always":
		matched = True
	elif rule.match_type == "Keyword":
		keywords = [kw.strip().lower() for kw in (rule.keywords or "").split(",") if kw.strip()]
		matched = any(kw in text.lower() for kw in keywords)
	elif rule.match_type == "Regex":
		try:
			matched = bool(re.search(rule.regex_pattern or "", text, re.IGNORECASE))
		except re.error:
			matched = False
	elif rule.match_type == "Intent":
		matched = rule.intent == detected_intent
	else:
		matched = False

	if matched and rule.condition:
		matched = _evaluate_condition(rule.condition, message_doc, thread_doc, contact_doc)

	return matched


def _execute_rule(rule, message_doc, thread_doc, contact_doc) -> IntentResult:
	"""Execute the actions and response defined by a rule."""
	result = IntentResult(rule_name=rule.name, intent=rule.intent or "", matched=True)

	# Consent is NOT this rule's to apply (#50): classify_message records the
	# opt-in before any rule runs and the opt-out after, for every STOP/START
	# whether or not a rule is enabled. The Stop and Start rules only send the
	# confirmation and apply their thread actions -- recording here as well
	# would log the consent change twice.

	# Apply thread-level actions (status, assignment, tags)
	if thread_doc:
		# The caller's copy is stale in field values, and not occasionally:
		# the same message insert that triggers classification also writes
		# this thread's row, through a separate object, in
		# RelayMessage.after_insert (Seityl/relay#22). The reload gives the
		# tag merge and the change gate below the row's current values. Rule
		# CONDITIONS were evaluated earlier, against the caller's copy, and
		# see pre-write values -- today as always; do not rely on them for
		# unread/last_* state.
		thread_doc.reload()

		values = {}
		if rule.set_thread_status and thread_doc.status != rule.set_thread_status:
			values["status"] = rule.set_thread_status
		if rule.assign_to and thread_doc.assigned_to != rule.assign_to:
			values["assigned_to"] = rule.assign_to
		if rule.add_tags:
			tags = [t.strip() for t in (rule.add_tags or "").split(",") if t.strip()]
			existing = {t.strip() for t in (thread_doc.get("tags") or "").split(",") if t.strip()}
			existing.update(tags)
			merged = ", ".join(sorted(existing))
			if merged != (thread_doc.tags or ""):
				values["tags"] = merged
		if values:
			# Targeted write (Seityl/relay#22): a whole-document save here
			# either collided with an inbound landing in the same window --
			# raised, swallowed by the handler, rule lost -- or wrote this
			# copy's counters back over a newer inbound's. set_value touches
			# only these columns and takes no optimistic lock. Note it does
			# not write a Version row: the durable traces of a rule's move
			# are the consent log (opt-outs) and the message history.
			frappe.db.set_value("Relay Thread", thread_doc.name, values)

	# Send automated response
	if rule.response_type and rule.response_type != "None":
		response = send_auto_reply(
			message_doc,
			rule.response_type,
			template=rule.template,
			response_subject=rule.response_subject,
			response_body=rule.response_body,
		)
		result.response_sent = response.get("success", False)
		result.response_message_id = response.get("message_id", "")

	result.actions = {
		"status": rule.set_thread_status,
		"assigned_to": rule.assign_to,
		"tags": rule.add_tags,
	}

	return result


def _evaluate_condition(condition: str, message_doc, thread_doc, contact_doc) -> bool:
	"""Evaluate a Python condition against message context."""
	try:
		result = safe_exec(
			f"result = bool({condition})",
			get_safe_globals(),
			{
				"message": message_doc.as_dict(),
				"thread": thread_doc.as_dict() if thread_doc else {},
				"contact": contact_doc.as_dict() if contact_doc else {},
			},
		)
		return result.get("result", False) if isinstance(result, dict) else bool(result)
	except Exception:
		frappe.log_error(title="Relay Auto Reply Condition Failed")
		return False


def _is_business_hours() -> bool:
	"""Return whether current time is within configured business hours."""
	# TODO: make configurable per account
	from datetime import datetime

	now = datetime.now()
	return 0 <= now.weekday() <= 4 and 8 <= now.hour < 18


def _get_thread(name: str):
	if not name:
		return None
	return frappe.get_doc("Relay Thread", name)


def _get_contact(name: str):
	if not name:
		return None
	return frappe.get_doc("Relay Contact", name)


def _strip_html(value: str) -> str:
	"""Return plain text without HTML tags."""
	if not value:
		return ""
	try:
		from frappe.utils import strip_html

		return strip_html(value)
	except Exception:
		return re.sub(r"<[^>]+>", "", value)
