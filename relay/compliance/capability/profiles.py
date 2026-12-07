# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Twilio Trust Hub identity: status, profile type, converting; the per-type
capability table and destination facts, as data (#46)."""

from dataclasses import dataclass

from relay.compliance.capability.reasons import REASONS
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	IDENTITY,
	OK,
	WARNING,
	Observation,
)

# --- provider state -> observations -------------------------------------

#: Trust Hub CustomerProfiles.status (twilio-oai spec/json/twilio_trusthub_v1.json,
#: customer_profile_enum_status; https://www.twilio.com/docs/trust-hub/trusthub-rest-api/customer-profiles).
#: "none" is relay's: no primary profile exists.
PROFILE_STATUSES = ("none", "draft", "pending-review", "in-review", "twilio-rejected", "twilio-approved")
PROFILE_APPROVED = "twilio-approved"
PROFILE_REVIEWING = frozenset({"pending-review", "in-review"})

PROFILE_INDIVIDUAL = "individual"
PROFILE_BUSINESS_DIRECT = "business_direct"
PROFILE_BUSINESS_ISV = "business_isv"
PROFILE_UNKNOWN = "unknown"
PROFILE_TYPES = (PROFILE_INDIVIDUAL, PROFILE_BUSINESS_DIRECT, PROFILE_BUSINESS_ISV, PROFILE_UNKNOWN)

#: Trust Hub policies that are published and are NOT a primary profile's
#: policy, so a profile under one is never taken for the primary. Twilio
#: publishes neither primary policy SID (UNCONFIRMED in
#: twilio-profile-types.md §(a) "API fields"), so the primary is found by the
#: Policy's friendly_name at runtime -- never by a hardcoded primary SID.
#: https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/onboarding-isv-api (secondary, A2P trust product)
#: https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/onboarding-isv-api-sole-prop-new (starter, sole-prop trust product)
NON_PRIMARY_POLICIES = {
	"RNdfbf3fae0e1107f8aded0e7cead80bf5": "Secondary Customer Profile",
	"RN806dd6cd175f314e1f96a9727ee271f4": "Starter Customer Profile",
	"RN670d5d2e282a6130ae063b234b6019c8": "Sole Proprietor A2P Trust Product",
	"RNb0d4771c2c98518d916a3d4cd70a8f8b": "A2P Messaging Profile Trust Product",
}

#: The business EndUser's `business_identity` attribute. "direct_customer" is
#: documented (onboarding-isv-api, the EndUser example); the ISV value's exact
#: spelling is not, so anything naming "isv" reads as ISV (UNCONFIRMED).
BUSINESS_IDENTITY_DIRECT = "direct_customer"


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
	#: EntityAssignments -> EndUsers: the EndUser types attached, and the
	#: business EndUser's attributes (customer_profile_business_information).
	end_user_types: tuple = ()
	business_identity: str = ""
	errors: tuple = ()


def is_primary_policy(policy_sid: str, policy_name: str) -> bool:
	if policy_sid in NON_PRIMARY_POLICIES:
		return False
	return "primary" in (policy_name or "").lower()


def profile_type_of(profile: TrustHubProfile) -> str:
	"""individual | business_direct | business_isv | unknown, from runtime facts only.

	The Policy friendly_name names the type ("... of type Business"); the
	individual policy's name is not documented, so "individual" in it is
	read as Individual and anything else is unknown (UNCONFIRMED). A business
	profile is split by its EndUser's business_identity.
	"""
	name = (profile.policy_name or "").lower()
	types = {t.lower() for t in profile.end_user_types}
	if "business" in name or "customer_profile_business_information" in types:
		identity = (profile.business_identity or "").lower()
		if identity == BUSINESS_IDENTITY_DIRECT:
			return PROFILE_BUSINESS_DIRECT
		if "isv" in identity:
			return PROFILE_BUSINESS_ISV
		return PROFILE_UNKNOWN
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
	primaries = [p for p in profiles if is_primary_policy(p.policy_sid, p.policy_name)]
	if not primaries:
		# No profile names itself primary. If any profile has an unresolved
		# policy, it may be the primary under a name relay does not know.
		unresolved = [p for p in profiles if p.policy_sid not in NON_PRIMARY_POLICIES and not p.policy_name]
		primaries = unresolved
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
			and profile_type_of(p) in (PROFILE_BUSINESS_DIRECT, PROFILE_BUSINESS_ISV, PROFILE_UNKNOWN)
			and "business" in (p.policy_name or "").lower()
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
		"business_identity": chosen.business_identity,
		"converting": converting,
		"profiles": [_profile_facts(p) for p in profiles],
	}
	value = f"{status}/{profile_type}"
	if status == PROFILE_APPROVED:
		if converting:
			detail = REASONS["profile.converting"]
			level = WARNING
		elif profile_type == PROFILE_INDIVIDUAL:
			detail, level = REASONS["profile.approved.individual"], WARNING
		else:
			detail, level = f"Twilio identity profile approved ({profile_type})", OK
		return Observation(IDENTITY, level, detail, value, profile_type=profile_type, facts=facts)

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


