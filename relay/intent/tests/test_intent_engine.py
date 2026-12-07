# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Tests for the intent classification engine."""

import unittest
from types import SimpleNamespace

from relay.intent.engine import _rule_matches
from relay.intent.keywords import detect_intent as _detect_intent_from_text


class TestIntentDetection(unittest.TestCase):
	"""Pure-function tests for keyword / intent detection."""

	def test_detect_stop(self):
		self.assertEqual(_detect_intent_from_text("STOP"), "Stop")

	def test_a_sentence_containing_stop_is_not_the_stop_intent(self):
		"""#54: Stop/Start are whole-message only, for rules as for consent."""
		self.assertEqual(_detect_intent_from_text("please stop messaging me"), "Other")
		self.assertEqual(_detect_intent_from_text("don't stop my refill"), "Refill")
		self.assertEqual(_detect_intent_from_text("cancel my appointment"), "Other")
		self.assertEqual(_detect_intent_from_text("can I restart my order?"), "Question")

	def test_detect_refill(self):
		self.assertEqual(_detect_intent_from_text("I need a refill of my meds"), "Refill")

	def test_detect_delivery(self):
		self.assertEqual(_detect_intent_from_text("where is my delivery?"), "Delivery")

	def test_detect_question(self):
		self.assertEqual(_detect_intent_from_text("what are your opening hours?"), "Question")


class TestRuleMatching(unittest.TestCase):
	"""Pure-function tests for rule matching."""

	def _rule(self, **kwargs):
		defaults = {
			"name": "Test Rule",
			"fallback_when_no_match": 0,
			"business_hours_only": 0,
			"match_type": "Keyword",
			"keywords": "",
			"regex_pattern": "",
			"intent": "",
			"condition": "",
			"set_thread_status": "",
			"assign_to": "",
			"add_tags": "",
		}
		defaults.update(kwargs)
		return SimpleNamespace(**defaults)

	def _message(self, body: str = "", subject: str = ""):
		return SimpleNamespace(message_body=body, subject=subject)

	def test_keyword_match(self):
		rule = self._rule(match_type="Keyword", keywords="refill, repeat")
		message = self._message("I need a refill")
		self.assertTrue(_rule_matches(rule, message, None, None, "Refill"))

	def test_keyword_no_match(self):
		rule = self._rule(match_type="Keyword", keywords="refill")
		message = self._message("hello there")
		self.assertFalse(_rule_matches(rule, message, None, None, "Greeting"))

	def test_intent_match(self):
		rule = self._rule(match_type="Intent", intent="Stop")
		message = self._message("stop")
		self.assertTrue(_rule_matches(rule, message, None, None, "Stop"))

	def test_regex_match(self):
		rule = self._rule(match_type="Regex", regex_pattern=r"\brefill\b")
		message = self._message("Please refill my prescription")
		self.assertTrue(_rule_matches(rule, message, None, None, "Refill"))


class TestConsentEventFor(unittest.TestCase):
	"""The pure opt-out / opt-in predicate (#50, #54): only the WHOLE message,
	trimmed, case-insensitive, surrounding punctuation and whitespace ignored."""

	def test_whole_message_opt_out(self):
		from relay.intent.keywords import OPT_OUT, consent_event_for

		for text in ("STOP", " stop. ", "Stop!", "stop", "\tSTOP\n", "...STOP!!!", "Opt Out", "opt-out"):
			self.assertEqual(consent_event_for(text), OPT_OUT, repr(text))

	def test_every_twilio_opt_out_keyword(self):
		from relay.intent.keywords import OPT_OUT, consent_event_for

		for text in ("STOP", "UNSUBSCRIBE", "STOPALL", "CANCEL", "END", "QUIT", "OPT OUT"):
			self.assertEqual(consent_event_for(text), OPT_OUT, text)

	def test_a_sentence_containing_a_keyword_is_not_consent(self):
		from relay.intent.keywords import consent_event_for

		for text in (
			"don't stop my refill",
			"cancel my appointment",
			"please unsubscribe me",
			"stop it",
			"STOP STOP",
			"when do you end today",
			"can I start a refill",
			"hello",
			"",
		):
			self.assertEqual(consent_event_for(text), "", repr(text))

	def test_whole_message_opt_in(self):
		from relay.intent.keywords import OPT_IN, consent_event_for

		for text in (
			"START",
			" start. ",
			"Unstop!",
			"UNSTOP",
			"subscribe",
			"resubscribe",
			"opt in",
			"opt-in",
		):
			self.assertEqual(consent_event_for(text), OPT_IN, repr(text))

	def test_yes_is_not_an_opt_in(self):
		"""Twilio also honours YES; relay does not without an operator ruling
		(#54): a patient's YES usually answers a refill reminder."""
		from relay.intent.keywords import consent_event_for

		self.assertEqual(consent_event_for("YES"), "")

	def test_rules_and_consent_cannot_disagree(self):
		from relay.intent.keywords import OPT_IN, OPT_OUT, consent_event_for, detect_intent

		for text in ("STOP", " stop. ", "don't stop my refill", "START", "can I start a refill", "QUIT"):
			event = consent_event_for(text)
			intent = detect_intent(text)
			self.assertEqual(event == OPT_OUT, intent == "Stop", text)
			self.assertEqual(event == OPT_IN, intent == "Start", text)

	def test_the_predicate_module_is_pure(self):
		import ast
		import inspect

		from relay.intent import keywords

		tree = ast.parse(inspect.getsource(keywords))
		imported = {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import | ast.ImportFrom)
			for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")])
		}
		self.assertNotIn("frappe", imported)


if __name__ == "__main__":
	unittest.main()
