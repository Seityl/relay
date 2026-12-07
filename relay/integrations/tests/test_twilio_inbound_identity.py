# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Inbound sender identity (BSUID) and inbound media retention on Twilio (#46)."""

import json
import unittest
from unittest.mock import MagicMock, patch

from relay.integrations.base_adapter import Attachment
from relay.integrations.twilio_adapter import TwilioAdapter

ACCOUNT_SID = "AC" + "0" * 32
MEDIA_URL = (
	f"https://api.twilio.com/2010-04-01/Accounts/{ACCOUNT_SID}/Messages/MM{'1' * 32}/Media/ME{'2' * 32}"
)


class _Account:
	name = "Twilio Identity Test"
	identifier_value = "17675550000"
	credentials = json.dumps({"account_sid": ACCOUNT_SID})

	def get(self, key, default=None):
		return "token" if key == "access_token" else default

	def get_access_token(self):
		return "token"


class TestSenderIdentity(unittest.TestCase):
	def setUp(self):
		self.adapter = TwilioAdapter(_Account())

	def test_a_phone_sender_is_a_phone_identifier(self):
		who = self.adapter._sender_identifier({"WaId": "17675551234", "From": "whatsapp:+17675551234"})
		self.assertEqual((who.identifier_type, who.identifier_value), ("Phone", "17675551234"))
		who = self.adapter._sender_identifier({"From": "whatsapp:+17675551234"})
		self.assertEqual((who.identifier_type, who.identifier_value), ("Phone", "17675551234"))

	def test_a_bsuid_sender_without_a_phone_is_a_chat_id(self):
		# "If no phone number is present, Twilio populates the to, from, and
		# ExternalUserId fields with the BSUID" (/docs/whatsapp/key-concepts).
		payload = {"From": "whatsapp:DM.ab12cd34", "ExternalUserId": "DM.ab12cd34", "ProfileName": "Pat"}
		who = self.adapter._sender_identifier(payload)
		self.assertEqual(
			(who.identifier_type, who.identifier_value, who.display_name), ("Chat ID", "DM.ab12cd34", "Pat")
		)
		who = self.adapter._sender_identifier({"From": "whatsapp:DM.ab12cd34"})
		self.assertEqual((who.identifier_type, who.identifier_value), ("Chat ID", "DM.ab12cd34"))


class TestMediaRetention(unittest.TestCase):
	def setUp(self):
		self.adapter = TwilioAdapter(_Account())

	def test_stored_media_is_deleted_from_twilio(self):
		with patch(
			"relay.integrations.twilio_adapter.requests.delete", return_value=MagicMock(status_code=204)
		) as delete:
			self.adapter.discard_provider_media(Attachment(file_url=MEDIA_URL))
		delete.assert_called_once()
		self.assertEqual(delete.call_args.args[0], MEDIA_URL + ".json")
		self.assertEqual(delete.call_args.kwargs["auth"], (ACCOUNT_SID, "token"))

	def test_only_twilio_media_urls_are_touched(self):
		with patch("relay.integrations.twilio_adapter.requests.delete") as delete:
			for url in ("", "/files/rx.jpg", "https://example.com/Media/ME1", MEDIA_URL + "/extra"):
				self.adapter.discard_provider_media(Attachment(file_url=url))
		delete.assert_not_called()

	def test_a_failed_delete_is_logged_not_raised(self):
		with (
			patch(
				"relay.integrations.twilio_adapter.requests.delete",
				return_value=MagicMock(status_code=500, text="x"),
			),
			patch("relay.integrations.twilio_adapter.frappe.log_error") as logged,
		):
			self.adapter.discard_provider_media(Attachment(file_url=MEDIA_URL))
		logged.assert_called_once()
