# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""What a WhatsApp template must look like before relay asks Twilio to create it (#47).

Pure rules: no database, no network. Each refusal names what is wrong in
words a pharmacy manager can act on.
"""

import unittest

from relay.compliance import whatsapp_template as wt


def _spec(body="Hi {{1}}, prescription {{2}} is ready. Thank you.", samples=None, **kwargs):
	values = {
		"name": "prescription_ready",
		"language": "en",
		"category": "UTILITY",
		"body": body,
		"samples": {1: "Ann", 2: "RX-2026-00012"} if samples is None else samples,
	}
	values.update(kwargs)
	return wt.TemplateSpec(**values)


def _url_button(url="https://store.example.com/pay/{{3}}", label="Pay now"):
	return wt.ButtonSpec(label=label, kind=wt.BUTTON_URL, url=url)


class TestATemplateThatFollowsTheRulesPasses(unittest.TestCase):
	def test_a_plain_template_has_no_problems(self):
		self.assertEqual(wt.problems(_spec()), [])

	def test_a_url_button_variable_continues_the_body_numbering(self):
		spec = _spec(samples={1: "Ann", 2: "RX-2026-00012", 3: "order-pay/12"}, buttons=(_url_button(),))
		self.assertEqual(wt.problems(spec), [])


class TestVariables(unittest.TestCase):
	def test_variables_that_skip_a_number_are_refused(self):
		found = wt.problems(_spec("Hi {{1}}, prescription {{3}} is ready. Thank you.", {1: "a", 3: "b"}))
		self.assertTrue(any("{{2}}" in p and "sequential" in p for p in found), found)

	def test_variables_that_do_not_start_at_one_are_refused(self):
		found = wt.problems(_spec("Hi {{2}}, prescription {{3}} is ready. Thank you.", {2: "a", 3: "b"}))
		self.assertTrue(any("sequential" in p for p in found), found)

	def test_a_named_variable_is_refused(self):
		found = wt.problems(_spec("Hi {{name}}, your prescription is ready. Thank you.", {}))
		self.assertTrue(any("{{name}}" in p for p in found), found)

	def test_a_body_that_starts_with_a_variable_is_refused(self):
		found = wt.problems(_spec("{{1}}, prescription {{2}} is ready. Thank you."))
		self.assertTrue(any("starts with a variable" in p for p in found), found)

	def test_a_body_that_ends_with_a_variable_is_refused(self):
		found = wt.problems(_spec("Hi {{1}}, thank you for choosing us for prescription {{2}}"))
		self.assertTrue(any("ends with a variable" in p for p in found), found)

	def test_a_variable_followed_only_by_punctuation_still_ends_the_body(self):
		# Twilio, using-variables-with-content-api: "Meta considers variables
		# strings ending in a variable followed by punctuation as a variable at
		# the end of a string."
		found = wt.problems(_spec("Hi {{1}}, thank you for choosing us for prescription {{2}}."))
		self.assertTrue(any("ends with a variable" in p for p in found), found)

	def test_adjacent_variables_are_refused(self):
		found = wt.problems(
			_spec("Hi {{1}} {{2}}, your prescription is ready for you to collect. Thank you.")
		)
		self.assertTrue(any("next to each other" in p for p in found), found)

	def test_variables_separated_only_by_a_line_break_are_adjacent(self):
		found = wt.problems(
			_spec("Hi {{1}}\n{{2}} is the prescription that is ready for you to collect. Thank you.")
		)
		self.assertTrue(any("next to each other" in p for p in found), found)

	def test_variables_with_punctuation_between_them_are_not_called_adjacent(self):
		# The approved delivery_update reads "prescription {{2}}: {{3}}."; neither
		# Twilio nor Meta documents punctuation alone as adjacency.
		found = wt.problems(
			_spec(
				"Hi {{1}}, an update on prescription {{2}}: {{3}}. Reply if you have any questions.",
				{1: "a", 2: "b", 3: "c"},
			)
		)
		self.assertFalse(any("next to each other" in p for p in found), found)

	def test_a_variable_without_a_sample_is_refused_naming_it(self):
		found = wt.problems(_spec(samples={1: "Ann"}))
		self.assertTrue(any("{{2}}" in p and "sample" in p for p in found), found)

	def test_a_blank_sample_counts_as_missing(self):
		found = wt.problems(_spec(samples={1: "Ann", 2: "  "}))
		self.assertTrue(any("{{2}}" in p and "sample" in p for p in found), found)

	def test_a_sample_with_a_newline_is_refused(self):
		found = wt.problems(_spec(samples={1: "Ann", 2: "RX\n1"}))
		self.assertTrue(any("{{2}}" in p and "newline" in p for p in found), found)

	def test_a_sample_for_a_variable_that_does_not_exist_is_refused(self):
		found = wt.problems(_spec(samples={1: "Ann", 2: "RX", 4: "extra"}))
		self.assertTrue(any("{{4}}" in p for p in found), found)

	def test_too_many_variables_for_the_words_around_them_is_refused(self):
		# 2 variables need 5 other words; "Hi gate. Thanks." has 3.
		found = wt.problems(_spec("Hi {{1}}, gate {{2}}. Thanks."))
		self.assertTrue(any("too many variables" in p for p in found), found)


class TestNameCategoryAndLength(unittest.TestCase):
	def test_a_name_with_capitals_is_refused(self):
		found = wt.problems(_spec(name="Prescription_Ready"))
		self.assertTrue(any("lowercase" in p for p in found), found)

	def test_a_name_with_spaces_or_hyphens_is_refused(self):
		for name in ("prescription ready", "prescription-ready"):
			found = wt.problems(_spec(name=name))
			self.assertTrue(any("lowercase" in p for p in found), (name, found))

	def test_a_name_over_512_characters_is_refused(self):
		found = wt.problems(_spec(name="a" * 513))
		self.assertTrue(any("512" in p for p in found), found)

	def test_an_unknown_category_is_refused(self):
		found = wt.problems(_spec(category="SERVICE"))
		self.assertTrue(any("category" in p.lower() for p in found), found)

	def test_a_missing_language_is_refused(self):
		found = wt.problems(_spec(language=""))
		self.assertTrue(any("language" in p.lower() for p in found), found)

	def test_a_body_over_meta_1024_characters_is_refused(self):
		body = "Hi {{1}}, prescription {{2}} is ready. " + "x" * 1000
		found = wt.problems(_spec(body))
		self.assertTrue(any("1024" in p for p in found), found)

	def test_a_call_to_action_body_over_640_characters_is_refused(self):
		body = "Hi {{1}}, prescription {{2}} is ready. " + "x " * 320
		found = wt.problems(_spec(body, samples={1: "a", 2: "b", 3: "c"}, buttons=(_url_button(),)))
		self.assertTrue(any("640" in p for p in found), found)

	def test_an_empty_body_is_refused(self):
		self.assertTrue(wt.problems(_spec("", samples={})))


class TestButtons(unittest.TestCase):
	def test_a_button_label_over_20_characters_is_refused(self):
		spec = _spec(
			samples={1: "a", 2: "b", 3: "c"},
			buttons=(_url_button(label="Pay for your prescription"),),
		)
		self.assertTrue(any("20" in p for p in wt.problems(spec)))

	def test_a_variable_in_the_middle_of_a_url_is_refused(self):
		spec = _spec(
			samples={1: "a", 2: "b", 3: "c"},
			buttons=(_url_button(url="https://store.example.com/{{3}}/pay"),),
		)
		self.assertTrue(any("end of the URL" in p for p in wt.problems(spec)))

	def test_a_url_variable_must_follow_a_slash(self):
		spec = _spec(
			samples={1: "a", 2: "b", 3: "c"},
			buttons=(_url_button(url="https://store.example.com{{3}}"),),
		)
		self.assertTrue(any("slash" in p for p in wt.problems(spec)))

	def test_the_placeholder_store_domain_is_refused(self):
		spec = _spec(
			samples={1: "a", 2: "b", 3: "c"},
			buttons=(_url_button(url=f"{wt.PLACEHOLDER_URL_BASE}/{{{{3}}}}"),),
		)
		found = wt.problems(spec)
		self.assertTrue(any("placeholder" in p and "store domain" in p for p in found), found)

	def test_a_quick_reply_button_is_refused_as_unsupported(self):
		spec = _spec(buttons=(wt.ButtonSpec(label="Yes", kind="QUICK_REPLY"),))
		self.assertTrue(any("not supported" in p for p in wt.problems(spec)))

	def test_a_header_or_footer_is_refused_rather_than_dropped(self):
		self.assertTrue(any("header" in p.lower() for p in wt.problems(_spec(header_type="TEXT"))))
		self.assertTrue(any("footer" in p.lower() for p in wt.problems(_spec(footer_text="Thanks"))))


class TestWhatTwilioIsSent(unittest.TestCase):
	def test_a_template_without_buttons_is_twilio_text(self):
		spec = _spec()
		self.assertEqual(wt.content_type(spec), "twilio/text")
		self.assertEqual(
			wt.content_payload(spec),
			{
				"friendly_name": "prescription_ready",
				"language": "en",
				"variables": {"1": "Ann", "2": "RX-2026-00012"},
				"types": {"twilio/text": {"body": "Hi {{1}}, prescription {{2}} is ready. Thank you."}},
			},
		)

	def test_a_template_with_a_url_button_is_call_to_action(self):
		spec = _spec(samples={1: "Ann", 2: "RX", 3: "order-pay/12"}, buttons=(_url_button(),))
		self.assertEqual(wt.content_type(spec), "twilio/call-to-action")
		self.assertEqual(
			wt.content_payload(spec)["types"],
			{
				"twilio/call-to-action": {
					"body": "Hi {{1}}, prescription {{2}} is ready. Thank you.",
					"actions": [
						{"type": "URL", "title": "Pay now", "url": "https://store.example.com/pay/{{3}}"}
					],
				}
			},
		)
		self.assertEqual(wt.content_payload(spec)["variables"]["3"], "order-pay/12")

	def test_the_approval_request_carries_name_and_category(self):
		self.assertEqual(wt.approval_payload(_spec()), {"name": "prescription_ready", "category": "UTILITY"})
