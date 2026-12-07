# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Provider error code -> the capability dimension it reveals (#46)."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from relay.compliance.capability.profiles import PROFILE_APPROVED
from relay.compliance.capability.reasons import REASONS
from relay.compliance.capability.vocabulary import (
	BLOCKED,
	CONSENT,
	CONTENT_POLICY,
	CREDENTIALS,
	DESTINATION,
	IDENTITY,
	MESSAGING_LIMIT,
	META,
	QUALITY,
	SENDER,
	SESSION_WINDOW,
	SMS_REGISTRATION,
	SOURCE_REFUSAL,
	TEMPLATE,
	TWILIO,
	WARNING,
	Observation,
)

# --- provider error code -> dimension -----------------------------------


@dataclass(frozen=True)
class ErrorMeaning:
	dimension: str
	status: str
	detail: str
	#: How long the account-level fact is trusted. None: until a poll replaces it.
	ttl: timedelta | None = None
	#: "account": the fact is about the account; "contact": about the recipient;
	#: "template": about the template that was sent.
	scope: str = "account"


#: Each provider refusal reveals the state of one dimension. Every entry cites
#: its page; codes are Twilio's (2xxxx/6xxxx) or Meta's (13xxxx).
ERROR_MEANINGS = {
	# https://www.twilio.com/docs/api/errors/20003 -- "A Primary Compliance
	# Profile hasn't been submitted and approved for the account." (also:
	# wrong credentials). CONFIRMED.
	20003: ErrorMeaning(
		IDENTITY,
		BLOCKED,
		"Twilio refused with 20003 (Permission Denied): the Trust Hub primary compliance "
		"profile is not approved, or the credentials are wrong",
	),
	# https://www.twilio.com/docs/api/errors/63018 -- the business portfolio
	# reached its messaging limit for business-initiated sends. CONFIRMED.
	# How long to hold is not documented (the limit is a moving 24h window);
	# ASSUMPTION: 1h, after which one send may probe again.
	63018: ErrorMeaning(
		MESSAGING_LIMIT,
		BLOCKED,
		"Twilio refused with 63018: the business portfolio reached its messaging limit "
		"for business-initiated sends",
		ttl=timedelta(hours=1),
	),
	# https://www.twilio.com/docs/api/errors/63016 and Meta 131047: outside the
	# 24h window. The window belongs to the contact; the local window check is
	# the authority, so this is recorded, not blocking.
	63016: ErrorMeaning(
		SESSION_WINDOW,
		WARNING,
		"Twilio refused with 63016: outside the 24-hour customer service window",
		scope="contact",
	),
	131047: ErrorMeaning(
		SESSION_WINDOW,
		WARNING,
		"Meta refused with 131047: more than 24 hours since the recipient last replied",
		scope="contact",
	),
	# https://www.twilio.com/docs/api/errors/63051 -- sender or WABA locked
	# (no traffic for 30 days). https://www.twilio.com/docs/api/errors/63112 --
	# Meta disabled the WABA, or business verification is pending. CONFIRMED.
	63051: ErrorMeaning(
		SENDER, BLOCKED, "Twilio refused with 63051: Meta locked the sender or its WhatsApp Business Account"
	),
	63112: ErrorMeaning(
		SENDER,
		BLOCKED,
		"Twilio refused with 63112: Meta disabled the WhatsApp Business Account, or its "
		"business verification is pending",
	),
	# Meta template pausing: 132015 paused (low quality), 132016 disabled.
	# https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-pausing
	132015: ErrorMeaning(
		TEMPLATE,
		WARNING,
		"Meta refused with 132015: the template is paused for low quality",
		scope="template",
	),
	132016: ErrorMeaning(
		TEMPLATE, WARNING, "Meta refused with 132016: the template is permanently disabled", scope="template"
	),
	# Consent. 21610: the recipient unsubscribed (STOP). Whether Twilio's STOP
	# handling applies to WhatsApp is UNCONFIRMED (no official page); the
	# refusal itself is a fact, so the contact is treated as opted out.
	21610: ErrorMeaning(
		CONSENT, WARNING, "Twilio refused with 21610: the recipient has unsubscribed", scope="contact"
	),
	# 131050: "This recipient has chosen to stop receiving marketing messages".
	131050: ErrorMeaning(
		CONSENT,
		WARNING,
		"Meta refused with 131050: the recipient stopped marketing messages",
		scope="contact",
	),
	# 131049: per-user marketing cap, "wait at least 24 hours before resending".
	# https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/marketing-templates/per-user-limits
	131049: ErrorMeaning(
		CONSENT,
		WARNING,
		"Meta refused with 131049: per-user marketing limit; wait 24 hours",
		ttl=timedelta(hours=24),
		scope="contact",
	),
	# https://www.twilio.com/docs/api/errors/63049 -- Twilio's twin of Meta's
	# per-user marketing block. Which of 131049/131050 it mirrors is not
	# stated; the research reads it as the per-user block, so it holds
	# marketing for 24h like 131049.
	63049: ErrorMeaning(
		CONSENT,
		WARNING,
		"Twilio refused with 63049: Meta's per-user marketing limit; wait 24 hours",
		ttl=timedelta(hours=24),
		scope="contact",
	),
	# 131048: "restrictions on how many messages can be sent from this phone
	# number… blocked or flagged as spam". How long it lasts is not documented;
	# ASSUMPTION: hold every send for 1h, after which one send may probe again.
	131048: ErrorMeaning(
		QUALITY,
		BLOCKED,
		"Meta refused with 131048: the number is rate-limited for spam or low quality",
		ttl=timedelta(hours=1),
	),
}