# --- per-profile-type capabilities, as DATA -----------------------------

ALLOWED = "allowed"
LIMITED = "limited"
DENIED = "denied"


@dataclass(frozen=True)
class CapabilityRule:
	level: str  # allowed | limited | denied
	reason: str = ""  # user-facing; empty when allowed
	source: str = ""
	label: str = "CONFIRMED"  # CONFIRMED | UNCONFIRMED | CONFLICTING


_PROFILES = "https://www.twilio.com/docs/trust-hub/profiles"
_SELF_SIGN_UP = "https://www.twilio.com/docs/whatsapp/self-sign-up"
_ISV = "https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/onboarding-isv-api"
_SOLE_PROP = (
	"https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/direct-sole-proprietor-registration-overview"
)
_TFV = "https://www.twilio.com/docs/messaging/compliance/toll-free/api-onboarding"
_DM_SMS = "https://www.twilio.com/en-us/guidelines/dm/sms"

WHATSAPP_SEND = "whatsapp_send"
ISV_ONBOARDING = "isv_onboarding"
SMS_ALPHANUMERIC = "sms_alphanumeric"
US_10DLC = "us_10dlc"
US_TOLL_FREE = "us_toll_free"
SHORT_CODE = "short_code"
INTERNATIONAL_SMS = "international_sms"
CAPABILITIES = (
	WHATSAPP_SEND,
	ISV_ONBOARDING,
	SMS_ALPHANUMERIC,
	US_10DLC,
	US_TOLL_FREE,
	SHORT_CODE,
	INTERNATIONAL_SMS,
)

_ISV_DENIED = CapabilityRule(
	DENIED,
	"Onboarding other pharmacies needs a business profile with the 'ISV Reseller or Partner' identity.",
	_ISV,
)
_BUSINESS_ONLY = {
	SMS_ALPHANUMERIC: CapabilityRule(DENIED, REASONS["sms.no_alpha"], _PROFILES),
	SHORT_CODE: CapabilityRule(DENIED, "Short codes require a business profile.", _PROFILES),
}

