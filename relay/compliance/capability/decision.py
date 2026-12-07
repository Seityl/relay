# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""`decide`: whether one send may go, over a snapshot (#46)."""

from datetime import datetime

from relay.compliance.capability.errors import PREEMPTED
from relay.compliance.capability.media import check_media
from relay.compliance.capability.profiles import DENIED, PROFILE_CAPABILITIES, WHATSAPP_SEND
from relay.compliance.capability.reasons import REASONS
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	CONSENT,
	CREDENTIALS,
	IDENTITY,
	KIND_MEDIA,
	KIND_REPLY,
	MESSAGING_LIMIT,
	OK,
	QUALITY,
	SENDER,
	SERVICE_FREE_TIER,
	SERVICE_TIER,
	SESSION_WINDOW,
	TEMPLATE,
	UNKNOWN,
	WARNING,
	ContactState,
	Decision,
	MediaSpec,
	Observation,
	Snapshot,
	TemplateState,
	parse_kind,
)

# --- the decision -------------------------------------------------------


def effective(observation: Observation | None, now: datetime) -> Observation | None:
	"""An expired refusal-derived fact is no longer trusted: it reads Unknown."""
	if observation is None:
		return None
	if observation.expires_at is not None and now > observation.expires_at:
		return Observation(observation.dimension, UNKNOWN, "expired: " + observation.detail)
	return observation


def _profile_denial(snapshot: Snapshot) -> Decision | None:
	"""PROFILE_CAPABILITIES says this profile type may not send WhatsApp at all.

	Today the table allows WhatsApp for every known type (UNCONFIRMED that
	the type matters), so this refuses nothing; it is the seam where a
	confirmed restriction lands as data. An unknown type is not refused.
	"""
	rule = PROFILE_CAPABILITIES.get((snapshot.profile_type, WHATSAPP_SEND))
	if rule is not None and rule.level == DENIED:
		return _refuse(snapshot, IDENTITY, rule.reason)
	return None


def _refuse(snapshot: Snapshot, dimension: str, reason: str, code: str = "") -> Decision:
	return Decision(False, reason, code or PREEMPTED.get((snapshot.provider, dimension), ""), dimension)


def decide(
	snapshot: Snapshot,
	contact: ContactState,
	kind: str,
	now: datetime,
	template: TemplateState | None = None,
	media: MediaSpec | None = None,
) -> Decision:
	"""Whether one send may go, and if not which dimension refuses it.

	Only positive evidence refuses: an Unknown dimension never blocks, so an
	account that has not been polled yet behaves as relay did before #46.
	The order is account-wide gates first (nothing can go), then the
	contact, then the kind's own rules.
	"""
	base, category = parse_kind(kind)

	if contact.blocked:
		return _refuse(snapshot, CONSENT, REASONS["consent.optout"])

	if not snapshot.whatsapp:
		return Decision(True)

	for dimension in (IDENTITY, CREDENTIALS, SENDER, QUALITY):
		observation = effective(snapshot.observations.get(dimension), now)
		if observation and observation.status == BLOCKED:
			return _refuse(snapshot, dimension, observation.detail, observation.code)

	if base in (KIND_REPLY, KIND_MEDIA):
		denied = _profile_denial(snapshot)
		if denied:
			return denied
		if contact.window_open is False:
			return _refuse(
				snapshot,
				SESSION_WINDOW,
				REASONS["wa.outside_24h_window"]
				+ (f" ({contact.window_detail})" if contact.window_detail else ""),
			)
		if not snapshot.billing_method_on_file and snapshot.service_messages_month >= SERVICE_FREE_TIER:
			return _refuse(
				snapshot,
				SERVICE_TIER,
				REASONS["service_tier.exhausted"].format(limit=SERVICE_FREE_TIER),
			)
		if base == KIND_MEDIA:
			return check_media(snapshot.provider, media)
		return Decision(True)

	# Templates.
	if template is not None:
		if template.status == "Paused":
			return _refuse(
				snapshot, TEMPLATE, REASONS["template.paused"].format(name=template.name), "132015"
			)
		if template.status == "Disabled":
			return _refuse(
				snapshot, TEMPLATE, REASONS["template.disabled"].format(name=template.name), "132016"
			)
		if template.status != "Approved":
			return _refuse(
				snapshot,
				TEMPLATE,
				REASONS["template.not_approved"].format(
					name=template.name, status=template.status or "no status"
				),
			)
		# The provider's category is the truth: Meta re-categorises
		# (template-categorization, 2025-04-09).
		category = (template.category or category).upper()

	denied = _profile_denial(snapshot)
	if denied:
		return denied

	if category == "MARKETING":
		if contact.marketing_opt_out:
			return _refuse(snapshot, CONSENT, REASONS["consent.marketing_stop"], "131050")
		if contact.marketing_hold_until and now < contact.marketing_hold_until:
			return _refuse(
				snapshot,
				CONSENT,
				REASONS["consent.marketing_hold"].format(until=contact.marketing_hold_until),
				"131049",
			)

	business_initiated = contact.window_open is not True
	if not business_initiated:
		return Decision(True)

	if snapshot.require_recorded_opt_in and not contact.opt_in_recorded:
		return _refuse(snapshot, CONSENT, REASONS["consent.opt_in_missing"], "")

	if not contact.counted_in_24h:
		observation = effective(snapshot.observations.get(MESSAGING_LIMIT), now)
		if observation and observation.status == BLOCKED:
			return _refuse(snapshot, MESSAGING_LIMIT, observation.detail, observation.code)
		if (
			snapshot.messaging_limit is not None
			and snapshot.distinct_recipients_24h >= snapshot.messaging_limit
		):
			return _refuse(
				snapshot,
				MESSAGING_LIMIT,
				REASONS["wa.limit.reached"].format(limit=snapshot.messaging_limit)
				+ f" ({snapshot.distinct_recipients_24h} used.)",
			)
	return Decision(True)


def summarize(observations: list) -> tuple[str, str]:
	"""(health status, message) from an account's observations.

	Failed if any dimension is Blocked; OK if the provider-polled dimensions
	are all known; otherwise Unknown. Used as the adapter's check_health.
	"""
	blocked = [o for o in observations if o.status == BLOCKED]
	if blocked:
		return "Failed", "; ".join(f"{o.dimension}: {o.detail}" for o in blocked)
	unknown = [o.dimension for o in observations if o.status == UNKNOWN]
	warnings = [f"{o.dimension}: {o.detail}" for o in observations if o.status == WARNING]
	if not observations or unknown:
		return "Unknown", "Not known: " + ", ".join(unknown or ["everything"]) + (
			("; " + "; ".join(warnings)) if warnings else ""
		)
	return "OK", "; ".join(warnings) if warnings else "Every capability dimension is OK"