_ERRORS_DOC = "https://www.twilio.com/docs/api/errors/"
#: SMS and content codes (twilio-profile-types.md §(a)). Relay sends no SMS
#: yet; each still records its dimension so a future SMS adapter and the UI
#: see it. Reasons are user-facing copy.
ERROR_MEANINGS.update(
	{
		# 30034: message from an unregistered US A2P 10DLC number. CONFIRMED.
		30034: ErrorMeaning(
			SMS_REGISTRATION,
			BLOCKED,
			"SMS to US numbers is not available on this account (30034: unregistered 10DLC number).",
		),
		# 30023: US A2P 10DLC daily cap reached (T-Mobile). CONFIRMED.
		30023: ErrorMeaning(
			SMS_REGISTRATION,
			WARNING,
			"The daily US SMS limit for this number is reached (30023); try again tomorrow.",
			ttl=timedelta(hours=24),
		),
		# 30032: toll-free number not verified. CONFIRMED.
		30032: ErrorMeaning(
			SMS_REGISTRATION, BLOCKED, "SMS from an unverified toll-free number is blocked (30032)."
		),
		# 30941 / 30565: Rx-drug promotional content. CONFIRMED.
		30941: ErrorMeaning(CONTENT_POLICY, WARNING, "REASON:content.rejected.rx_promo", scope="template"),
		30565: ErrorMeaning(CONTENT_POLICY, WARNING, "REASON:content.rejected.rx_promo", scope="template"),
		# 21614: 'To' is not a mobile number (a landline). CONFIRMED (DM guideline page).
		21614: ErrorMeaning(DESTINATION, WARNING, "REASON:sms.dest.landline", scope="contact"),
		# 21408: geo permission for the destination is not enabled. CONFIRMED.
		21408: ErrorMeaning(
			DESTINATION,
			BLOCKED,
			"Sending to this country is not enabled on the Twilio account (21408: geo permissions).",
		),
	}
)

#: Codes that hold marketing for one contact, and those that stop it for good.
MARKETING_HOLD_CODES = frozenset({131049, 63049})
MARKETING_STOP_CODES = frozenset({131050})
CONTACT_STOP_CODES = frozenset({21610})
TEMPLATE_STATUS_FOR_CODE = {132015: "Paused", 132016: "Disabled"}


def normalize_code(code) -> int | None:
	"""Provider codes arrive as int or str ('63018'); anything else is None."""
	try:
		return int(str(code).strip())
	except (TypeError, ValueError):
		return None


def meaning_of(code) -> ErrorMeaning | None:
	number = normalize_code(code)
	return ERROR_MEANINGS.get(number) if number is not None else None


def observation_for_error(
	code, now: datetime, message: str = "", identity: Observation | None = None
) -> Observation | None:
	"""The account-level Observation a refusal reveals, or None if it reveals none.

	20003 is disambiguated by the identity dimension: when the last poll saw
	an APPROVED primary profile, KYC is not the cause, so it lands on
	`credentials` (wrong token, region or subaccount -- the other 20003
	causes, https://www.twilio.com/docs/api/errors/20003).
	"""
	meaning = meaning_of(code)
	if meaning is None:
		return None
	if normalize_code(code) == 20003 and identity_is_approved(identity):
		return Observation(
			dimension=CREDENTIALS,
			status=BLOCKED,
			detail=reason_text("REASON:credentials") + (f" -- {message}" if message else ""),
			source=SOURCE_REFUSAL,
			code="20003",
		)
	detail = reason_text(meaning.detail) + (f" -- {message}" if message else "")
	return Observation(
		dimension=meaning.dimension,
		status=meaning.status,
		detail=detail,
		source=SOURCE_REFUSAL,
		code=str(normalize_code(code)),
		expires_at=(now + meaning.ttl) if meaning.ttl else None,
	)


def identity_is_approved(identity: Observation | None) -> bool:
	"""The identity row says the primary profile is twilio-approved (from a poll)."""
	if identity is None:
		return False
	status = (identity.facts or {}).get("profile_status") or identity.provider_value.split("/")[0]
	return status == PROFILE_APPROVED and identity.source != SOURCE_REFUSAL


def reason_text(key_or_text: str, **values) -> str:
	"""`REASON:<key>` -> the user-facing copy; anything else is already text."""
	if key_or_text.startswith("REASON:"):
		key_or_text = REASONS[key_or_text[len("REASON:") :]]
	return key_or_text.format(**values) if values else key_or_text


#: The provider error each refused dimension pre-empts, so a caller sees the
#: same code it would have got from the provider.
PREEMPTED = {
	(TWILIO, IDENTITY): "20003",
	(TWILIO, CREDENTIALS): "20003",
	(TWILIO, SESSION_WINDOW): "63016",
	(META, SESSION_WINDOW): "131047",
	(TWILIO, MESSAGING_LIMIT): "63018",
	(TWILIO, SENDER): "63051",
	(META, QUALITY): "131048",
	(TWILIO, CONSENT): "21610",
	(META, CONSENT): "131050",
}
