# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Provider read-API state -> observations (#46): Twilio Senders v2 and
Content approvals, Meta's phone-number node, documented limits."""

import re

from relay.compliance.capability.media import MEDIA_RULES
from relay.compliance.capability.reasons import REASONS
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	MB,
	MEDIA,
	MESSAGING_LIMIT,
	META,
	OK,
	QUALITY,
	SENDER,
	SOURCE_DOCUMENTED,
	STARTING_LIMIT,
	TEMPLATE,
	THROUGHPUT,
	UNKNOWN,
	WARNING,
	Observation,
)

#: Senders API v2 status enum (twilio-oai twilio_messaging_v2.json,
#: channels_sender_enum_status; https://www.twilio.com/docs/whatsapp/api/senders).
SENDER_ONLINE = frozenset({"ONLINE", "ONLINE:UPDATING"})
SENDER_STATUSES = frozenset(
	{
		"CREATING",
		"ONLINE",
		"OFFLINE",
		"PENDING_VERIFICATION",
		"VERIFYING",
		"ONLINE:UPDATING",
		"TWILIO_REVIEW",
		"DRAFT",
		"STUBBED",
	}
)

_LIMIT = re.compile(r"(?P<n>\d+(?:\.\d+)?)\s*(?P<k>[KkMm]?)")


def parse_messaging_limit(value: str) -> tuple[bool, int | None]:
	"""`"250 Customers/24hr"`, `"10K Customers/24hr"`, `"TIER_2K"`, `"Unlimited"`.

	Returns (known, limit); limit None with known True means unlimited.
	Twilio's documented example is "10K Customers/24hr"; Meta's is "TIER_250".
	Other spellings are UNCONFIRMED, so anything unparseable is unknown --
	never unlimited.
	"""
	raw = (value or "").strip()
	if not raw:
		return False, None
	if "UNLIMITED" in raw.upper():
		return True, None
	match = _LIMIT.search(raw)
	if not match:
		return False, None
	number = float(match["n"])
	scale = {"": 1, "K": 1_000, "M": 1_000_000}[match["k"].upper()]
	return True, int(number * scale)


def _quality_observation(rating: str) -> Observation:
	"""Quality from Twilio `properties.quality_rating` or Meta `quality_rating`.

	Meta: GREEN/YELLOW/RED/NA. Twilio documents only the example "HIGH"; its
	other values are UNCONFIRMED and read as MEDIUM/LOW by analogy. Since
	2025-10-07 a low rating no longer lowers the messaging limit
	(https://developers.facebook.com/documentation/business-messaging/whatsapp/upcoming-messaging-limits-changes),
	so it warns and never blocks; only a 131048 refusal blocks.
	"""
	raw = (rating or "").strip().upper()
	if raw in ("GREEN", "HIGH"):
		return Observation(QUALITY, OK, f"Quality rating {raw}", provider_value=raw)
	if raw in ("YELLOW", "MEDIUM", "RED", "LOW"):
		return Observation(
			QUALITY,
			WARNING,
			f"Quality rating {raw}: blocks automatic limit increases and risks throttling",
			provider_value=raw,
		)
	return Observation(QUALITY, UNKNOWN, f"Quality rating {raw or 'not reported'}", provider_value=raw)


def twilio_sender_observations(senders: list, sender_id: str) -> list:
	"""Sender, messaging limit and quality from Senders API v2 for one sender."""
	wanted = (sender_id or "").strip()
	sender = next((s for s in senders or [] if (s.get("sender_id") or "") == wanted), None)
	if sender is None:
		listed = ", ".join(s.get("sender_id") or "?" for s in senders or []) or "none"
		return [
			Observation(
				SENDER,
				BLOCKED,
				REASONS["wa.sender.missing"].format(sender=wanted) + f" (Senders on the account: {listed}.)",
				provider_value="missing",
				facts={"sender_id": wanted, "senders": [s.get("sender_id") for s in senders or []]},
			),
			Observation(MESSAGING_LIMIT, UNKNOWN, "No sender, so no messaging limit"),
			Observation(QUALITY, UNKNOWN, "No sender, so no quality rating"),
		]

	status = (sender.get("status") or "").upper()
	reasons = "; ".join(f"{r.get('code')}: {r.get('message')}" for r in (sender.get("offline_reasons") or []))
	name_status = (sender.get("pending_display_name_status") or "").upper()
	properties = sender.get("properties") or {}
	facts = {
		"sender_sid": sender.get("sid"),
		"sender_id": wanted,
		"status": status,
		"offline_reasons": sender.get("offline_reasons") or [],
		"pending_display_name_status": name_status,
		"messaging_limit": properties.get("messaging_limit"),
		"quality_rating": properties.get("quality_rating"),
	}
	if status in SENDER_ONLINE:
		sender_obs = Observation(SENDER, OK, f"Sender {wanted} is {status}", status, facts=facts)
	elif status in SENDER_STATUSES:
		detail = REASONS["wa.sender.not_online"].format(status=status)
		sender_obs = Observation(
			SENDER, BLOCKED, detail + (f" ({reasons})" if reasons else ""), status, facts=facts
		)
	else:
		sender_obs = Observation(
			SENDER, UNKNOWN, f"Sender {wanted} reports unknown status {status!r}", status, facts=facts
		)
	if name_status == "DECLINED" and sender_obs.status == OK:
		sender_obs = Observation(
			SENDER, WARNING, REASONS["wa.displayname.rejected"], f"{status}/{name_status}", facts=facts
		)

	limit_raw = properties.get("messaging_limit") or ""
	known, limit = parse_messaging_limit(limit_raw)
	if name_status == "DECLINED" and known:
		limit = STARTING_LIMIT if limit is None else min(limit, STARTING_LIMIT)
	if not known:
		limit_obs = Observation(
			MESSAGING_LIMIT, UNKNOWN, "Messaging limit not reported", provider_value=limit_raw
		)
	else:
		limit_obs = _limit_observation(
			limit, limit_raw if limit is None or name_status != "DECLINED" else str(limit)
		)
	return [sender_obs, limit_obs, _quality_observation(properties.get("quality_rating") or "")]


