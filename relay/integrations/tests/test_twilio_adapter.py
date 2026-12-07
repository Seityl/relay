# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The Twilio adapter speaks Twilio and stores Relay (#5).

Every test here is about a place where Twilio's shape and relay's shape
disagree, because those are the places a channel adapter goes wrong quietly:
an address that carries a scheme, a status vocabulary that is not relay's, a
signature computed over something other than the body, and one endpoint
serving two kinds of event.
"""

import base64
import hashlib
import hmac
import json
import pathlib
import unittest
from typing import ClassVar
from unittest.mock import MagicMock, patch

import frappe
import requests

from relay.integrations.base_adapter import PermanentRejection
from relay.integrations.twilio_adapter import STATUS_MAP, TwilioAdapter

AUTH_TOKEN = "test-auth-token"
ORIGIN = "https://relay.example"
PATH = "/api/method/relay.webhooks.handler.receive"

APP_ROOT = pathlib.Path(__file__).resolve().parents[2]
MESSAGE_JSON = APP_ROOT / "relay" / "doctype" / "relay_message" / "relay_message.json"


class _Account:
	"""The few attributes the adapter reads off a Relay Account."""

	name = "Twilio Test Account"
	identifier_value = "15550002222"
	credentials = json.dumps({"account_sid": "AC00000000000000000000000000000000"})

	def get(self, key, default=None):
		# #12: the adapter checks signing-secret presence without decrypting
		# -- a set Password field reads back masked-but-truthy.
		if key == "access_token":
			return AUTH_TOKEN
		return default

	def get_access_token(self):
		return AUTH_TOKEN


#: A real inbound WhatsApp message, captured from the Relay Webhook Log on
#: this deployment, with every identifier replaced. The *shape* is what two
#: hand-written fixtures got wrong and a live message found: `SmsStatus` is
#: present on inbound, and Frappe merges `account`/`cmd` into form_dict.
#:
#: The account SID, phone numbers and profile name are placeholders. This is
#: a public repository; the first version of this fixture carried the real
#: ones and GitHub push protection refused the push, which was the correct
#: call -- and it would not have flagged the phone number.
REAL_INBOUND = {
	"AccountSid": "AC00000000000000000000000000000000",
	"ApiVersion": "2010-04-01",
	"Body": "Hello",
	"ChannelMetadata": '{"type":"whatsapp","data":{"context":{"ProfileName":"Test Profile","WaId":"15550001111"}}}',
	"From": "whatsapp:+15550001111",
	"MessageSid": "SM00000000000000000000000000000000",
	"MessageType": "text",
	"NumMedia": "0",
	"NumSegments": "1",
	"ProfileName": "Test Profile",
	"SmsMessageSid": "SM00000000000000000000000000000000",
	"SmsSid": "SM00000000000000000000000000000000",
	"SmsStatus": "received",
	"To": "whatsapp:+15550002222",
	"WaId": "15550001111",
}


class _Request:
	def __init__(self, url, form, headers=None, path=None, query_string=b""):
		self.url = url
		self._form = form
		self.headers = headers or {}
		self.path = path or "/api/method/relay.webhooks.handler.receive"
		self.query_string = query_string

	@property
	def form(self):
		class _Form(dict):
			def to_dict(self):
				return dict(self)

		return _Form(self._form)


def _relay_message_statuses() -> set:
	"""The Select options, read from the DocType rather than from memory."""
	data = json.loads(MESSAGE_JSON.read_text())
	for field in data["fields"]:
		if field["fieldname"] == "status":
			return set(field["options"].split("\n"))
	raise AssertionError("Relay Message has no status field any more")


class TestTwilioAdapter(unittest.TestCase):
	def setUp(self):
		self.adapter = TwilioAdapter(_Account())
		# log_error commits; these tests run against relay.test without a
		# transaction wrapper, so its rows would leak. The tests assert on
		# the captured calls.
		log_error = patch("frappe.log_error")
		self.log_error = log_error.start()
		self.addCleanup(log_error.stop)

	# --- addresses -------------------------------------------------------

	def test_a_whatsapp_address_loses_its_scheme_and_its_plus(self):
		"""Relay stores identifiers bare.

		If `whatsapp:+1767...` reached `RelayContact.get_or_create`, the
		lookup would miss an existing `1767...` identifier and quietly build
		a second Contact for the same person.
		"""
		self.assertEqual(self.adapter.normalize_identifier("Phone", "whatsapp:+15550002222"), "15550002222")
		self.assertEqual(self.adapter.normalize_identifier("Phone", "+15550002222"), "15550002222")
		self.assertEqual(self.adapter.normalize_identifier("Phone", " 15550002222 "), "15550002222")

	def test_an_inbound_message_is_identified_by_its_bare_whatsapp_id(self):
		"""Twilio sends both `WaId` and `From`; only one is already bare."""
		payload = {
			"MessageSid": "SM123",
			"From": "whatsapp:+15550002222",
			"WaId": "15550002222",
			"Body": "hello",
			"ProfileName": "Jeriel",
			"NumMedia": "0",
		}

		message = self.adapter.parse_inbound_webhook(payload).messages[0]

		self.assertEqual(message.from_identifier.identifier_value, "15550002222")
		self.assertEqual(message.from_identifier.identifier_type, "Phone")
		self.assertEqual(message.from_identifier.display_name, "Jeriel")
		self.assertEqual(message.body, "hello")
		self.assertEqual(message.provider_message_id, "SM123")

	# --- one endpoint, two kinds of event --------------------------------

	def test_a_delivery_receipt_is_not_read_as_a_new_message(self):
		"""Both arrive at the same URL. `MessageStatus` is the only tell.

		Read as a message, a delivery receipt would create an inbound
		`Relay Message` with an empty body from the recipient, and run the
		intent engine and auto-reply rules against it.
		"""
		payload = {"MessageSid": "SM123", "MessageStatus": "delivered", "To": "whatsapp:+15550002222"}

		normalized = self.adapter.parse_inbound_webhook(payload)

		self.assertEqual(normalized.messages, [])
		self.assertEqual(len(normalized.status_events), 1)
		self.assertEqual(normalized.status_events[0].provider_message_id, "SM123")
		self.assertEqual(normalized.status_events[0].status, "Delivered")

	def test_a_real_inbound_message_is_not_mistaken_for_a_delivery_receipt(self):
		"""The bug a live message found and the hand-written fixtures missed.

		Twilio sends `SmsStatus=received` on inbound. Branching on the mere
		presence of `SmsStatus` reads a customer's message as a receipt for
		some other message and drops it -- no error, no Relay Message, the
		text simply gone.
		"""
		normalized = self.adapter.parse_inbound_webhook(REAL_INBOUND)

		self.assertEqual(
			normalized.status_events,
			[],
			"an inbound message carrying SmsStatus=received was classified as "
			"a delivery receipt and discarded",
		)
		self.assertEqual(len(normalized.messages), 1)

		message = normalized.messages[0]
		self.assertEqual(message.body, "Hello")
		self.assertEqual(message.from_identifier.identifier_value, "15550001111")
		self.assertEqual(message.from_identifier.display_name, "Test Profile")
		self.assertEqual(message.provider_message_id, "SM00000000000000000000000000000000")

	def test_a_delivery_receipt_is_still_told_apart_by_MessageStatus(self):
		"""The control for the fix above.

		Loosening the discriminator must not go so far that real receipts
		are read as inbound messages.
		"""
		receipt = {"MessageSid": "SM1", "MessageStatus": "delivered", "SmsStatus": "delivered"}
		normalized = self.adapter.parse_inbound_webhook(receipt)

		self.assertEqual(normalized.messages, [])
		self.assertEqual(len(normalized.status_events), 1)

	def test_the_signed_url_survives_a_proxy_that_rewrites_host_and_scheme(self):
		"""Captured from the proxy in front of this deployment.

		    Host                 198.51.100.35
		    X-Forwarded-Proto    http

		so `request.url` is `http://198.51.100.35/...` while Twilio signed
		`https://relay.example/...`. Repairing the received URL cannot
		work -- both the scheme and the host are wrong. The URL Twilio signed
		is the one we configured, so it is rebuilt from the site origin.
		"""
		public = "https://relay.example/api/method/relay.webhooks.handler.receive?account=Twilio-WhatsApp"
		as_received = _Request(
			url="http://198.51.100.35/api/method/relay.webhooks.handler.receive?account=Twilio-WhatsApp",
			form=REAL_INBOUND,
			headers={"Host": "198.51.100.35", "X-Forwarded-Proto": "http"},
			path="/api/method/relay.webhooks.handler.receive",
			query_string=b"account=Twilio-WhatsApp",
		)

		with patch("frappe.utils.get_url", return_value="https://relay.example"):
			self.assertEqual(self.adapter._signed_url(as_received), public)

			with patch("frappe.request", as_received):
				self.assertTrue(
					self.adapter.validate_webhook_signature(b"", self._sign(public, REAL_INBOUND)),
					"a signature Twilio computed over the public https URL was "
					"rejected because the proxy rewrote Host and scheme",
				)

	def test_a_status_event_arrives_already_translated(self):
		"""`webhooks/handler.py` never calls map_status itself.

		`_persist_status_event` branches on the literals Sent/Delivered/Read/
		Failed and writes `event.status` straight onto the document, so an
		untranslated `delivered` would be written into a Select that has no
		such option.
		"""
		payload = {"MessageSid": "SM1", "MessageStatus": "read"}
		event = self.adapter.parse_inbound_webhook(payload).status_events[0]

		self.assertEqual(event.status, "Read")
		self.assertNotEqual(event.status, "read")

	# --- the status vocabulary -------------------------------------------

	def test_every_mapped_status_is_one_relay_can_store(self):
		"""A Select field validates on save.

		Writing a value outside its options raises ValidationError mid-flight
		-- in a scheduled job that rolls back the whole transaction, taking
		unrelated work with it. So the map may only ever produce options that
		exist on the DocType, read here from the JSON rather than from
		memory.
		"""
		allowed = _relay_message_statuses()
		produced = set(STATUS_MAP.values())

		self.assertTrue(
			produced <= allowed,
			f"these map to statuses Relay Message cannot store: {sorted(produced - allowed)}",
		)

	def test_an_undelivered_message_is_a_failure_not_a_pending_state(self):
		"""Twilio's `undelivered` is terminal.

		Passing it through unmapped would leave the message looking like it
		was still on its way, for ever.
		"""
		self.assertEqual(self.adapter.map_status("undelivered"), "Failed")
		self.assertEqual(self.adapter.map_status("failed"), "Failed")

	def test_a_partially_delivered_receipt_is_stored_as_sent(self):
		"""#13 item 1: Twilio's documented `partially_delivered` passed
		through unmapped into a Select that has no such option and raised
		ValidationError mid-webhook (500, Twilio retries, the batch lost).
		It maps to Sent: the message left; Delivered would overclaim,
		Failed would lie."""
		self.assertEqual(self.adapter.map_status("partially_delivered"), "Sent")

	def test_an_unknown_status_is_skipped_and_named_not_guessed(self):
		"""#13 item 1: the pass-through default wrote provider vocabulary
		straight into a Select. An unknown status now maps to None: the
		parser skips the event and names it in the Error Log."""
		self.assertIsNone(self.adapter.map_status("something-new"))
		event = self.adapter._parse_status(
			{"MessageSid": "SM-unknown-status", "MessageStatus": "something-new"}
		)
		self.assertIsNone(event, "an unmappable status was parsed into an event")
		named = [
			c for c in self.log_error.call_args_list if "something-new" in str(c.kwargs.get("title", ""))
		]
		self.assertTrue(
			named,
			f"the skipped status was not named: {self.log_error.call_args_list}",
		)

	# --- the signing origin ----------------------------------------------

	def test_a_signature_check_without_host_name_names_the_config_gap(self):
		"""#13 item 3: with `host_name` unset, the origin Twilio signed is
		rebuilt from the request's own Host header -- so a proxy rewrite
		presents as a bad Auth Token and nobody is told why. The
		misconfiguration is named in the Error Log."""
		self.adapter._signed_url(type("_R", (), {"path": PATH, "query_string": b""})())
		named = [c for c in self.log_error.call_args_list if "host_name" in str(c.kwargs.get("title", ""))]
		self.assertTrue(named, f"the unset host_name was not named: {self.log_error.call_args_list}")

	def test_a_signature_check_with_host_name_set_does_not_warn(self):
		"""The control for the config-gap warning: with host_name set (the
		production configuration), the origin is canonical and nothing logs."""
		with patch.dict(frappe.local.conf, {"host_name": ORIGIN}):
			self.adapter._signed_url(type("_R", (), {"path": PATH, "query_string": b""})())
		named = [c for c in self.log_error.call_args_list if "host_name" in str(c.kwargs.get("title", ""))]
		self.assertFalse(
			named, f"host_name is set but the check still warned: {self.log_error.call_args_list}"
		)

	# --- the capability declaration --------------------------------------

	def test_read_receipts_are_not_claimed(self):
		"""`handler.py:299` calls `adapter.mark_read()` on anything claiming it.

		`mark_read` is not declared on BaseChannelAdapter and is not defined
		here, so claiming the feature would raise AttributeError into a
		swallowed `frappe.log_error` on every inbound message.
		"""
		self.assertFalse(self.adapter.supports("read_receipts"))
		self.assertFalse(
			hasattr(self.adapter, "mark_read"),
			"mark_read now exists, so supports('read_receipts') may be reconsidered",
		)

	def test_the_features_that_are_claimed_are_implemented(self):
		for feature in ("templates", "media", "webhooks", "status_callbacks"):
			self.assertTrue(self.adapter.supports(feature), feature)

	# --- signatures ------------------------------------------------------

	def _sign(self, url, params):
		payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
		return base64.b64encode(
			hmac.new(AUTH_TOKEN.encode(), payload.encode(), hashlib.sha1).digest()
		).decode()

	def _received(self, params):
		"""A request as it actually arrives: proxied, host and scheme rewritten."""
		return _Request(
			url="http://198.51.100.35" + PATH,
			form=params,
			headers={"Host": "198.51.100.35", "X-Forwarded-Proto": "http"},
			path=PATH,
			query_string=b"account=Twilio-WhatsApp",
		)

	def test_a_signature_over_the_url_and_sorted_params_is_accepted(self):
		"""The documented Twilio algorithm, reproduced independently here."""
		params = {"MessageSid": "SM1", "Body": "hi", "From": "whatsapp:+1767"}
		signed = f"{ORIGIN}{PATH}?account=Twilio-WhatsApp"

		with patch("frappe.utils.get_url", return_value=ORIGIN):
			with patch("frappe.request", self._received(params)):
				self.assertTrue(self.adapter.validate_webhook_signature(b"", self._sign(signed, params)))

	def test_a_signature_computed_over_a_different_url_is_rejected(self):
		"""The URL is part of what is signed, which is the point.

		Meta signs the body alone; if this adapter did the same, a payload
		captured from one endpoint would validate against another.
		"""
		params = {"MessageSid": "SM1", "Body": "hi"}
		signature = self._sign("https://evil.example/receive", params)

		with patch("frappe.utils.get_url", return_value=ORIGIN):
			with patch("frappe.request", self._received(params)):
				self.assertFalse(self.adapter.validate_webhook_signature(b"", signature))

	def test_a_tampered_parameter_is_rejected(self):
		signed = f"{ORIGIN}{PATH}?account=Twilio-WhatsApp"
		signature = self._sign(signed, {"MessageSid": "SM1", "Body": "hi"})

		with patch("frappe.utils.get_url", return_value=ORIGIN):
			with patch("frappe.request", self._received({"MessageSid": "SM1", "Body": "tampered"})):
				self.assertFalse(self.adapter.validate_webhook_signature(b"", signature))

	# --- query encoding behind the proxy (#49) ---------------------------

	SPACED = "Seityl Dev WhatsApp"

	def _arriving(self, params, query: bytes):
		return _Request(
			url="http://198.51.100.35" + PATH,
			form=params,
			headers={"Host": "198.51.100.35", "X-Forwarded-Proto": "http"},
			path=PATH,
			query_string=query,
		)

	def test_a_signature_over_the_percent20_url_validates_when_it_arrives_with_plus(self):
		"""#49, live on rxflow-dev: the operator configured `%20`, Twilio signed
		`%20`, and the upstream proxy forwarded `account=Seityl+Dev+WhatsApp`.
		Rebuilding the URL from the received query produced a different string,
		so a genuine webhook was refused 401 (Twilio 11200)."""
		params = {"MessageSid": "SM1", "Body": "hi"}
		signed = f"{ORIGIN}{PATH}?account=Seityl%20Dev%20WhatsApp"

		with patch("frappe.utils.get_url", return_value=ORIGIN):
			with patch("frappe.request", self._arriving(params, b"account=Seityl+Dev+WhatsApp")):
				self.assertTrue(self.adapter.validate_webhook_signature(b"", self._sign(signed, params)))

	def test_a_signature_over_the_plus_url_validates_when_it_arrives_with_plus(self):
		"""The URL relay now hands Twilio (quote_plus) is what the proxy forwards."""
		params = {"MessageSid": "SM1", "Body": "hi"}
		signed = f"{ORIGIN}{PATH}?account=Seityl+Dev+WhatsApp"

		with patch("frappe.utils.get_url", return_value=ORIGIN):
			with patch("frappe.request", self._arriving(params, b"account=Seityl+Dev+WhatsApp")):
				self.assertTrue(self.adapter.validate_webhook_signature(b"", self._sign(signed, params)))

	def test_a_wrong_token_fails_for_every_encoding_variant(self):
		"""The equivalent encodings widen which URL is hashed, never whether the
		HMAC with the Auth Token is required."""
		params = {"MessageSid": "SM1", "Body": "hi"}
		for signed_query in ("Seityl%20Dev%20WhatsApp", "Seityl+Dev+WhatsApp"):
			signed = f"{ORIGIN}{PATH}?account={signed_query}"
			payload = signed + "".join(f"{k}{params[k]}" for k in sorted(params))
			forged = base64.b64encode(
				hmac.new(b"not-the-token", payload.encode(), hashlib.sha1).digest()
			).decode()
			for arriving in (b"account=Seityl+Dev+WhatsApp", b"account=Seityl%20Dev%20WhatsApp"):
				with patch("frappe.utils.get_url", return_value=ORIGIN):
					with patch("frappe.request", self._arriving(params, arriving)):
						self.assertFalse(
							self.adapter.validate_webhook_signature(b"", forged),
							f"signed {signed_query}, arrived {arriving!r}: a wrong token validated",
						)

	def test_the_encoding_variants_are_a_small_fixed_set(self):
		from relay.integrations.twilio_adapter import _signed_url_variants

		self.assertEqual(
			_signed_url_variants("https://x/p?account=A+B"),
			["https://x/p?account=A+B", "https://x/p?account=A%20B"],
		)
		self.assertEqual(
			_signed_url_variants("https://x/p?account=A%20B"),
			["https://x/p?account=A%20B", "https://x/p?account=A+B"],
		)
		self.assertEqual(_signed_url_variants("https://x/p"), ["https://x/p"])

	def test_the_callback_url_encodes_spaces_in_the_account_name(self):
		"""Unencoded, `?account=Seityl Dev WhatsApp` is not a valid URL: the
		inbound twin was Twilio 11321 "Misconfigured webhook"."""
		account = _Account()
		account.name = self.SPACED
		with patch("frappe.utils.get_url", return_value=ORIGIN):
			url = TwilioAdapter(account)._callback_url()
		self.assertEqual(url, f"{ORIGIN}{PATH}?account=Seityl+Dev+WhatsApp")
		self.assertNotIn(" ", url)

	def test_the_webhook_url_helper_is_the_callback_url(self):
		from relay.integrations.twilio_adapter import webhook_url

		account = _Account()
		account.name = "A&B=C D"
		with patch("frappe.utils.get_url", return_value=ORIGIN):
			self.assertEqual(webhook_url(account.name), TwilioAdapter(account)._callback_url())
			self.assertEqual(webhook_url(account.name), f"{ORIGIN}{PATH}?account=A%26B%3DC+D")

	def test_the_webhook_answer_carries_no_message(self):
		"""Twilio reads the webhook response as TwiML and acts on it.

		Relay's generic `OK` was delivered to a real customer as a WhatsApp
		message reading "OK" -- once per inbound message, billable, from a
		handler that thought it was returning an HTTP status line. Observed
		on this deployment as SM<redacted>.

		Relay sends its replies through the outbound queue, so this response
		must never carry content.
		"""
		ack = self.adapter.webhook_ack()

		self.assertEqual(ack.status_code, 200)
		self.assertEqual(ack.content_type, "text/xml")

		body = ack.get_data(as_text=True)
		self.assertIn("<Response></Response>", body)
		self.assertNotIn("<Message", body, "the acknowledgement would send a message")
		self.assertNotIn("OK", body, "the literal OK is what reached a customer's phone")

	def test_the_default_acknowledgement_is_unchanged_for_other_providers(self):
		"""Meta ignores the response body and was built against `OK`.

		The fix belongs to the adapter that needs it, not to the shared
		default, so this pins that nothing changed for anyone else.
		"""
		from relay.integrations.base_adapter import BaseChannelAdapter

		ack = BaseChannelAdapter.webhook_ack(self.adapter)
		self.assertEqual(ack.get_data(as_text=True), "OK")
		self.assertEqual(ack.status_code, 200)

	def test_the_adapter_names_the_header_its_signature_arrives_in(self):
		"""The shared handler hardcoded Meta's header.

		Any other provider's signature was therefore never read -- and since
		the handler skips verification when it finds none, never checked.
		"""
		self.assertEqual(self.adapter.signature_header(), "X-Twilio-Signature")

	def test_an_unsigned_request_is_refused_for_this_channel(self):
		"""The Auth Token is both the API credential and the signing key.

		If sending works at all, verification is possible, so there is no
		configuration in which an unsigned webhook should be accepted.
		"""
		self.assertTrue(self.adapter.requires_valid_signature())

	def test_a_missing_signature_is_rejected_rather_than_waved_through(self):
		"""Deliberately unlike the Meta adapter.

		`MetaCloudAPIAdapter.validate_webhook_signature` returns True when no
		app secret is configured, and `handler.py:85` skips the check
		entirely when the header is absent. On a guest-callable endpoint that
		is a hole; this adapter does not widen it.
		"""
		url = "https://relay.example/api/method/relay.webhooks.handler.receive"
		with patch("frappe.request", _Request(url, {"MessageSid": "SM1"})):
			self.assertFalse(self.adapter.validate_webhook_signature(b"", ""))

	# --- media -----------------------------------------------------------

	def test_inbound_media_becomes_an_attachment_with_its_relay_content_type(self):
		payload = {
			"MessageSid": "SM9",
			"WaId": "15550002222",
			"NumMedia": "1",
			"MediaUrl0": "https://api.twilio.com/media/ME1",
			"MediaContentType0": "image/jpeg",
			"Body": "",
		}

		with patch.object(TwilioAdapter, "_download", return_value=b"bytes"):
			message = self.adapter.parse_inbound_webhook(payload).messages[0]

		self.assertEqual(message.content_type, "image")
		self.assertEqual(len(message.attachments), 1)
		self.assertEqual(message.attachments[0].mime_type, "image/jpeg")
		self.assertEqual(message.attachments[0].content, b"bytes")

	def test_a_mime_type_relay_has_no_option_for_is_stored_as_a_document(self):
		"""`content_type` is a Select too, so this cannot be passed through."""
		payload = {
			"MessageSid": "SM9",
			"WaId": "1767",
			"NumMedia": "1",
			"MediaUrl0": "https://api.twilio.com/media/ME1",
			"MediaContentType0": "application/vnd.oasis.opendocument.text",
		}

		with patch.object(TwilioAdapter, "_download", return_value=b""):
			message = self.adapter.parse_inbound_webhook(payload).messages[0]

		self.assertEqual(message.content_type, "document")


class _SendResponse:
	"""A fake requests response for the send path."""

	def __init__(self, status_code, payload):
		self.status_code = status_code
		self._payload = payload
		self.text = json.dumps(payload)

	def json(self):
		return self._payload

	def raise_for_status(self):
		if self.status_code >= 400:
			raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


class TestTwilioSendRefusals(unittest.TestCase):
	"""Provider refusals the retry backoff can never fix (Seityl/relay#7).

	Every code below is read from Twilio's own error-codes pages, and each
	is a property of the request or the account, not of the moment:
	retrying bills a call whose outcome cannot change.
	"""

	#: https://www.twilio.com/docs/api/errors/{code}
	DOCUMENTED_PERMANENT: ClassVar[dict] = {
		20003: "Permission Denied (credentials, or the Primary Compliance Profile gate)",
		21211: "Invalid 'To' Phone Number (not E.164)",
		63016: "Outside messaging window; use a Message Template instead",
		21608: "unverified recipient on a trial / compliance-gated account",
		21610: "recipient unsubscribed (replied STOP)",
	}

	def setUp(self):
		self.adapter = TwilioAdapter(_Account())
		self.queue_doc = MagicMock(
			message_type="Freeform",
			content_type="text",
			message_body="hello",
			media_url="",
			template="",
			template_parameters="",
			interactive_payload="",
			contact="contact-hash",
		)

	def _send_with(self, response):
		with (
			patch.object(TwilioAdapter, "_resolve_recipient", return_value="whatsapp:+15550001111"),
			patch.object(TwilioAdapter, "_callback_url", return_value="https://relay.example/cb"),
			patch("relay.integrations.twilio_adapter.requests.post", return_value=response),
			patch("frappe.log_error"),
		):
			return self.adapter.send(self.queue_doc)

	def test_every_documented_deterministic_twilio_code_is_a_permanent_rejection(self):
		for code, meaning in self.DOCUMENTED_PERMANENT.items():
			with self.subTest(code=code, meaning=meaning):
				with self.assertRaises(PermanentRejection) as refused:
					self._send_with(_SendResponse(400, {"code": code, "message": meaning}))
				self.assertIn(str(code), str(refused.exception))
				self.assertIn(meaning, str(refused.exception))

	def test_an_unmapped_twilio_code_still_rides_the_backoff(self):
		"""Not every refusal is deterministic: an unmapped code keeps the
		behaviour the queue already has -- a plain ValidationError it retries."""
		with self.assertRaises(frappe.ValidationError) as raised:
			self._send_with(_SendResponse(400, {"code": 12345, "message": "mystery"}))
		self.assertNotIsInstance(raised.exception, PermanentRejection)

	def test_a_transport_failure_is_not_a_refusal(self):
		"""'Could not reach Twilio' is a moment, not a verdict."""
		with (
			patch.object(TwilioAdapter, "_resolve_recipient", return_value="whatsapp:+15550001111"),
			patch.object(TwilioAdapter, "_callback_url", return_value="https://relay.example/cb"),
			patch(
				"relay.integrations.twilio_adapter.requests.post",
				side_effect=requests.ConnectionError("down"),
			),
			patch("frappe.log_error"),
		):
			with self.assertRaises(frappe.ValidationError) as raised:
				self.adapter.send(self.queue_doc)
		self.assertNotIsInstance(raised.exception, PermanentRejection)
