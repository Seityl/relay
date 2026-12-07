# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The shape of a Twilio Account SID and Auth Token (#49). No framework imports.

A placeholder SID copied from setup instructions (`AC…`, with a real ellipsis)
reached `requests`, which raised UnicodeEncodeError building the Basic auth
header and crashed the capability refresh. The shapes are checked before any
call, on save (the Relay Account controller) and on refresh (the Twilio
capability reader), and a problem names the field and the expected shape --
never the value, which for the token is a secret.

Sources:
- Account SID: "Twilio identifies every resource with a 34-character String
  Identifier (SID). This SID consists of a two-letter prefix followed by 32
  hexadecimal digits" -- prefix `AC` for an Account.
  https://www.twilio.com/docs/glossary/what-is-a-sid -- CONFIRMED.
- Auth Token: 32 hexadecimal characters, as the Twilio Console issues it and
  as every token observed on this deployment reads. Twilio's docs do not
  state the format in so many words -- UNCONFIRMED; hex case is accepted
  either way.
"""

import re

#: Matched with fullmatch: `$` would also accept a trailing newline.
ACCOUNT_SID = re.compile(r"AC[0-9a-fA-F]{32}")
AUTH_TOKEN = re.compile(r"[0-9a-fA-F]{32}")

SID_PROBLEM = (
	"The Account SID in Credentials (account_sid) is not a valid Twilio Account SID: "
	"it must be AC followed by 32 hexadecimal characters (34 in all), as shown in the Twilio Console."
)
TOKEN_PROBLEM = (
	"The Access Token is not a valid Twilio Auth Token: it must be 32 hexadecimal characters, "
	"as shown in the Twilio Console."
)

#: The credentials row a poll records when Twilio answered its authenticated reads.
ACCEPTED = "Twilio accepted the account's credentials on the capability poll."


def twilio_credential_problems(account_sid: str | None, auth_token: str | None) -> list:
	"""What is wrong with a Twilio SID and token, as user-facing sentences.

	None for either means "not checked" (a token unchanged on save is not
	re-read). An empty string is checked, and is a problem. The value is
	never included in a problem.
	"""
	problems = []
	if account_sid is not None and not ACCOUNT_SID.fullmatch(account_sid):
		problems.append(SID_PROBLEM)
	if auth_token is not None and not AUTH_TOKEN.fullmatch(auth_token):
		problems.append(TOKEN_PROBLEM)
	return problems