def _limit_observation(limit: int | None, provider_value: str) -> Observation:
	"""A known messaging limit. At the starting tier it warns with the
	unverified-portfolio copy: 250 lifts only through Meta business
	verification or a scaling path (/whatsapp/messaging-limits, CONFIRMED)."""
	if limit is not None and limit <= STARTING_LIMIT:
		return Observation(
			MESSAGING_LIMIT, WARNING, REASONS["wa.meta.unverified"].format(limit=limit), provider_value
		)
	return Observation(
		MESSAGING_LIMIT,
		OK,
		f"{'Unlimited' if limit is None else limit} distinct recipients of business-initiated "
		"messages per rolling 24h, shared by the business portfolio",
		provider_value,
	)


#: Content API WhatsApp approval statuses
#: (https://www.twilio.com/docs/content/content-types-overview).
def twilio_template_observation(contents: list, known_sids: set | None = None) -> Observation:
	"""Account-level template summary from ContentAndApprovals.

	`known_sids` limits the summary to the Content SIDs relay holds. The
	per-template status stays owned by relay.integrations.template_status.
	"""
	counts: dict[str, int] = {}
	troubled = []
	for content in contents or []:
		if known_sids is not None and content.get("sid") not in known_sids:
			continue
		approval = content.get("approval_requests") or {}
		status = (approval.get("status") or "unsubmitted").lower()
		counts[status] = counts.get(status, 0) + 1
		if status in ("paused", "disabled", "rejected"):
			troubled.append(
				f"{approval.get('name') or content.get('friendly_name') or content.get('sid')}: {status}"
			)
	if not counts:
		return Observation(TEMPLATE, UNKNOWN, "No WhatsApp templates found", provider_value="0")
	summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
	if troubled:
		return Observation(TEMPLATE, WARNING, f"{summary}. Not sendable: {'; '.join(troubled)}", summary)
	if counts.get("approved"):
		return Observation(TEMPLATE, OK, summary, provider_value=summary)
	return Observation(TEMPLATE, WARNING, f"{summary}. None approved yet", provider_value=summary)


#: Relay Template statuses that cannot be sent (relay_template.json).
_NOT_SENDABLE = ("Rejected", "Paused", "Disabled")


def relay_template_observation(rows: list) -> Observation:
	"""The template dimension from relay's own Relay Templates (#47).

	`rows` are the templates relay has submitted (they hold a provider id):
	dicts of name, status, category and requested_category -- the category
	relay asked for at submission. A category that differs from it is a
	recategorisation by WhatsApp ("If you selected UTILITY... and WhatsApp
	determined it should be MARKETING, the template is approved as
	MARKETING":
	https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-categorization),
	shown as a Warning so it is revisited rather than silently billed.
	"""
	if not rows:
		return Observation(TEMPLATE, UNKNOWN, "No WhatsApp templates found", provider_value="0")
	counts: dict[str, int] = {}
	troubled, moved, moved_names = [], [], []
	for row in rows:
		status = row.get("status") or "Draft"
		counts[status] = counts.get(status, 0) + 1
		if status in _NOT_SENDABLE:
			troubled.append(f"{row.get('name')}: {status}")
		requested = (row.get("requested_category") or "").upper()
		category = (row.get("category") or "").upper()
		if requested and category and requested != category:
			moved.append(f"{row.get('name')} {requested} -> {category}")
			moved_names.append(row.get("name"))
	summary = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
	notes = []
	if troubled:
		notes.append(f"Not sendable: {'; '.join(troubled)}")
	if moved:
		notes.append(f"Recategorised by WhatsApp: {'; '.join(moved)}")
	facts = {"counts": counts, "recategorised": moved_names}
	if notes:
		return Observation(TEMPLATE, WARNING, f"{summary}. {'. '.join(notes)}", summary, facts=facts)
	if counts.get("Approved"):
		return Observation(TEMPLATE, OK, summary, provider_value=summary, facts=facts)
	return Observation(TEMPLATE, WARNING, f"{summary}. None approved yet", summary, facts=facts)


