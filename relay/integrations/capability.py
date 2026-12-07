# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Keep each Relay Account's capability rows true (#46).

Three ways in, one writer:
  (a) `refresh_capability` / the hourly `refresh_all_capabilities`: the
      adapter reads the provider (read-only calls) and the local counters
      are recomputed;
  (b) status callbacks: a failed delivery receipt carries the provider's
      error code (webhooks/handler.py -> `record_provider_error`);
  (c) every refusal at send time (queue -> `record_provider_error`).

Each provider code is mapped to the dimension it reveals by
relay.compliance.capability.ERROR_MEANINGS. Contact-scoped facts (stopped,
marketing held) land on the Relay Contact; template-scoped ones go through
relay.integrations.template_status, which owns a template's status.

Live check, once an account exists:
    bench --site <site> execute relay.integrations.capability.refresh_capability --args '["<account>"]'
"""

from datetime import timedelta

import frappe

from relay.compliance import capability as rules
from relay.compliance import send_policy
from relay.integrations.registry import get_adapter

#: How often the poll runs (hooks.py: hourly), recorded as next_check.
POLL_INTERVAL = timedelta(hours=1)
#: How long an informational contact/template-scoped refusal stays on the
#: account's row before it reads as stale.
INFORMATIONAL_TTL = timedelta(hours=24)


def _row_name(account: str, dimension: str) -> str:
	return f"{account}-{dimension}"


def apply_observation(account: str, observation: rules.Observation, now=None) -> str:
	"""Upsert the (account, dimension) row from one observation. Returns its name.

	A refusal carries no provider value of its own, so it keeps the one the
	last poll recorded (the messaging limit must survive a 63018).
	"""
	now = now or frappe.utils.now_datetime()
	name = _row_name(account, observation.dimension)
	values = {
		"status": observation.status,
		"detail": observation.detail,
		"source": observation.source,
		"code": observation.code,
		"observed_at": now,
		"expires_at": observation.expires_at,
		"next_check": now + POLL_INTERVAL,
	}
	if observation.provider_value or observation.source != rules.SOURCE_REFUSAL:
		values["provider_value"] = observation.provider_value
	if observation.dimension == rules.IDENTITY and observation.source != rules.SOURCE_REFUSAL:
		# A refusal says nothing about the type: the poll's record stands.
		values["profile_type"] = observation.profile_type or rules.PROFILE_UNKNOWN
		values["converting"] = 1 if (observation.facts or {}).get("converting") else 0
	if observation.facts or observation.source != rules.SOURCE_REFUSAL:
		values["facts"] = frappe.as_json(observation.facts or {})

	if frappe.db.exists("Relay Account Capability", name):
		doc = frappe.get_doc("Relay Account Capability", name)
		doc.update(values)
		doc.save(ignore_permissions=True)
	else:
		doc = frappe.get_doc(
			{
				"doctype": "Relay Account Capability",
				"account": account,
				"dimension": observation.dimension,
				**values,
			}
		)
		doc.insert(ignore_permissions=True)
	return doc.name


def local_observations(account: str, now=None) -> list:
	"""The dimensions relay knows itself: its counters and per-contact rules."""
	now = now or frappe.utils.now_datetime()
	snapshot = send_policy.build_snapshot(account, now)
	found = []

	limit = snapshot.messaging_limit
	used = snapshot.distinct_recipients_24h
	if limit is not None:
		# Never Blocked from the count: `decide` compares the live count itself,
		# and a stored Blocked would outlive the 24h window that freed it.
		status = rules.WARNING if used >= 0.8 * limit else rules.OK
		found.append(
			rules.Observation(
				rules.MESSAGING_LIMIT,
				status,
				f"{used} of {limit} distinct business-initiated recipients used in the last 24h (local count)"
				+ (": new recipients are refused until it drops" if used >= limit else ""),
				provider_value=snapshot.observations[rules.MESSAGING_LIMIT].provider_value,
				source=rules.SOURCE_LOCAL,
			)
		)

	billing = "billing method on file" if snapshot.billing_method_on_file else "NO billing method on file"
	served = snapshot.service_messages_month
	if snapshot.billing_method_on_file:
		tier_status = rules.OK
	elif served >= rules.SERVICE_FREE_TIER:
		tier_status = rules.BLOCKED
	elif served >= 0.8 * rules.SERVICE_FREE_TIER:
		tier_status = rules.WARNING
	else:
		tier_status = rules.OK
	found.append(
		rules.Observation(
			rules.SERVICE_TIER,
			tier_status,
			f"{served} of {rules.SERVICE_FREE_TIER} free service messages this month; {billing}",
			provider_value=str(served),
			source=rules.SOURCE_LOCAL,
		)
	)
	found.append(
		rules.Observation(
			rules.SESSION_WINDOW,
			rules.OK,
			"Checked per contact at send time: freeform needs an inbound in the last 24h",
			source=rules.SOURCE_LOCAL,
		)
	)
	opt_in = "required" if snapshot.require_recorded_opt_in else "not required (off-platform opt-in accepted)"
	found.append(
		rules.Observation(
			rules.CONSENT,
			rules.OK,
			f"Checked per contact at send time; recorded opt-in {opt_in}",
			source=rules.SOURCE_LOCAL,
		)
	)
	return found


def _adapter_for(account: str):
	doc = frappe.get_doc("Relay Account", account)
	provider = send_policy.provider_of(account)
	if not provider:
		frappe.throw(f"Relay Account {account} has no channel")
	return get_adapter(provider, doc)


def refresh_capability(account: str) -> list:
	"""Re-read one account's capability from its provider and its own counters.

	Read-only toward the provider. Commits: it is a job and a console
	command, not a request handler. Returns the capability report.
	"""
	if not frappe.db.exists("Relay Account", account):
		frappe.throw(f"Relay Account {account!r} does not exist")
	now = frappe.utils.now_datetime()
	adapter = _adapter_for(account)
	polled = adapter.fetch_capabilities()
	previous_identity = send_policy.load_observations(account).get(rules.IDENTITY)
	for observation in _disambiguate_20003(polled, previous_identity):
		apply_observation(account, observation, now)
	if send_policy.provider_of(account) in rules.WHATSAPP_PROVIDERS:
		# Local counters after the poll, so they compare against the fresh limit.
		for observation in local_observations(account, now):
			if observation.dimension == rules.MESSAGING_LIMIT and observation.status == rules.OK:
				# The poll's own row already says what the limit is; the local
				# count adds to it only when it changes the verdict.
				apply_observation(
					account,
					rules.Observation(
						rules.MESSAGING_LIMIT,
						rules.OK,
						observation.detail,
						observation.provider_value,
						rules.SOURCE_POLL,
					),
					now,
				)
				continue
			apply_observation(account, observation, now)
	frappe.db.commit()
	return capability_report(account)


def _disambiguate_20003(observations: list, previous_identity) -> list:
	"""A 20003 seen during the poll lands on `credentials` when the identity is
	known approved -- from this poll, or from the last one if this poll could
	not read Trust Hub at all."""
	fresh = next((o for o in observations if o.dimension == rules.IDENTITY and o.code != "20003"), None)
	identity = fresh or previous_identity
	out = []
	for observation in observations:
		if observation.code == "20003" and observation.dimension == rules.IDENTITY:
			observation = rules.observation_for_error(
				20003, frappe.utils.now_datetime(), observation.detail, identity=identity
			)
			observation = rules.Observation(
				observation.dimension,
				observation.status,
				observation.detail,
				source=rules.SOURCE_POLL,
				code="20003",
			)
			if (
				observation.dimension == rules.IDENTITY
				and fresh is not None
				and fresh.status != rules.UNKNOWN
			):
				continue  # the fresh Trust Hub read already decided identity
		out.append(observation)
	return out


def refresh_all_capabilities():
	"""Hourly: refresh every Active WhatsApp account. One failure does not stop the rest."""
	for account in _whatsapp_accounts():
		frappe.db.savepoint("capability_refresh")
		try:
			refresh_capability(account)
		except Exception:
			frappe.db.rollback(save_point="capability_refresh")
			frappe.log_error(
				title=f"Relay Capability Not Refreshed: {account}", message=frappe.get_traceback()
			)


def _whatsapp_accounts() -> list:
	channels = frappe.get_all(
		"Relay Channel", filters={"provider": ["in", list(rules.WHATSAPP_PROVIDERS)]}, pluck="name"
	)
	if not channels:
		return []
	return frappe.get_all(
		"Relay Account",
		filters={"channel": ["in", channels], "status": "Active"},
		pluck="name",
		order_by="name asc",
	)


def capability_report(account: str) -> list:
	"""One dict per dimension, in DIMENSIONS order; a dimension never observed reads Unknown."""
	rows = {
		row.dimension: row
		for row in frappe.get_all(
			"Relay Account Capability",
			filters={"account": account},
			fields=[
				"dimension",
				"status",
				"detail",
				"provider_value",
				"profile_type",
				"source",
				"code",
				"converting",
				"facts",
				"observed_at",
				"expires_at",
				"next_check",
			],
		)
	}
	now = frappe.utils.now_datetime()
	report = []
	for dimension in rules.DIMENSIONS:
		row = rows.get(dimension)
		if not row:
			report.append({"dimension": dimension, "status": rules.UNKNOWN, "detail": "Never observed"})
			continue
		entry = dict(row)
		if row.expires_at and now > frappe.utils.get_datetime(row.expires_at):
			entry["status"] = rules.UNKNOWN
			entry["detail"] = "expired: " + (row.detail or "")
		report.append(entry)
	return report


def capability_summary(account: str) -> dict:
	"""Report + the per-type capability table + destination facts, for a UI."""
	report = capability_report(account)
	identity = next((r for r in report if r["dimension"] == rules.IDENTITY), {})
	profile_type = identity.get("profile_type") or rules.PROFILE_UNKNOWN
	return {
		"account": account,
		"capabilities": report,
		"profile_type": profile_type,
		"profile_capabilities": rules.capability_table(profile_type),
		"destinations": rules.DESTINATIONS,
		"sms": rules.REASONS["sms.not_offered"],
	}


def record_provider_error(
	account: str,
	code,
	message: str = "",
	contact: str = "",
	template: str = "",
	source: str = rules.SOURCE_REFUSAL,
) -> bool:
	"""Update the dimension a provider refusal reveals. True if the code was understood.

	Never raises: it runs inside the queue's and the webhook's failure paths,
	which must still land their own outcome. A failure here is logged.
	"""
	meaning = rules.meaning_of(code)
	if meaning is None or not account:
		return False
	try:
		now = frappe.utils.now_datetime()
		number = rules.normalize_code(code)
		identity = send_policy.load_observations(account).get(rules.IDENTITY)
		observation = rules.observation_for_error(number, now, message, identity=identity)
		if meaning.scope != "account" and observation.expires_at is None:
			observation = rules.Observation(
				observation.dimension,
				observation.status,
				observation.detail + (f" (contact {contact})" if contact else ""),
				source=source,
				code=observation.code,
				expires_at=now + INFORMATIONAL_TTL,
			)
		elif source != rules.SOURCE_REFUSAL:
			observation = rules.Observation(
				observation.dimension,
				observation.status,
				observation.detail,
				source=source,
				code=observation.code,
				expires_at=observation.expires_at,
			)
		apply_observation(account, observation, now)
		if contact:
			_apply_to_contact(number, account, contact, now)
		if template and number in rules.TEMPLATE_STATUS_FOR_CODE:
			_apply_to_template(template, rules.TEMPLATE_STATUS_FOR_CODE[number])
	except Exception:
		frappe.log_error(
			title=f"Relay Capability Not Recorded: {account} {code}", message=frappe.get_traceback()
		)
		return False
	return True


def _apply_to_contact(number: int, account: str, contact: str, now):
	if number in rules.CONTACT_STOP_CODES:
		from relay.compliance.consent import process_stop_request

		doc = frappe.get_doc("Relay Contact", contact)
		if not doc.is_blocked:
			process_stop_request(
				doc,
				account=account,
				source="Provider",
				notes=f"The provider refused a send with {number}: the recipient has unsubscribed",
			)
	elif number in rules.MARKETING_STOP_CODES:
		frappe.db.set_value("Relay Contact", contact, "marketing_opt_out", 1)
	elif number in rules.MARKETING_HOLD_CODES:
		meaning = rules.ERROR_MEANINGS[number]
		frappe.db.set_value("Relay Contact", contact, "marketing_hold_until", now + meaning.ttl)


def _apply_to_template(template: str, status: str):
	from relay.integrations.base_adapter import TemplateStatusEvent
	from relay.integrations.template_status import apply_template_status

	provider_id = frappe.db.get_value("Relay Template", template, "provider_template_id")
	if provider_id:
		apply_template_status(
			TemplateStatusEvent(provider_template_id=provider_id, status=status, provider_status=status)
		)


#: The confirmation word the live check requires, so it cannot run by accident.
LIVE_CHECK_CONFIRM = "SEND-ONE"


def live_whatsapp_check(
	account: str,
	to: str,
	confirm: str = "",
	template: str = "",
	template_parameters: str = "",
	body: str = "",
) -> dict:
	"""Send exactly ONE WhatsApp message to an operator-allow-listed number.

	The proof that WhatsApp works on the account's profile type (open
	question 1 of twilio-profile-types.md). Guarded three ways: `to` must be
	in site_config `relay_live_check_allowlist` (a list the OPERATOR sets),
	`confirm` must be "SEND-ONE", and it refuses inside a test run. It goes
	through `send_message`, so `can_send` decides first, then dispatches
	just that queue row and reports what Twilio said.

	    bench --site <site> set-config --parse relay_live_check_allowlist '["1767XXXXXXX"]'
	    bench --site <site> execute relay.integrations.capability.live_whatsapp_check \
	        --kwargs '{"account": "<account>", "to": "1767XXXXXXX", "confirm": "SEND-ONE", "template": "<Relay Template>"}'
	"""
	from relay.queue.outbound_queue import _process_single
	from relay.relay.doctype.relay_message.relay_message import send_message

	if frappe.flags.in_test:
		frappe.throw("The live WhatsApp check never runs inside tests")
	if confirm != LIVE_CHECK_CONFIRM:
		frappe.throw(f'Pass confirm="{LIVE_CHECK_CONFIRM}" to send one real WhatsApp message')
	number = (to or "").strip().lstrip("+")
	allowed = {str(n).strip().lstrip("+") for n in (frappe.conf.get("relay_live_check_allowlist") or [])}
	if not number or number not in allowed:
		frappe.throw(
			"The live check sends only to a number the operator listed in site_config "
			"relay_live_check_allowlist; this one is not listed"
		)

	report = refresh_capability(account)
	result = send_message(
		recipient_type="Phone",
		recipient_value=number,
		account=account,
		template=template,
		template_parameters=frappe.parse_json(template_parameters) if template_parameters else None,
		message_body=body,
	)
	queued = frappe.get_all(
		"Relay Outbound Queue",
		filters={"thread": result["thread_id"], "status": "Queued"},
		order_by="creation desc",
		pluck="name",
		limit=1,
	)
	outcome = _process_single(queued[0]) if queued else "not queued"
	message = frappe.db.get_value(
		"Relay Message", result["message_id"], ["status", "message_id", "error_log"], as_dict=True
	)
	queue = (
		frappe.db.get_value("Relay Outbound Queue", queued[0], ["status", "error_log"], as_dict=True)
		if queued
		else None
	)
	return {"capability": report, "outcome": outcome, "message": message, "queue": queue}
