# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The shape of a Twilio Account SID and Auth Token (#49). Pure: no database."""

import unittest

from relay.compliance.capability import credentials as creds

SID = "AC" + "0123456789abcdef" * 2
TOKEN = "0123456789abcdef" * 2


class TestTwilioCredentialShape(unittest.TestCase):
	def test_a_well_formed_sid_and_token_have_no_problems(self):
		self.assertEqual(creds.twilio_credential_problems(SID, TOKEN), [])
		self.assertEqual(creds.twilio_credential_problems("AC" + SID[2:].upper(), TOKEN.upper()), [])

	def test_the_placeholder_from_the_setup_instructions_is_refused(self):
		"""The live #49 case: `AC…` (an ellipsis, U+2026) crashed the refresh
		with UnicodeEncodeError inside the Basic auth header."""
		problems = creds.twilio_credential_problems("AC\u2026", None)
		self.assertEqual(len(problems), 1)
		self.assertIn("Account SID", problems[0])
		self.assertIn("AC followed by 32 hexadecimal", problems[0])

	def test_malformed_sids_are_refused(self):
		for bad in (
			"",
			"AC123",
			"SM" + "0" * 32,
			"AC" + "g" * 32,
			"AC" + "0" * 33,
			" AC" + "0" * 32,
			"AC" + "0" * 32 + "\n",
		):
			self.assertEqual(len(creds.twilio_credential_problems(bad, None)), 1, repr(bad))

	def test_malformed_tokens_are_refused(self):
		for bad in ("", "test-auth-token", "0" * 31, "0" * 33, "z" * 32, "0" * 31 + "\u2026"):
			problems = creds.twilio_credential_problems(None, bad)
			self.assertEqual(len(problems), 1, repr(bad))
			self.assertIn("Auth Token", problems[0])
			self.assertIn("32 hexadecimal", problems[0])

	def test_none_means_not_checked(self):
		"""The token is only checked when it is set or changed on save."""
		self.assertEqual(creds.twilio_credential_problems(None, None), [])

	def test_a_problem_never_echoes_the_value(self):
		secret = "deadbeef" * 3 + "not-hex!"
		for problem in creds.twilio_credential_problems("AC" + secret, secret):
			self.assertNotIn(secret, problem)