#: (profile type, capability) -> CapabilityRule. Source: twilio-profile-types.md
#: §(a). A pair that is missing is unknown, never allowed by default.
PROFILE_CAPABILITIES = {
	# WhatsApp: Twilio documents no profile-type restriction (Self Sign-up
	# lists only an upgraded account and Meta portfolio admin access).
	# UNCONFIRMED that the type matters; the live send confirms it.
	**{
		(t, WHATSAPP_SEND): CapabilityRule(ALLOWED, "", _SELF_SIGN_UP, "UNCONFIRMED")
		for t in (PROFILE_INDIVIDUAL, PROFILE_BUSINESS_DIRECT, PROFILE_BUSINESS_ISV)
	},
	(PROFILE_INDIVIDUAL, ISV_ONBOARDING): _ISV_DENIED,
	(PROFILE_BUSINESS_DIRECT, ISV_ONBOARDING): _ISV_DENIED,
	(PROFILE_BUSINESS_ISV, ISV_ONBOARDING): CapabilityRule(ALLOWED, "", _ISV),
	(PROFILE_INDIVIDUAL, SMS_ALPHANUMERIC): _BUSINESS_ONLY[SMS_ALPHANUMERIC],
	(PROFILE_BUSINESS_DIRECT, SMS_ALPHANUMERIC): CapabilityRule(ALLOWED, "", _PROFILES),
	(PROFILE_BUSINESS_ISV, SMS_ALPHANUMERIC): CapabilityRule(ALLOWED, "", _PROFILES),
	# Sole Proprietor needs a US/CA address and a US/CA mobile for the OTP:
	# effectively unavailable to a Dominica account.
	(PROFILE_INDIVIDUAL, US_10DLC): CapabilityRule(
		LIMITED,
		REASONS["sms.unavailable.us"]
		+ " (Sole Proprietor registration needs a US or Canadian address and mobile.)",
		_SOLE_PROP,
	),
	(PROFILE_BUSINESS_DIRECT, US_10DLC): CapabilityRule(ALLOWED, "", _PROFILES),
	(PROFILE_BUSINESS_ISV, US_10DLC): CapabilityRule(ALLOWED, "", _PROFILES),
	# CONFLICTING: the profiles page says business only, the TFV API accepts
	# SOLE_PROPRIETOR. Denied for individual (conservative).
	(PROFILE_INDIVIDUAL, US_TOLL_FREE): CapabilityRule(
		DENIED, "US toll-free messaging requires a business profile.", f"{_PROFILES} ; {_TFV}", "CONFLICTING"
	),
	(PROFILE_BUSINESS_DIRECT, US_TOLL_FREE): CapabilityRule(ALLOWED, "", _PROFILES),
	(PROFILE_BUSINESS_ISV, US_TOLL_FREE): CapabilityRule(ALLOWED, "", _PROFILES),
	(PROFILE_INDIVIDUAL, SHORT_CODE): _BUSINESS_ONLY[SHORT_CODE],
	(PROFILE_BUSINESS_DIRECT, SHORT_CODE): CapabilityRule(ALLOWED, "", _PROFILES),
	(PROFILE_BUSINESS_ISV, SHORT_CODE): CapabilityRule(ALLOWED, "", _PROFILES),
	**{
		(t, INTERNATIONAL_SMS): CapabilityRule(ALLOWED, "", _PROFILES)
		for t in (PROFILE_INDIVIDUAL, PROFILE_BUSINESS_DIRECT, PROFILE_BUSINESS_ISV)
	},
}


def capability_for(profile_type: str, capability: str) -> CapabilityRule:
	"""The rule for one (type, capability); unknown type or pair -> an 'unknown' rule."""
	rule = PROFILE_CAPABILITIES.get((profile_type, capability))
	if rule is None:
		return CapabilityRule("unknown", "The identity profile's type is not known yet.", "", "UNCONFIRMED")
	return rule


def capability_table(profile_type: str) -> list:
	"""Every capability for this profile type, for a UI to explain what is and isn't available."""
	return [
		{
			"capability": capability,
			"level": capability_for(profile_type, capability).level,
			"reason": capability_for(profile_type, capability).reason,
			"source": capability_for(profile_type, capability).source,
			"label": capability_for(profile_type, capability).label,
		}
		for capability in CAPABILITIES
	]


#: Destination facts, as data. Dominica (DM, +1-767): Twilio's guideline page
#: https://www.twilio.com/en-us/guidelines/dm/sms -- "Two-way SMS supported:
#: No"; long code domestic not supported, international supported; short code
#: not supported; "Twilio concatenated message support: No"; "MMS support:
#: Converted to SMS with embedded URL"; dynamic alphanumeric supported. 21614:
#: a landline. A2P 10DLC does not apply outside the US. CONFIRMED.
DESTINATIONS = {
	"DM": {
		"country": "Dominica",
		"dialing_prefix": "1767",
		"sms_two_way": False,
		"sms_long_code_domestic": False,
		"sms_long_code_international": True,
		"sms_short_code": False,
		"sms_alphanumeric_dynamic": True,
		"sms_concatenation": False,
		"mms": "converted to SMS with an embedded URL",
		"us_10dlc_applies": False,
		"landline_error": 21614,
		"reason_one_way": REASONS["sms.dm.oneway"],
		"source": _DM_SMS,
	},
}


def destination_for(phone: str) -> dict | None:
	"""Destination facts for an E.164 number (digits, with or without +)."""
	digits = (phone or "").strip().lstrip("+")
	for facts in DESTINATIONS.values():
		if digits.startswith(facts["dialing_prefix"]):
			return facts
	return None
