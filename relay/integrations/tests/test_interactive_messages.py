# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""In-session interactive messages through Twilio, end to end against the database (#58).

No test here reaches Twilio: `requests.get`/`requests.post` are patched to
raise in every test unless a test answers a URL itself. Shapes:
- create: https://www.twilio.com/docs/content/twiliolist-picker,
  https://www.twilio.com/docs/content/twilio-quick-reply (create response
  `sid`, as content-api-resources documents it);
- send: Messages.json with `ContentSid`, as relay already sends templates;
- inbound: `ButtonPayload`/`ButtonText` are documented at
  https://www.twilio.com/docs/messaging/guides/webhook-request; `ListId`/
  `ListTitle` are NOT documented there (see interactive_reply) and are
  fixtures of the names relay expects, pending a live reply.
"""

import json
from unittest.mock import patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from relay.compliance import capability as rules
from relay.compliance import send_policy
from relay.integrations import interactive_messages as service
from relay.integrations import twilio_content
from relay.integrations.twilio_adapter import TwilioAdapter, interactive_reply
from relay.queue import outbound_queue
from relay.webhooks import handler

ACCOUNT = "Interactive Twilio Account"
ACCOUNT_SID = "AC" + "0" * 32
SENDER = "17675550900"
PHONE = "17675550901"
SID = "HX" + "d" * 32
SID_2 = "HX" + "e" * 32
ITEMS = [
	{"id": "opt-a", "title": "Option A", "description": "The first option"},
	{"id": "opt-b", "title": "Option B", "description": "The second option"},
]


class _Response:
	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self._payload = payload or {}
		self.text = json.dumps(self._payload)

	def json(self):
		return self._payload

	def raise_for_status(self):
		if self.status_code >= 400:
			raise requests.HTTPError(f"{self.status_code}", response=self)


def _no_network(*args, **kwargs):
	raise AssertionError(f"a test reached for the network: {args} {kwargs}")


class _Base(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Relay Account", ACCOUNT):
			account = frappe.get_doc(
				{
					"doctype": "Relay Account",
					"account_name": ACCOUNT,
					"status": "Active",
					"channel": "Twilio",
					"identifier_value": SENDER,
					"credentials": json.dumps({"account_sid": ACCOUNT_SID}),
				}
			)
			account.access_token = "0" * 32
			account.insert(ignore_permissions=True)
		frappe.db.set_value("Relay Channel", "Twilio", "enabled", 1)
		cls.contact = frappe.get_doc(
			{
				"doctype": "Relay Contact",
				"display_name": "Interactive Contact",
				"identifiers": [{"identifier_type": "Phone", "identifier_value": PHONE, "is_primary": 1}],
			}
		).insert(ignore_permissions=True)

	def setUp(self):
		frappe.db.savepoint("interactive")
		self.addCleanup(frappe.db.rollback, save_point="interactive")
		for method in ("get", "post"):
			patcher = patch.object(requests, method, side_effect=_no_network)
			self.addCleanup(patcher.stop)
			patcher.start()
		committing = patch("frappe.db.commit")
		committing.start()
		self.addCleanup(committing.stop)

	def inbound(self, **age):
		message = frappe.get_doc(
			{
				"doctype": "Relay Message",
				"contact": self.contact.name,
				"account": ACCOUNT,
				"direction": "Incoming",
				"status": "Delivered",
				"message_type": "Freeform",
				"content_type": "text",
				"message_body": "hello",
			}
		).insert(ignore_permissions=True)
		if age:
			frappe.db.set_value("Relay Message", message.name, "creation", add_to_date(now_datetime(), **age))
		return message

	def content_api(self, *sids):
		"""Answer Content API creates with `sids` in turn; record each body."""
		sent, answers = [], list(sids)

		def post(url, **kwargs):
			if url != twilio_content.CONTENT_URL:
				raise AssertionError(f"relay posted somewhere unexpected: {url}")
			sent.append(kwargs["json"])
			return _Response(201, {"sid": answers.pop(0), "account_sid": ACCOUNT_SID})

		return sent, patch.object(twilio_content.requests, "post", side_effect=post)

	def send(self, **kw):
		kw.setdefault("body", "Choose one")
		kw.setdefault("button_text", "See options")
		if "buttons" not in kw:
			kw.setdefault("items", ITEMS)
		return service.send_interactive(ACCOUNT, self.contact.name, **kw)


class TestSendingInsideTheWindow(_Base):
	def test_a_list_is_created_once_then_sent_by_content_sid(self):
		self.inbound(hours=-1)
		created, fake = self.content_api(SID)
		with fake:
			first = self.send(reference_doctype="User", reference_name="Administrator")
			second = self.send()

		self.assertEqual(len(created), 1, "the second send must reuse the cached ContentSid")
		self.assertEqual(
			created[0]["types"],
			{
				"twilio/list-picker": {
					"body": "Choose one",
					"button": "See options",
					"items": [
						{"id": "opt-a", "item": "Option A", "description": "The first option"},
						{"id": "opt-b", "item": "Option B", "description": "The second option"},
					],
				}
			},
		)
		self.assertEqual((first["content_sid"], first["created"]), (SID, True))
		self.assertEqual((second["content_sid"], second["created"]), (SID, False))

		message = frappe.get_doc("Relay Message", first["message_id"])
		self.assertEqual((message.message_type, message.content_type), ("Interactive", "interactive"))
		self.assertEqual(message.message_body, "Choose one")
		self.assertEqual((message.reference_doctype, message.reference_name), ("User", "Administrator"))
		payload = json.loads(message.interactive_payload)
		self.assertEqual(payload["content_sid"], SID)
		self.assertEqual(payload["content_type"], "twilio/list-picker")
		self.assertEqual([i["id"] for i in payload["items"]], ["opt-a", "opt-b"])

		cached = frappe.get_doc("Relay Interactive Content", first["definition_key"])
		self.assertEqual((cached.account, cached.content_sid), (ACCOUNT, SID))

		row = frappe.get_all(
			"Relay Outbound Queue",
			filters={"thread": message.thread, "message_type": "Interactive"},
			pluck="name",
		)[0]
		sent = []

		def messages_post(url, data=None, auth=None, timeout=None):
			sent.append((url, data))
			return _Response(201, {"sid": "SM" + "1" * 32})

		with patch("relay.integrations.twilio_adapter.requests.post", side_effect=messages_post):
			self.assertEqual(outbound_queue._process_single(row), "sent")
		url, data = sent[0]
		self.assertTrue(url.endswith(f"/Accounts/{ACCOUNT_SID}/Messages.json"))
		self.assertEqual(data["ContentSid"], SID)
		self.assertEqual(data["To"], f"whatsapp:+{PHONE}")
		self.assertNotIn("Body", data)

	def test_quick_reply_buttons_are_their_own_definition(self):
		self.inbound(hours=-1)
		created, fake = self.content_api(SID, SID_2)
		with fake:
			listed = self.send()
			buttons = self.send(body="Confirm?", buttons=[{"id": "yes", "title": "Yes"}])
		self.assertEqual(len(created), 2)
		self.assertEqual(
			created[1]["types"],
			{"twilio/quick-reply": {"body": "Confirm?", "actions": [{"type": "QUICK_REPLY", "title": "Yes", "id": "yes"}]}},
		)  # fmt: skip
		self.assertNotEqual(listed["definition_key"], buttons["definition_key"])
		self.assertEqual(buttons["content_sid"], SID_2)


class TestRefusals(_Base):
	def test_outside_the_window_nothing_is_created_and_nothing_is_queued(self):
		self.inbound(hours=-30)
		created, fake = self.content_api(SID)
		before = frappe.db.count("Relay Message", {"contact": self.contact.name, "direction": "Outgoing"})
		with fake, self.assertRaises(send_policy.CapabilityRefusal) as refused:
			self.send()
		self.assertEqual(refused.exception.dimension, rules.SESSION_WINDOW)
		self.assertEqual(created, [])
		self.assertEqual(
			frappe.db.count("Relay Message", {"contact": self.contact.name, "direction": "Outgoing"}), before
		)

	def test_can_send_refuses_outside_and_allows_inside(self):
		decision = send_policy.can_send(ACCOUNT, self.contact.name, "interactive")
		self.assertEqual((decision.allowed, decision.dimension), (False, rules.SESSION_WINDOW))
		self.inbound(hours=-1)
		self.assertTrue(send_policy.can_send(ACCOUNT, self.contact.name, "interactive").allowed)

	def test_a_definition_twilio_would_refuse_is_refused_before_any_call(self):
		self.inbound(hours=-1)
		created, fake = self.content_api(SID)
		too_many = [{"id": f"i{n}", "title": f"Item {n}", "description": "d"} for n in range(11)]
		with fake, self.assertRaises(frappe.ValidationError):
			self.send(items=too_many)
		self.assertEqual(created, [])

	def test_a_twilio_create_refusal_caches_nothing(self):
		self.inbound(hours=-1)

		def refuse(url, **kwargs):
			return _Response(400, {"code": 20001, "message": "bad"})

		with (
			patch.object(twilio_content.requests, "post", side_effect=refuse),
			self.assertRaises(frappe.ValidationError),
		):
			self.send()
		self.assertFalse(frappe.db.count("Relay Interactive Content", {"account": ACCOUNT}))

	def test_a_queued_interactive_row_is_refused_if_the_window_closed_while_it_waited(self):
		self.inbound(hours=-1)
		_created, fake = self.content_api(SID)
		with fake:
			result = self.send()
		self.assertEqual(send_policy.kind_for("Interactive", "interactive"), rules.KIND_INTERACTIVE)
		# The window closes while the row waits: the queue re-asks can_send.
		frappe.db.set_value(
			"Relay Message",
			{"contact": self.contact.name, "direction": "Incoming"},
			"creation",
			add_to_date(now_datetime(), hours=-30),
		)
		thread = frappe.db.get_value("Relay Message", result["message_id"], "thread")
		row = frappe.get_all(
			"Relay Outbound Queue", filters={"thread": thread, "message_type": "Interactive"}, pluck="name"
		)[0]
		self.assertEqual(outbound_queue._process_single(row), "refused")


class TestTheAdapterSends(_Base):
	def test_an_interactive_row_without_a_content_sid_is_refused_not_sent_as_text(self):
		adapter = TwilioAdapter(frappe.get_doc("Relay Account", ACCOUNT))
		for payload in ("", "{}", json.dumps({"content_sid": "not-a-sid"})):
			with self.assertRaises(frappe.ValidationError):
				adapter._interactive_fields(frappe._dict(name="Q-1", interactive_payload=payload))
		self.assertEqual(
			adapter._interactive_fields(frappe._dict(name="Q-1", interactive_payload={"content_sid": SID})),
			{"ContentSid": SID},
		)


class TestInboundReplies(_Base):
	def adapter(self):
		return TwilioAdapter(frappe.get_doc("Relay Account", ACCOUNT))

	def webhook(self, **extra):
		payload = {
			"MessageSid": "SM" + frappe.generate_hash(length=32),
			"AccountSid": ACCOUNT_SID,
			"From": f"whatsapp:+{PHONE}",
			"To": f"whatsapp:+{SENDER}",
			"WaId": PHONE,
			"ProfileName": "Interactive Contact",
			"NumMedia": "0",
			"SmsStatus": "received",
		}
		payload.update(extra)
		return payload

	def persist(self, payload):
		normalized = self.adapter().parse_inbound_webhook(payload, ACCOUNT)
		self.assertEqual(len(normalized.messages), 1)
		with patch.object(handler, "classify_message"), patch.object(handler, "run_hooks"):
			handler._persist_inbound_message(normalized.messages[0], ACCOUNT)
		return frappe.get_doc("Relay Message", {"message_id": payload["MessageSid"], "direction": "Incoming"})

	def test_a_list_reply_lands_on_the_message_as_interactive_payload(self):
		message = self.persist(
			self.webhook(
				Body="Option B",
				ListId="opt-b",
				ListTitle="Option B",
				OriginalRepliedMessageSid="SM" + "2" * 32,
			)
		)
		self.assertEqual((message.message_type, message.content_type), ("Interactive", "interactive"))
		self.assertEqual(message.message_body, "Option B")
		self.assertEqual(
			json.loads(message.interactive_payload),
			{"type": "list_reply", "id": "opt-b", "title": "Option B", "replied_to": "SM" + "2" * 32},
		)

	def test_a_live_list_reply_shows_the_title_not_the_id(self):
		"""The params of the live list reply on rxflow-dev, 2026-12-07 (relay#58).

		Twilio's `Body` carried the item id, so the inbox showed `check-a`
		(Name Tag Rule): the body is the human title; the id lives only in
		interactive_payload.
		"""
		replied_to = "MM" + "3" * 32
		message = self.persist(
			self.webhook(
				Body="check-a",
				ListId="check-a",
				ListTitle="Option A",
				ListDescription="First test choice",
				MessageType="interactive",
				OriginalRepliedMessageSid=replied_to,
				OriginalRepliedMessageSender=f"whatsapp:+{SENDER}",
			)
		)
		self.assertEqual((message.message_type, message.content_type), ("Interactive", "interactive"))
		self.assertEqual(message.message_body, "Option A")
		self.assertEqual(
			json.loads(message.interactive_payload),
			{
				"type": "list_reply",
				"id": "check-a",
				"title": "Option A",
				"description": "First test choice",
				"replied_to": replied_to,
			},
		)

	def test_a_reply_without_a_title_falls_back_to_body(self):
		message = self.persist(self.webhook(Body="Yes", ButtonPayload="yes"))
		self.assertEqual(message.message_body, "Yes")
		self.assertEqual(json.loads(message.interactive_payload)["title"], "Yes")

	def test_a_quick_reply_lands_with_its_payload(self):
		message = self.persist(self.webhook(Body="Yes", ButtonPayload="yes", ButtonText="Yes"))
		self.assertEqual(
			json.loads(message.interactive_payload), {"type": "button_reply", "id": "yes", "title": "Yes"}
		)

	def test_plain_text_is_unchanged(self):
		message = self.persist(self.webhook(Body="hello"))
		self.assertEqual((message.message_type, message.content_type), ("Freeform", "text"))
		self.assertFalse(message.interactive_payload)


class TestReplyParsing(IntegrationTestCase):
	def test_list_fields_win_over_button_fields_and_title_falls_back_to_body(self):
		self.assertEqual(
			interactive_reply({"ListId": "a", "ButtonPayload": "a", "Body": "A"}),
			{"type": "list_reply", "id": "a", "title": "A"},
		)
		self.assertEqual(
			interactive_reply({"ButtonPayload": "b", "Body": "B"}),
			{"type": "button_reply", "id": "b", "title": "B"},
		)
		self.assertEqual(interactive_reply({"Body": "hello"}), {})
		self.assertEqual(interactive_reply({"ButtonPayload": "", "Body": "x"}), {})
