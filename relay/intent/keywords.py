# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Intent keywords and detection -- pure, no framework imports (#50).

The single source of truth for what an inbound message's text means,
including whether it is an opt-out or an opt-in. The rule engine matches
Intent rules against `detect_intent`; inbound processing records consent from
`consent_event_for`, which is the same detection, so a STOP is an opt-out
exactly when the Stop rule would have matched it.
"""

#: Relay Consent Log event types.
OPT_OUT = "Opt-Out"
OPT_IN = "Opt-In"

STOP_KEYWORDS = {
	"stop",
	"unsubscribe",
	"cancel",
	"opt out",
	"opt-out",
	"dont message",
	"don't message",
	"no more messages",
}

START_KEYWORDS = {
	"start",
	"subscribe",
	"opt in",
	"opt-in",
	"resubscribe",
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

INTENT_KEYWORDS = {
	"Stop": STOP_KEYWORDS,
	"Start": START_KEYWORDS,
	"Help": HELP_KEYWORDS,
	"Refill": REFILL_KEYWORDS,
	"Prescription": PRESCRIPTION_KEYWORDS,
	"Delivery": DELIVERY_KEYWORDS,
	"Greeting": GREETING_KEYWORDS,
	"Complaint": COMPLAINT_KEYWORDS,
}

#: The intents that are consent changes, whatever any rule says.
CONSENT_EVENT_FOR_INTENT = {"Stop": OPT_OUT, "Start": OPT_IN}


def detect_intent(text: str) -> str:
	"""Best-effort intent detection from message text.

	Each intent scores one per keyword found as a SUBSTRING of the lowered
	text; the highest score wins and a tie goes to the intent listed first in
	INTENT_KEYWORDS (Stop, then Start). No keyword: "Question" if the text has
	a "?", else "Other".
	"""
	lower = text.lower()
	scores = {}
	for intent, keywords in INTENT_KEYWORDS.items():
		scores[intent] = sum(1 for kw in keywords if kw in lower)

	if not scores or max(scores.values()) == 0:
		return "Question" if "?" in text else "Other"

	return max(scores, key=scores.get)


def consent_event_for(text: str) -> str:
	"""OPT_OUT, OPT_IN, or "" for an inbound message's text."""
	return CONSENT_EVENT_FOR_INTENT.get(detect_intent(text or ""), "")
