# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""What a WhatsApp account can send, as rules over plain values (Seityl/relay#46).

Relay used to model reachability ("the provider answered HTTP 200"), not
capability. A Twilio account can be reachable and still refuse every send
(20003: the Trust Hub primary compliance profile is not approved), and a
sender can be ONLINE at Meta while its business portfolio has spent its
messaging limit. This module holds the rules that decide, from a snapshot of
what is known about the account and the contact, whether a send can go.

Layer contract (ARCHITECTURE_RULES §3.1): no framework imports. Everything
here takes primitives and dataclasses and returns values; the service
(relay.compliance.send_policy, relay.integrations.capability) loads the
state and applies the result.

Every rule below cites the official page it comes from. The research behind
them (fetched 2026-12-07) marks each claim CONFIRMED, UNCONFIRMED or
CONFLICTING; the UNCONFIRMED and CONFLICTING ones are modelled conservatively
and say so where they are used.
"""

# The public surface, re-exported so callers write `capability.decide`,
# `capability.IDENTITY`, ... whichever submodule holds the name.
from relay.compliance.capability.decision import (
	decide,
	effective,
	summarize,
)
from relay.compliance.capability.errors import (
	CONTACT_STOP_CODES,
	ERROR_MEANINGS,
	MARKETING_HOLD_CODES,
	MARKETING_STOP_CODES,
	PREEMPTED,
	TEMPLATE_STATUS_FOR_CODE,
	ErrorMeaning,
	identity_is_approved,
	meaning_of,
	normalize_code,
	observation_for_error,
	reason_text,
)
from relay.compliance.capability.media import (
	MEDIA_RULES,
	META_MEDIA,
	TWILIO_MEDIA,
	check_media,
)
from relay.compliance.capability.profiles import (
	BUSINESS_END_USER,
	PROFILE_APPROVED,
	PROFILE_BUSINESS,
	PROFILE_INDIVIDUAL,
	PROFILE_REVIEWING,
	PROFILE_STATUSES,
	PROFILE_TYPES,
	PROFILE_UNKNOWN,
	TrustHubProfile,
	identity_observation,
	is_primary_policy,
	profile_type_of,
)
from relay.compliance.capability.provider_state import (
	SENDER_ONLINE,
	SENDER_STATUSES,
	combine_template_observations,
	documented_media,
	documented_throughput,
	meta_phone_observations,
	parse_messaging_limit,
	relay_template_observation,
	twilio_sender_observations,
	twilio_template_observation,
)
from relay.compliance.capability.reasons import (
	REASONS,
)
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	CHANNEL,
	CONSENT,
	CREDENTIALS,
	DIMENSIONS,
	IDENTITY,
	KIND_MEDIA,
	KIND_REPLY,
	KIND_TEMPLATE,
	MB,
	MEDIA,
	MESSAGING_LIMIT,
	META,
	OK,
	QUALITY,
	SENDER,
	SERVICE_FREE_TIER,
	SERVICE_TIER,
	SESSION_WINDOW,
	SOURCE_CALLBACK,
	SOURCE_DOCUMENTED,
	SOURCE_LOCAL,
	SOURCE_POLL,
	SOURCE_REFUSAL,
	SOURCES,
	STARTING_LIMIT,
	STATUSES,
	TEMPLATE,
	TEMPLATE_CATEGORIES,
	THROUGHPUT,
	TWILIO,
	UNKNOWN,
	WARNING,
	WHATSAPP_PROVIDERS,
	ContactState,
	Decision,
	MediaSpec,
	Observation,
	Snapshot,
	TemplateState,
	parse_kind,
)

__all__ = [
	"BLOCKED",
	"BUSINESS_END_USER",
	"CHANNEL",
	"CONSENT",
	"CONTACT_STOP_CODES",
	"CREDENTIALS",
	"DIMENSIONS",
	"ERROR_MEANINGS",
	"IDENTITY",
	"KIND_MEDIA",
	"KIND_REPLY",
	"KIND_TEMPLATE",
	"MARKETING_HOLD_CODES",
	"MARKETING_STOP_CODES",
	"MB",
	"MEDIA",
	"MEDIA_RULES",
	"MESSAGING_LIMIT",
	"META",
	"META_MEDIA",
	"OK",
	"PREEMPTED",
	"PROFILE_APPROVED",
	"PROFILE_BUSINESS",
	"PROFILE_INDIVIDUAL",
	"PROFILE_REVIEWING",
	"PROFILE_STATUSES",
	"PROFILE_TYPES",
	"PROFILE_UNKNOWN",
	"QUALITY",
	"REASONS",
	"SENDER",
	"SENDER_ONLINE",
	"SENDER_STATUSES",
	"SERVICE_FREE_TIER",
	"SERVICE_TIER",
	"SESSION_WINDOW",
	"SOURCES",
	"SOURCE_CALLBACK",
	"SOURCE_DOCUMENTED",
	"SOURCE_LOCAL",
	"SOURCE_POLL",
	"SOURCE_REFUSAL",
	"STARTING_LIMIT",
	"STATUSES",
	"TEMPLATE",
	"TEMPLATE_CATEGORIES",
	"TEMPLATE_STATUS_FOR_CODE",
	"THROUGHPUT",
	"TWILIO",
	"TWILIO_MEDIA",
	"UNKNOWN",
	"WARNING",
	"WHATSAPP_PROVIDERS",
	"ContactState",
	"Decision",
	"ErrorMeaning",
	"MediaSpec",
	"Observation",
	"Snapshot",
	"TemplateState",
	"TrustHubProfile",
	"check_media",
	"combine_template_observations",
	"decide",
	"documented_media",
	"documented_throughput",
	"effective",
	"identity_is_approved",
	"identity_observation",
	"is_primary_policy",
	"meaning_of",
	"meta_phone_observations",
	"normalize_code",
	"observation_for_error",
	"parse_kind",
	"parse_messaging_limit",
	"profile_type_of",
	"reason_text",
	"relay_template_observation",
	"summarize",
	"twilio_sender_observations",
	"twilio_template_observation",
]
