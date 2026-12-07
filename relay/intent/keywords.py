# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Intent keywords and detection -- pure, no framework imports (#50, #54, #52).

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

Which other intents exist, and their keywords, is NOT this module's to know
(#52): they are Relay Intent rows -- relay's generic ones and whatever a
consuming app ships as fixtures -- loaded by relay.intent.registry and passed
in. Stop and Start are the exception, deliberately: consent is compliance,
decided here in code, never data.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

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

#: The intent each consent event classifies as.
INTENT_FOR_CONSENT_EVENT = {OPT_OUT: "Stop", OPT_IN: "Start"}
#: Intents decided only by `consent_event_for`; injected keywords never reach them.
CONSENT_INTENTS = frozenset(INTENT_FOR_CONSENT_EVENT.values())
#: What a message with no keyword match classifies as.
QUESTION = "Question"
OTHER = "Other"

_SURROUNDING_NOISE = re.compile(r"^[\W_]+|[\W_]+$")
_INNER_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class IntentSpec:
	"""One substring-scored intent: its name, lowercased keywords and tie-break priority."""

	name: str
	keywords: tuple[str, ...] = ()
	priority: int = 0


def parse_keywords(text: str | None) -> tuple[str, ...]:
	"""Keywords stored one per line -> trimmed, lowercased, blank-free, unique, in order."""
	seen = []
	for line in (text or "").splitlines():
		keyword = _INNER_WHITESPACE.sub(" ", line.strip().lower())
		if keyword and keyword not in seen:
			seen.append(keyword)
	return tuple(seen)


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


def detect_intent(text: str, intents: Iterable[IntentSpec]) -> str:
	"""Best-effort intent detection from message text.

	Stop and Start are exactly `consent_event_for` (whole message). Every other
	intent in `intents` scores one per keyword found as a SUBSTRING of the
	lowered text; the highest score wins and a tie goes to the LOWEST
	priority number, then the name. An intent named Stop or Start in
	`intents` is ignored. No keyword: "Question" if the text has a "?", else
	"Other".
	"""
	event = consent_event_for(text)
	if event:
		return INTENT_FOR_CONSENT_EVENT[event]

	text = text or ""
	lower = text.lower()
	best = None
	for spec in intents:
		if spec.name in CONSENT_INTENTS:
			continue
		score = sum(1 for kw in spec.keywords if kw in lower)
		if score and (best is None or (-score, spec.priority, spec.name) < best[0]):
			best = ((-score, spec.priority, spec.name), spec.name)
	if best is None:
		return QUESTION if "?" in text else OTHER
	return best[1]
