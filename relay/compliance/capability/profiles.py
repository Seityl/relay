# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Twilio Trust Hub identity: status, profile type and converting (#46).

The type is for DISPLAY only (operator ruling 2026-12-07): each pharmacy has
its own Twilio account and profile, and no official page ties WhatsApp to the
profile type (twilio-profile-types.md §(a) row 2, UNCONFIRMED), so nothing is
refused because of it. Only the status gates: Twilio refuses an account whose
primary profile is not approved (20003).
"""

from dataclasses import dataclass

from relay.compliance.capability.reasons import REASONS
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	IDENTITY,
	OK,
	Observation,
)

#: Trust Hub CustomerProfiles.status (twilio-oai spec/json/twilio_trusthub_v1.json,
#: customer_profile_enum_status; https://www.twilio.com/docs/trust-hub/trusthub-rest-api/customer-profiles).
#: "none" is relay's: no primary profile exists.
PROFILE_STATUSES = ("none", "draft", "pending-review", "in-review", "twilio-rejected", "twilio-approved")
PROFILE_APPROVED = "twilio-approved"
PROFILE_REVIEWING = frozenset({"pending-review", "in-review"})

PROFILE_INDIVIDUAL = "individual"
PROFILE_BUSINESS = "business"
PROFILE_UNKNOWN = "unknown"
PROFILE_TYPES = (PROFILE_INDIVIDUAL, PROFILE_BUSINESS, PROFILE_UNKNOWN)

#: The business EndUser type the Business primary policy requires
#: (twilio-profile-types.md §(a) "API fields", CONFIRMED). The individual
#: counterpart's name is not documented (UNCONFIRMED); it is recorded as seen.
BUSINESS_END_USER = "customer_profile_business_information"


@dataclass(frozen=True)
class TrustHubProfile:
	"""One CustomerProfile with what the adapter resolved about it at runtime."""

	sid: str = ""
	status: str = ""
	policy_sid: str = ""
	friendly_name: str = ""
	#: GET /v1/Policies/{policy_sid} -> friendly_name, e.g.
	#: "Primary Customer Profile of type Business" (Policies doc, CONFIRMED).
	policy_name: str = ""
	#: EntityAssignments -> EndUsers: the EndUser types attached.
	end_user_types: tuple = ()
	errors: tuple = ()


def is_primary_policy(policy_name: str) -> bool:
	"""A primary profile's policy names itself so ("Primary Customer Profile of
	type ..."). Twilio publishes neither primary policy SID, so none is
	hardcoded; the name is read at runtime."""
	return "primary" in (policy_name or "").lower()


def profile_type_of(profile: TrustHubProfile) -> str:
	"""individual | business | unknown, from runtime facts only.

	The Policy friendly_name names the type ("... of type Business"); the
	individual policy's wording is not documented, so "individual" in it (or
	in an EndUser type) reads as Individual and anything else is unknown.
	"""
	name = (profile.policy_name or "").lower()
	types = {t.lower() for t in profile.end_user_types}
	if "business" in name or BUSINESS_END_USER in types:
		return PROFILE_BUSINESS
	if "individual" in name or any("individual" in t for t in types):
		return PROFILE_INDIVIDUAL
	return PROFILE_UNKNOWN


def identity_observation(profiles: list) -> Observation:
	"""Identity -- status, type and the converting flag -- from Trust Hub.

	The primary profile is re-resolved on every refresh by listing, never by a
	cached BU SID: whether conversion keeps the BU SID is UNCONFIRMED
	(twilio-profile-types.md §(c)). When two primary profiles exist (an
	approved individual and a business submission), the approved one decides
	the status and the other sets `converting`.
	"""
	primaries = [p for p in profiles if is_primary_policy(p.policy_name)]
	if not primaries:
		# No profile names itself primary. A profile whose policy name could
		# not be read may be the primary under a name relay does not know.
		primaries = [p for p in profiles if not p.policy_name]
	if not primaries:
		return Observation(
			IDENTITY,
			BLOCKED,
			REASONS["profile.none"],
			provider_value="none",
			profile_type=PROFILE_UNKNOWN,
			facts={"profile_status": "none", "profiles": [_profile_facts(p) for p in profiles]},
		)

	approved = [p for p in primaries if (p.status or "").lower() == PROFILE_APPROVED]
	chosen = approved[0] if approved else primaries[0]
	status = (chosen.status or "").lower()
	profile_type = profile_type_of(chosen)
	converting = bool(
		approved
		and profile_type == PROFILE_INDIVIDUAL
		and any(
			p is not chosen
			and profile_type_of(p) == PROFILE_BUSINESS
			and (p.status or "").lower() in PROFILE_REVIEWING
			for p in primaries
		)
	)
	facts = {
		"profile_status": status,
		"profile_sid": chosen.sid,
		"policy_sid": chosen.policy_sid,
		"policy_friendly_name": chosen.policy_name,
		"end_user_types": list(chosen.end_user_types),
		"converting": converting,
		"profiles": [_profile_facts(p) for p in profiles],
	}
	value = f"{status}/{profile_type}"
	if status == PROFILE_APPROVED:
		# Approved is OK whatever the type: the type is shown, not enforced.
		detail = REASONS["profile.converting"] if converting else REASONS[f"profile.approved.{profile_type}"]
		return Observation(IDENTITY, OK, detail, value, profile_type=profile_type, facts=facts)

	key = {
		"twilio-rejected": "profile.rejected",
		"draft": "profile.draft",
	}.get(status, "profile.reviewing")
	detail = REASONS[key]
	if chosen.errors:
		detail += " Twilio's rejection codes: " + ", ".join(str(e) for e in chosen.errors) + "."
	return Observation(IDENTITY, BLOCKED, detail, value, profile_type=profile_type, facts=facts)


def _profile_facts(profile: TrustHubProfile) -> dict:
	return {
		"sid": profile.sid,
		"status": profile.status,
		"policy_sid": profile.policy_sid,
		"policy_friendly_name": profile.policy_name,
	}
