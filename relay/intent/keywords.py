# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Intent keywords and detection -- pure, no framework imports (#50, #54).

The single source of truth for what an inbound message's text means,
including whether it is an opt-out or an opt-in. The rule engine matches
Intent rules against `detect_intent`; inbound processing records consent from
`consent_event_for`. Stop and Start in `detect_intent` ARE `consent_event_for`,
so a rule and the consent step can never disagree.

Consent is WHOLE-MESSAGE only (operator ruling 2026-12-07, #54): the message,
trimmed, lowercased, with surrounding punctuation and whitespace ignored,
must BE a keyword. "STOP", " stop. " and "Stop!" opt out; "don't stop my
refill" and "cancel my appointment" are ordinary messages for staff. Every
other intent keeps substring keyword scoring.
"""

import re

#: Relay Consent Log event types.
OPT_OUT = "Opt-Out"
OPT_IN = "Opt-In"

#: Whole-message opt-out keywords: Twilio's convention (STOP, STOPALL,
#: UNSUBSCRIBE, CANCEL, END, QUIT) plus OPT OUT, and relay's earlier phrases.
STOP_KEYWORDS = {
	"stop",
	"stopall",
	"unsubscribe",
	"cancel",
	"end",
	"quit",
	"opt out",
	"opt-out",
	"dont message",
	"don't message",
	"no more messages",
}

#: Whole-message opt-in keywords: Twilio's START and UNSTOP, and relay's
#: earlier phrases. Twilio's YES is deliberately absent: a patient's YES
#: usually answers a refill reminder, and adding it needs an operator ruling.
START_KEYWORDS = {
	"start",
	"unstop",
	"subscribe",
	"resubscribe",
	"opt in",
	"opt-in",
}

HELP_KEYWORDS = {
	"help",
	"support",
	"assistance",
	"contact",
}

REFILL_KEYWORDS = {
	"refill",
	"renew",
	"repeat prescription",
	"more medication",
	"need more",
}

PRESCRIPTION_KEYWORDS = {
	"prescription",
	"script",
	"rx",
	"doctor said",
	"my meds",
	"medication",
}

DELIVERY_KEYWORDS = {
	"delivery",
	"where is my order",
	"track",
	"shipping",
	"driver",
	"delivered",
}

GREETING_KEYWORDS = {
	"hi",
	"hello",
	"hey",
	"good morning",
	"good afternoon",
	"good evening",
}

COMPLAINT_KEYWORDS = {
	"complaint",
	"bad",
	"terrible",
	"wrong",
	"missing",
	"not working",
	"unhappy",
	"frustrated",
}

#: Substring-scored intents. Stop and Start are not here: they are
#: whole-message only, decided by `consent_event_for`.
INTENT_KEYWORDS = {
	"Help": HELP_KEYWORDS,
	"Refill": REFILL_KEYWORDS,
	"Prescription": PRESCRIPTION_KEYWORDS,
	"Delivery": DELIVERY_KEYWORDS,
	"Greeting": GREETING_KEYWORDS,
	"Complaint": COMPLAINT_KEYWORDS,
}

#: The intent each consent event classifies as.
INTENT_FOR_CONSENT_EVENT = {OPT_OUT: "Stop", OPT_IN: "Start"}

_SURROUNDING_NOISE = re.compile(r"^[\W_]+|[\W_]+$")
_INNER_WHITESPACE = re.compile(r"\s+")


def whole_message(text: str) -> str:
	"""The text as a keyword candidate: lowercased, inner whitespace collapsed,
	and surrounding punctuation and whitespace removed ("  Stop!! " -> "stop")."""
	return _SURROUNDING_NOISE.sub("", _INNER_WHITESPACE.sub(" ", (text or "").lower()))


def consent_event_for(text: str) -> str:
	"""OPT_OUT or OPT_IN when the WHOLE message is a consent keyword, else ""."""
	candidate = whole_message(text)
	if candidate in STOP_KEYWORDS:
		return OPT_OUT
	if candidate in START_KEYWORDS:
		return OPT_IN
	return ""


def detect_intent(text: str) -> str:
	"""Best-effort intent detection from message text.

	Stop and Start are exactly `consent_event_for` (whole message). Every other
	intent scores one per keyword found as a SUBSTRING of the lowered text; the
	highest score wins and a tie goes to the intent listed first in
	INTENT_KEYWORDS. No keyword: "Question" if the text has a "?", else "Other".
	"""
	event = consent_event_for(text)
	if event:
		return INTENT_FOR_CONSENT_EVENT[event]

	text = text or ""
	lower = text.lower()
	scores = {
		intent: sum(1 for kw in keywords if kw in lower) for intent, keywords in INTENT_KEYWORDS.items()
	}
	if not scores or max(scores.values()) == 0:
		return "Question" if "?" in text else "Other"
	return max(scores, key=scores.get)
