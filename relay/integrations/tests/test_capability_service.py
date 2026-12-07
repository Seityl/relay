# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The capability model against the database, with Twilio's HTTP mocked (#46).

Every mocked response is shaped as Twilio's own OpenAPI documents it
(github.com/twilio/twilio-oai, spec/json):
- twilio_trusthub_v1.json: GET /v1/CustomerProfiles -> {"results": [customer_profile], "meta"};
  GET /v1/Policies/{sid} -> {sid, friendly_name, requirements, url} (the Policies page's
  example friendly_name: "Primary Customer Profile of type Business");
  GET /v1/CustomerProfiles/{sid}/EntityAssignments -> {"results": [{sid, object_sid, ...}]};
  GET /v1/EndUsers/{sid} -> {sid, friendly_name, type, attributes}.
- twilio_messaging_v2.json: GET /v2/Channels/Senders?Channel=whatsapp -> {"senders": [...], "meta"}.
- twilio_content_v2.json: GET /v2/ContentAndApprovals -> {"contents": [...], "meta"}.
The individual policy's friendly_name and EndUser type are not documented
(twilio-profile-types.md §(d) 2-3); the fixtures use the documented
business wording's individual counterpart and say so.

`frappe.db.commit` is patched for every test: the services commit (they
are jobs), and a commit would end the class transaction IntegrationTestCase
rolls back.
"""

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from relay.compliance import capability as c
from relay.compliance import send_policy
from relay.integrations import capability as service
from relay.integrations.base_adapter import PermanentRejection

SENDER_NUMBER = "17675550000"
PHONE_A = "17675551001"
PHONE_B = "17675551002"
META = {"page": 0, "page_size": 50, "next_page_url": None, "key": "results"}

INDIVIDUAL_POLICY = "RN11111111111111111111111111111111"  # placeholder: Twilio publishes no primary SID
BUSINESS_POLICY = "RN22222222222222222222222222222222"


def _profile(sid, status, policy):
	return {
		"sid": sid,
		"account_sid": "AC00000000000000000000000000000000",
		"policy_sid": policy,
		"friendly_name": f"profile {sid}",
		"status": status,
		"valid_until": None,
		"email": "ops@example.com",
		"errors": None,
	}


def _response(status=200, body=None):
	response = MagicMock(status_code=status)
	response.json.return_value = body if body is not None else {}
	response.text = json.dumps(body or {})
	return response


class TwilioFake:
	"""Routes the reader's GETs to documented shapes; records every URL asked."""

	def __init__(self, profiles=None, sender_status="ONLINE", limit="250 Customers/24hr", fail=None):
		self.profiles = (
			profiles if profiles is not None else [_profile("BU1", "twilio-approved", INDIVIDUAL_POLICY)]
		)
		self.sender_status = sender_status
		self.limit = limit
		self.fail = fail or {}
		self.urls = []

	def __call__(self, url, params=None, auth=None, timeout=None):
		self.urls.append(url)
		for fragment, (status, body) in self.fail.items():
			if fragment in url:
				return _response(status, body)
		if url.endswith("/v1/CustomerProfiles"):
			return _response(body={"results": self.profiles, "meta": META})
		if f"/v1/Policies/{INDIVIDUAL_POLICY}" in url:
			# Undocumented individual counterpart of the documented business name.
			return _response(
				body={
					"sid": INDIVIDUAL_POLICY,
					"friendly_name": "Primary Customer Profile of type Individual",
				}
			)
		if f"/v1/Policies/{BUSINESS_POLICY}" in url:
			return _response(
				body={"sid": BUSINESS_POLICY, "friendly_name": "Primary Customer Profile of type Business"}
			)
		if url.endswith("/EntityAssignments"):
			profile_sid = url.split("/CustomerProfiles/")[1].split("/")[0]
			return _response(
				body={
					"results": [
						{"sid": "BV1", "customer_profile_sid": profile_sid, "object_sid": f"IT{profile_sid}"}
					],
					"meta": META,
				}
			)
		if "/v1/EndUsers/ITBU2" in url:
			return _response(
				body={
					"sid": "ITBU2",
					"type": "customer_profile_business_information",
					"attributes": {"business_identity": "direct_customer", "business_name": "Pharmacy Ltd"},
				}
			)
		if "/v1/EndUsers/" in url:
			return _response(body={"sid": "ITBU1", "type": "individual_information", "attributes": {}})
		if "/v2/Channels/Senders" in url:
			return _response(
				body={
					"senders": [
						{
							"sid": "XEaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
							"status": self.sender_status,
							"sender_id": f"whatsapp:+{SENDER_NUMBER}",
							"compliance": None,
							"properties": {"quality_rating": "HIGH", "messaging_limit": self.limit},
							"offline_reasons": None,
						}
					],
					"meta": {**META, "key": "senders"},
				}
			)
		if "/v2/ContentAndApprovals" in url:
			return _response(
				body={
					"contents": [
						{
							"sid": "HXcap0001",
							"friendly_name": "ready",
							"approval_requests": {
								"name": "ready",
								"category": "UTILITY",
								"status": "approved",
							},
						}
					],
					"meta": {**META, "key": "contents"},
				}
			)
		return _response(404, {"code": 20404, "message": "not found"})


class CapabilityTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.account = frappe.get_doc(
			{
				"doctype": "Relay Account",
				"account_name": "Capability Twilio",
				"status": "Active",
				"channel": "Twilio",
				"identifier_value": SENDER_NUMBER,
				# The shapes Twilio issues (#49 refuses anything else on save).
				"access_token": "0" * 32,
				"credentials": json.dumps({"account_sid": "AC00000000000000000000000000000000"}),
			}
		).insert(ignore_permissions=True)
		cls.contact_a = cls._contact(PHONE_A)
		cls.contact_b = cls._contact(PHONE_B)
		cls.template = frappe.get_doc(
			{
				"doctype": "Relay Template",
				"template_name": "capability_ready",
				"language_code": "en",
				"channel": "Twilio",
				"category": "UTILITY",
				"status": "Approved",
				"provider_template_id": "HXcap0001",
				"body_text": "Your order is ready",
			}
		).insert(ignore_permissions=True)

	@classmethod
	def _contact(cls, phone):
		return frappe.get_doc(
			{
				"doctype": "Relay Contact",
				"display_name": f"Capability {phone}",
				"identifiers": [{"identifier_type": "Phone", "identifier_value": phone, "is_primary": 1}],
			}
		).insert(ignore_permissions=True)

	def setUp(self):
		frappe.db.savepoint("capability")
		self.addCleanup(frappe.db.rollback, save_point="capability")
		committing = patch("frappe.db.commit")
		committing.start()
		self.addCleanup(committing.stop)

	def refresh(self, fake=None):
		fake = fake or TwilioFake()
		with patch("relay.integrations.twilio_capability.requests.get", side_effect=fake):
			service.refresh_capability(self.account.name)
		return fake

	def row(self, dimension):
		return frappe.get_doc("Relay Account Capability", f"{self.account.name}-{dimension}")

	def inbound(self, contact, **age):
		message = frappe.get_doc(
			{
				"doctype": "Relay Message",
				"contact": contact.name,
				"account": self.account.name,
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

	def send(self, phone, **kwargs):
		from relay.relay.doctype.relay_message.relay_message import send_message

		return send_message(
			recipient_type="Phone", recipient_value=phone, account=self.account.name, **kwargs
		)


class TestRefresh(CapabilityTestCase):
	def test_refresh_records_the_live_facts_the_operator_needs(self):
		fake = self.refresh()
		identity = self.row(c.IDENTITY)
		self.assertEqual((identity.status, identity.profile_type), (c.OK, "individual"))
		self.assertEqual(identity.detail, c.REASONS["profile.approved.individual"])
		facts = json.loads(identity.facts)
		self.assertEqual(facts["policy_sid"], INDIVIDUAL_POLICY)
		self.assertEqual(facts["policy_friendly_name"], "Primary Customer Profile of type Individual")
		self.assertEqual(facts["end_user_types"], ["individual_information"])
		self.assertFalse(facts["converting"])

		sender = self.row(c.SENDER)
		self.assertEqual(sender.status, c.OK)
		self.assertEqual(json.loads(sender.facts)["messaging_limit"], "250 Customers/24hr")
		self.assertEqual(json.loads(sender.facts)["quality_rating"], "HIGH")
		self.assertEqual(self.row(c.MESSAGING_LIMIT).provider_value, "250 Customers/24hr")
		self.assertEqual(self.row(c.QUALITY).provider_value, "HIGH")
		self.assertEqual(self.row(c.TEMPLATE).status, c.OK)
		self.assertEqual(self.row(c.SERVICE_TIER).source, c.SOURCE_LOCAL)
		self.assertTrue(any("/v2/Channels/Senders" in u for u in fake.urls))

		report = service.capability_report(self.account.name)
		self.assertEqual([r["dimension"] for r in report], list(c.DIMENSIONS))

	def test_an_approved_template_relay_polled_is_not_reported_as_none_found(self):
		# #47: the account-wide list knows none of relay's templates, but relay's
		# per-template poll has one Approved.
		empty = (200, {"contents": [], "meta": {**META, "key": "contents"}})
		self.refresh(TwilioFake(fail={"/v2/ContentAndApprovals": empty}))

		template = self.row(c.TEMPLATE)
		self.assertEqual(template.status, c.OK)
		self.assertNotIn("No WhatsApp templates found", template.detail)
		self.assertIn("1 Approved", template.detail)

	def test_profile_type_is_re_read_on_every_refresh(self):
		self.refresh()
		self.assertEqual(self.row(c.IDENTITY).profile_type, "individual")
		converting = TwilioFake(
			profiles=[
				_profile("BU1", "twilio-approved", INDIVIDUAL_POLICY),
				_profile("BU2", "in-review", BUSINESS_POLICY),
			]
		)
		self.refresh(converting)
		identity = self.row(c.IDENTITY)
		self.assertTrue(identity.converting)
		self.assertEqual(identity.detail, c.REASONS["profile.converting"])
		converted = TwilioFake(profiles=[_profile("BU2", "twilio-approved", BUSINESS_POLICY)])
		self.refresh(converted)
		identity = self.row(c.IDENTITY)
		self.assertEqual((identity.status, identity.profile_type, identity.converting), (c.OK, "business", 0))

	def test_a_profile_in_review_refuses_every_send_before_it_is_queued(self):
		self.refresh(TwilioFake(profiles=[_profile("BU1", "in-review", INDIVIDUAL_POLICY)]))
		before = frappe.db.count("Relay Message", {"account": self.account.name})
		with self.assertRaises(PermanentRejection) as raised:
			self.send(PHONE_A, template=self.template.name)
		self.assertIn(c.REASONS["profile.reviewing"], str(raised.exception))
		self.assertEqual(frappe.db.count("Relay Message", {"account": self.account.name}), before)
		decision = send_policy.can_send(self.account.name, self.contact_a.name, "template:UTILITY")
		self.assertEqual((decision.allowed, decision.dimension, decision.code), (False, c.IDENTITY, "20003"))

	def test_20003_during_the_poll_with_an_approved_profile_is_credentials(self):
		self.refresh()
		fake = TwilioFake(fail={"/v2/Channels/Senders": (401, {"code": 20003, "message": "Authenticate"})})
		self.refresh(fake)
		self.assertEqual(self.row(c.CREDENTIALS).status, c.BLOCKED)
		self.assertNotEqual(self.row(c.IDENTITY).status, c.BLOCKED)

	def test_a_successful_poll_records_credentials_ok(self):
		"""#49: credentials stayed "Unknown / Never observed" after a clean poll,
		because only a 20003 ever wrote the row. Twilio answering the
		authenticated reads is the observation that the credentials work."""
		self.refresh()
		credentials = self.row(c.CREDENTIALS)
		self.assertEqual((credentials.status, credentials.source), (c.OK, c.SOURCE_POLL))
		report = {r["dimension"]: r for r in service.capability_report(self.account.name)}
		self.assertEqual(report[c.CREDENTIALS]["status"], c.OK)

	def test_a_20003_poll_does_not_also_claim_credentials_ok(self):
		self.refresh()
		fake = TwilioFake(fail={"/v2/Channels/Senders": (401, {"code": 20003, "message": "Authenticate"})})
		self.refresh(fake)
		self.assertEqual(self.row(c.CREDENTIALS).status, c.BLOCKED)

	def test_a_malformed_sid_is_a_credentials_failure_not_a_crash(self):
		"""#49, live: the placeholder `AC…` raised UnicodeEncodeError inside
		requests' Basic auth header and the refresh died. It is now refused
		before any call, recorded on `credentials` with the reason, and the
		report is returned."""
		frappe.db.set_value(
			"Relay Account", self.account.name, "credentials", json.dumps({"account_sid": "AC…"})
		)
		fake = TwilioFake()
		with patch("relay.integrations.twilio_capability.requests.get", side_effect=fake):
			report = service.refresh_capability(self.account.name)
		self.assertEqual(fake.urls, [], "a malformed SID still reached Twilio")
		credentials = self.row(c.CREDENTIALS)
		self.assertEqual(credentials.status, c.BLOCKED)
		self.assertIn("Account SID", credentials.detail)
		self.assertNotIn("AC…", credentials.detail)
		self.assertEqual({r["dimension"]: r["status"] for r in report}[c.CREDENTIALS], c.BLOCKED)

	def test_a_malformed_stored_token_is_a_credentials_failure_not_a_crash(self):
		from frappe.utils.password import set_encrypted_password

		set_encrypted_password("Relay Account", self.account.name, "legacy-token…", "access_token")
		fake = TwilioFake()
		with patch("relay.integrations.twilio_capability.requests.get", side_effect=fake):
			service.refresh_capability(self.account.name)
		self.assertEqual(fake.urls, [])
		credentials = self.row(c.CREDENTIALS)
		self.assertEqual(credentials.status, c.BLOCKED)
		self.assertIn("Auth Token", credentials.detail)

	def test_an_offline_sender_refuses_sends(self):
		self.refresh(TwilioFake(sender_status="OFFLINE"))
		self.inbound(self.contact_a)
		with self.assertRaises(PermanentRejection) as raised:
			self.send(PHONE_A, message_body="hi")
		self.assertIn("OFFLINE", str(raised.exception))

	def test_check_health_is_the_capability_report(self):
		from relay.integrations.health import check_account_health

		with patch("relay.integrations.twilio_capability.requests.get", side_effect=TwilioFake()):
			result = check_account_health(self.account.name)
		self.assertEqual(result.status, "OK")
		self.assertIn(c.IDENTITY, [cap["dimension"] for cap in result.capabilities])
		self.assertEqual(frappe.db.count("Relay Account Capability", {"account": self.account.name}), 0)


class TestRefusals(CapabilityTestCase):
	def test_20003_is_credentials_only_when_the_profile_is_approved(self):
		service.record_provider_error(self.account.name, 20003, "denied")
		self.assertEqual(self.row(c.IDENTITY).status, c.BLOCKED)
		self.refresh()
		service.record_provider_error(self.account.name, "20003", "denied")
		self.assertEqual(self.row(c.CREDENTIALS).status, c.BLOCKED)
		self.assertEqual(self.row(c.IDENTITY).profile_type, "individual")  # a refusal keeps the type

	def test_contact_scoped_codes_land_on_the_contact(self):
		service.record_provider_error(self.account.name, 131050, contact=self.contact_a.name)
		self.assertEqual(frappe.db.get_value("Relay Contact", self.contact_a.name, "marketing_opt_out"), 1)
		service.record_provider_error(self.account.name, 63049, contact=self.contact_b.name)
		self.assertTrue(frappe.db.get_value("Relay Contact", self.contact_b.name, "marketing_hold_until"))
		service.record_provider_error(self.account.name, 21610, contact=self.contact_a.name)
		self.assertEqual(frappe.db.get_value("Relay Contact", self.contact_a.name, "is_blocked"), 1)
		self.assertTrue(
			frappe.db.exists(
				"Relay Consent Log",
				{"contact": self.contact_a.name, "source": "Provider", "event_type": "Opt-Out"},
			)
		)

	def test_template_codes_go_through_the_template_status_owner(self):
		service.record_provider_error(self.account.name, 132015, template=self.template.name)
		self.assertEqual(frappe.db.get_value("Relay Template", self.template.name, "status"), "Paused")
		decision = send_policy.can_send(
			self.account.name, self.contact_a.name, "template:UTILITY", template=self.template.name
		)
		self.assertEqual((decision.allowed, decision.code), (False, "132015"))

	def test_sms_and_unknown_codes_record_nothing(self):
		# WhatsApp only (operator ruling 2026-12-07): SMS codes reveal no dimension.
		for code in (30034, 21408, 30941, 99999):
			self.assertFalse(service.record_provider_error(self.account.name, code), code)

	def test_a_queue_refusal_updates_its_dimension(self):
		from relay.queue.outbound_queue import _process_single

		self.inbound(self.contact_a)
		result = self.send(PHONE_A, message_body="hi")
		queued = frappe.get_all("Relay Outbound Queue", filters={"thread": result["thread_id"]}, pluck="name")
		adapter = MagicMock()
		adapter.send.side_effect = PermanentRejection("Twilio rejected the request (63112)", code=63112)
		with patch("relay.queue.outbound_queue.get_adapter", return_value=adapter):
			self.assertEqual(_process_single(queued[0]), "refused")
		self.assertEqual((self.row(c.SENDER).status, self.row(c.SENDER).code), (c.BLOCKED, "63112"))

	def test_a_failed_status_callback_updates_its_dimension(self):
		from relay.integrations.base_adapter import StatusEvent
		from relay.webhooks.handler import _persist_status_event

		self.inbound(self.contact_a)
		result = self.send(PHONE_A, message_body="hi")
		frappe.db.set_value("Relay Message", result["message_id"], "message_id", "SMcapability0001")
		_persist_status_event(
			StatusEvent(
				provider_message_id="SMcapability0001",
				status="Failed",
				error_payload={"code": "63018", "message": "limit"},
			)
		)
		row = self.row(c.MESSAGING_LIMIT)
		self.assertEqual((row.status, row.source, row.code), (c.BLOCKED, c.SOURCE_CALLBACK, "63018"))


class TestCounters(CapabilityTestCase):
	def test_the_rolling_24h_limit_counts_distinct_business_initiated_recipients(self):
		self.refresh(TwilioFake(limit="1 Customers/24hr"))
		first = self.send(PHONE_A, template=self.template.name)
		self.assertEqual(
			frappe.db.get_value("Relay Message", first["message_id"], "outside_service_window"), 1
		)
		with self.assertRaises(PermanentRejection) as raised:
			self.send(PHONE_B, template=self.template.name)
		self.assertIn("63018", str(raised.exception))
		self.send(PHONE_A, template=self.template.name)  # the same recipient is not a new one
		self.inbound(self.contact_b)
		inside = self.send(PHONE_B, template=self.template.name)  # in a window: not business-initiated
		self.assertEqual(
			frappe.db.get_value("Relay Message", inside["message_id"], "outside_service_window"), 0
		)

	def test_the_free_service_tier_needs_a_billing_method_past_its_end(self):
		self.inbound(self.contact_a)
		with patch("relay.compliance.capability.decision.SERVICE_FREE_TIER", 1):
			self.send(PHONE_A, message_body="first")
			with self.assertRaises(PermanentRejection) as raised:
				self.send(PHONE_A, message_body="second")
			self.assertIn("payment method", str(raised.exception))
			frappe.db.set_value("Relay Account", self.account.name, "billing_method_on_file", 1)
			self.send(PHONE_A, message_body="second")

	def test_the_queue_re_asks_before_dispatch(self):
		from relay.queue.outbound_queue import _process_single

		self.inbound(self.contact_a)
		result = self.send(PHONE_A, message_body="hi")
		queued = frappe.get_all("Relay Outbound Queue", filters={"thread": result["thread_id"]}, pluck="name")
		service.apply_observation(self.account.name, c.Observation(c.SENDER, c.BLOCKED, "went offline"))
		adapter = MagicMock()
		with patch("relay.queue.outbound_queue.get_adapter", return_value=adapter):
			self.assertEqual(_process_single(queued[0]), "refused")
		adapter.send.assert_not_called()
		self.assertIn("went offline", frappe.db.get_value("Relay Outbound Queue", queued[0], "error_log"))


class TestApi(CapabilityTestCase):
	def test_can_send_answers_by_identifier_and_for_unknown_recipients(self):
		from relay.api.capability import can_send

		self.inbound(self.contact_a)
		self.assertTrue(
			can_send(self.account.name, "reply", recipient_type="Phone", recipient_value=f"+{PHONE_A}")[
				"allowed"
			]
		)
		stranger = can_send(self.account.name, "reply", recipient_type="Phone", recipient_value="17675559999")
		self.assertEqual((stranger["allowed"], stranger["dimension"]), (False, c.SESSION_WINDOW))
		self.assertTrue(
			can_send(self.account.name, "template:UTILITY", recipient_value="17675559999")["allowed"]
		)
		with self.assertRaises(frappe.ValidationError):
			can_send(self.account.name, "sms", recipient_value=PHONE_A)

	def test_a_user_who_cannot_read_the_account_is_refused(self):
		from relay.api.capability import can_send, get_capability

		user = frappe.get_doc(
			{"doctype": "User", "email": "capability-nobody@example.com", "first_name": "Nobody"}
		)
		user.insert(ignore_permissions=True)
		frappe.set_user(user.name)
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRaises(
			frappe.PermissionError, can_send, self.account.name, "reply", contact=self.contact_a.name
		)
		self.assertRaises(frappe.PermissionError, get_capability, self.account.name)

	def test_get_capability_shows_the_type_for_display(self):
		from relay.api.capability import get_capability

		self.refresh()
		summary = get_capability(self.account.name)
		self.assertEqual((summary["profile_type"], summary["converting"]), ("individual", False))
		self.assertEqual([r["dimension"] for r in summary["capabilities"]], list(c.DIMENSIONS))
		self.assertNotIn("profile_capabilities", summary)


class TestChannelGate(CapabilityTestCase):
	"""WhatsApp only (operator ruling 2026-12-07): a disabled channel refuses."""

	def disable(self, channel="Twilio"):
		frappe.db.set_value("Relay Channel", channel, "enabled", 0)

	def test_can_send_and_send_message_refuse_a_disabled_channel(self):
		self.inbound(self.contact_a)
		self.disable()
		decision = send_policy.can_send(self.account.name, self.contact_a.name, "reply")
		self.assertEqual((decision.allowed, decision.reason), (False, "This channel is not enabled."))
		before = frappe.db.count("Relay Message", {"account": self.account.name})
		with self.assertRaises(PermanentRejection) as raised:
			self.send(PHONE_A, message_body="hi")
		self.assertIn("This channel is not enabled", str(raised.exception))
		self.assertEqual(frappe.db.count("Relay Message", {"account": self.account.name}), before)

	def test_the_queue_refuses_a_channel_disabled_after_queueing(self):
		from relay.queue.outbound_queue import _process_single

		self.inbound(self.contact_a)
		result = self.send(PHONE_A, message_body="hi")
		queued = frappe.get_all("Relay Outbound Queue", filters={"thread": result["thread_id"]}, pluck="name")
		self.disable()
		adapter = MagicMock()
		with patch("relay.queue.outbound_queue.get_adapter", return_value=adapter):
			self.assertEqual(_process_single(queued[0]), "refused")
		adapter.send.assert_not_called()
		self.assertIn(
			"This channel is not enabled", frappe.db.get_value("Relay Outbound Queue", queued[0], "error_log")
		)

	def test_install_seeds_only_twilio_enabled(self):
		from relay.install.install import CHANNELS

		enabled = {ch["channel_name"]: ch["enabled"] for ch in CHANNELS}
		self.assertEqual(enabled, {"Meta Cloud API": 0, "Email": 0, "Twilio": 1})

	def test_the_patch_disables_email_and_meta_and_leaves_twilio(self):
		from relay.patches import disable_non_whatsapp_channels

		for name in ("Email", "Meta Cloud API", "Twilio"):
			if frappe.db.exists("Relay Channel", name):
				frappe.db.set_value("Relay Channel", name, "enabled", 1)
		disable_non_whatsapp_channels.execute()
		disable_non_whatsapp_channels.execute()  # idempotent
		for name in ("Email", "Meta Cloud API"):
			if frappe.db.exists("Relay Channel", name):
				self.assertEqual(frappe.db.get_value("Relay Channel", name, "enabled"), 0, name)
		self.assertEqual(frappe.db.get_value("Relay Channel", "Twilio", "enabled"), 1)


class TestLiveCheckGuards(CapabilityTestCase):
	def test_it_never_sends_in_tests_without_confirm_or_off_the_allow_list(self):
		with patch("relay.relay.doctype.relay_message.relay_message.send_message") as sent:
			self.assertRaises(
				frappe.ValidationError, service.live_whatsapp_check, self.account.name, PHONE_A, "SEND-ONE"
			)
			with patch.dict(frappe.flags, {"in_test": False}):
				self.assertRaises(
					frappe.ValidationError, service.live_whatsapp_check, self.account.name, PHONE_A
				)
				with patch.dict(frappe.local.conf, {"relay_live_check_allowlist": [PHONE_B]}):
					self.assertRaises(
						frappe.ValidationError,
						service.live_whatsapp_check,
						self.account.name,
						PHONE_A,
						"SEND-ONE",
					)
				self.assertRaises(
					frappe.ValidationError,
					service.live_whatsapp_check,
					self.account.name,
					PHONE_A,
					"SEND-ONE",
				)
		sent.assert_not_called()