def combine_template_observations(provider: Observation, local: Observation) -> Observation:
	"""Which template observation stands after a poll (#47).

	The provider's account-wide list wins, except when it found nothing relay
	knows about (relay's per-template poll then has the better answer) or
	when relay saw a recategorisation the list does not show.
	"""
	if (local.facts or {}).get("recategorised"):
		return local
	if provider.status == UNKNOWN and local.status != UNKNOWN:
		return local
	return provider


#: Meta phone-number `status` (connection) enum
#: (https://developers.facebook.com/documentation/business-messaging/whatsapp/reference/whatsapp-business-phone-number/whatsapp-business-account-phone-number-api):
#: "Business phone numbers must have a status of 'connected'".
#: CONFLICTING: the enum still lists FLAGGED and MESSAGING_LIMIT_TIER_*, which
#: the limits-changes page says no longer occur; they are read as Warning
#: (connected-but-noted), never OK and never silently ignored.
def meta_phone_observations(node: dict) -> list:
	"""Sender, messaging limit, quality and throughput from Meta's phone-number node."""
	status = (node.get("status") or "").upper()
	name_status = (node.get("name_status") or "").upper()
	if status == "CONNECTED":
		sender = Observation(SENDER, OK, "Phone number is CONNECTED", provider_value=status)
	elif status.startswith("MESSAGING_LIMIT_TIER") or status == "FLAGGED":
		sender = Observation(
			SENDER, WARNING, f"Phone number reports {status} (a deprecated state)", provider_value=status
		)
	elif status:
		sender = Observation(
			SENDER, BLOCKED, f"Phone number is {status}, not CONNECTED", provider_value=status
		)
	else:
		sender = Observation(SENDER, UNKNOWN, "Phone number status not reported")
	if name_status == "DECLINED" and sender.status == OK:
		sender = Observation(
			SENDER,
			WARNING,
			REASONS["wa.displayname.rejected"],
			provider_value=f"{status}/{name_status}",
		)

	limit_raw = node.get("whatsapp_business_manager_messaging_limit") or ""
	known, limit = parse_messaging_limit(limit_raw)
	if name_status == "DECLINED" and known:
		limit = STARTING_LIMIT if limit is None else min(limit, STARTING_LIMIT)
	limit_obs = (
		_limit_observation(
			limit, str(limit) if limit is not None and name_status == "DECLINED" else limit_raw
		)
		if known
		else Observation(MESSAGING_LIMIT, UNKNOWN, "Messaging limit not reported", provider_value=limit_raw)
	)

	throughput = (node.get("throughput") or {}).get("level") or ""
	throughput_obs = (
		Observation(THROUGHPUT, OK, f"Throughput level {throughput}", provider_value=throughput)
		if throughput
		else documented_throughput(META)
	)
	return [sender, limit_obs, _quality_observation(node.get("quality_rating") or ""), throughput_obs]


def documented_throughput(provider: str) -> Observation:
	"""Throughput as documented. Relay's queue sends at most 50 rows a minute,
	far under either limit, so it is reported, never enforced.

	Twilio: "each WhatsApp sender supports up to 80 messages per second"
	(https://www.twilio.com/docs/whatsapp/best-practices-and-faqs). Meta: "up to
	80 messages per second (mps) by default" (/whatsapp/throughput). CONFIRMED.
	"""
	return Observation(
		THROUGHPUT, OK, f"{provider}: up to 80 messages per second per sender", "80 mps", SOURCE_DOCUMENTED
	)


def documented_media(provider: str) -> Observation:
	limits = MEDIA_RULES.get(provider)
	if not limits:
		return Observation(MEDIA, UNKNOWN, "No media rules for this provider", source=SOURCE_DOCUMENTED)
	parts = sorted({f"{rule[1] // MB} MB {rule[0]}" for rule in limits.values()})
	return Observation(MEDIA, OK, f"{provider}: " + ", ".join(parts), source=SOURCE_DOCUMENTED)
