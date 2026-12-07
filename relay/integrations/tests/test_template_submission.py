# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Creating WhatsApp templates through Twilio's Content API, and following them (#47).

No test here reaches Twilio or Meta: `requests.get` and `requests.post` are
patched in every test to raise unless a test supplies its own answer.
"""

import json
from unittest.mock import patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from relay.api import templates as templates_api
from relay.compliance import capability as rules
from relay.compliance import whatsapp_template as wt
from relay.install import whatsapp_templates as seed
from relay.integrations import template_status, template_submission, twilio_adapter, twilio_content

CHANNEL = "Template Submission Twilio Channel"
META_CHANNEL = "Template Submission Meta Channel"
ACCOUNT_SID = "AC" + "0" * 32
SID = "HX" + "c" * 32
STORE = "https://shop.example-pharmacy.com"

#: The wording the operator approved on Seityl/relay#47 (2026-12-07), verbatim.
APPROVED_BODIES = {
	"prescription_receipt": "Hi {{1}}, payment for prescription {{2}} has been received. Amount paid: {{3}}. Thank you.",
	"refill_reminder": "Hi {{1}}, a refill for prescription {{2}} is due on {{3}}. Reply REFILL if you would like us to prepare it.",
	"payment_request": "Hi {{1}}, prescription {{2}} is ready for payment. Please use the button below to pay securely.",
	"delivery_update": "Hi {{1}}, an update on prescription {{2}}: {{3}}. Reply to this message if you have any questions.",
	"prescription_not_filled": "Hi {{1}}, we were unable to fill prescription {{2}}. Please contact the pharmacy and we will help you with the next steps.",
	"prescription_ready": "Hi {{1}}, prescription {{2}} is ready for collection at {{3}}. Reply to this message if you have any questions.",
}  # fmt: skip

_NAME = ("customer_name", "Ann")
_RX = ("prescription", "RX-2026-00012")

#: The six definitions rxflow ships (they lived in relay until #52), as test
#: data for relay's generic draft seeder: real, operator-approved wording.
DEFINITIONS = [
	{
		"template_name": "prescription_receipt",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["prescription_receipt"],
		"parameters": seed.params(_NAME, _RX, ("amount_paid", "EC$45.00")),
	},
	{
		"template_name": "refill_reminder",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["refill_reminder"],
		"parameters": seed.params(_NAME, _RX, ("due_date", "14 December 2026")),
	},
	{
		"template_name": "payment_request",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["payment_request"],
		"parameters": seed.params(
			_NAME, _RX, ("payment_path", "checkout/order-pay/1234/?pay_for_order=true&key=wc_order_abc123")
		),
		"buttons": [
			{
				"button_label": "Pay now",
				"button_type": "Visit Website",
				"url_type": "Dynamic",
				"website_url": wt.PLACEHOLDER_URL_BASE + "/{{3}}",
			}
		],
	},
	{
		"template_name": "delivery_update",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["delivery_update"],
		"parameters": seed.params(_NAME, _RX, ("update", "it is on its way")),
	},
	{
		"template_name": "prescription_not_filled",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["prescription_not_filled"],
		"parameters": seed.params(_NAME, _RX),
	},
	{
		"template_name": "prescription_ready",
		"category": "UTILITY",
		"body_text": APPROVED_BODIES["prescription_ready"],
		"parameters": seed.params(_NAME, _RX, ("location", "Roseau Branch")),
	},
]

#: T6 as first worded; refused because it ends on a variable (operator re-ruled it).
OLD_T6_BODY = "Hi {{1}}, prescription {{2}} is ready for collection at {{3}}."


class _Response:
	def __init__(self, status_code=200, payload=None):
		self.status_code = status_code
		self._payload = payload or {}
		self.text = json.dumps(self._payload)

	def json(self):
		return self._payload

	def raise_for_status(self):
		if self.status_code >= 400:
			raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


def _created(sid=SID):
	"""Twilio's documented create response (content-api-resources)."""
	return {
		"sid": sid,
		"account_sid": ACCOUNT_SID,
		"links": {
			"approval_create": f"https://content.twilio.com/v1/Content/{sid}/ApprovalRequests/whatsapp",
			"approval_fetch": f"https://content.twilio.com/v1/Content/{sid}/ApprovalRequests",
		},
	}


def _approval_created(name, status="received", category="UTILITY"):
	"""Twilio's documented approval-request response (content-api-resources)."""
	return {
		"category": category,
		"status": status,
		"rejection_reason": "",
		"name": name,
		"content_type": "twilio/text",
	}


def _no_network(*args, **kwargs):
	raise AssertionError(f"a test reached for the network: {args} {kwargs}")


class _Base(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for channel, provider in ((CHANNEL, "Twilio"), (META_CHANNEL, "Meta Cloud API")):
			if not frappe.db.exists("Relay Channel", channel):
				frappe.get_doc(
					{"doctype": "Relay Channel", "channel_name": channel, "provider": provider, "enabled": 1}
				).insert(ignore_permissions=True)
		if not frappe.db.exists("Relay Account", "Template Submission Twilio Account"):
			account = frappe.get_doc(
				{
					"doctype": "Relay Account",
					"account_name": "Template Submission Twilio Account",
					"status": "Active",
					"channel": CHANNEL,
					"identifier_value": "15550003333",
					"credentials": json.dumps({"account_sid": ACCOUNT_SID}),
				}
			)
			account.access_token = "0" * 32
			account.insert(ignore_permissions=True)
		cls.account = "Template Submission Twilio Account"

	def setUp(self):
		frappe.db.savepoint("template_submission")
		self.addCleanup(frappe.db.rollback, save_point="template_submission")
		for method in ("get", "post"):
			patcher = patch.object(requests, method, side_effect=_no_network)
			self.addCleanup(patcher.stop)
			patcher.start()

	def _template(self, name=None, body="Hi {{1}}, prescription {{2}} is ready. Thank you.", **kw):
		doc = {
			"doctype": "Relay Template",
			"template_name": name or f"tsub_{frappe.generate_hash(length=8).lower()}",
			"language_code": "en",
			"category": "UTILITY",
			"status": "Draft",
			"channel": CHANNEL,
			"body_text": body,
			"parameters": [
				{"parameter_name": "customer_name", "parameter_index": 1, "sample_value": "Ann"},
				{"parameter_name": "prescription", "parameter_index": 2, "sample_value": "RX-2026-00012"},
			],
		}
		doc.update(kw)
		return frappe.get_doc(doc).insert(ignore_permissions=True)

	def _twilio(self, responses):
		"""Answer POSTs by URL suffix; record what was sent."""
		sent = []

		def post(url, **kwargs):
			sent.append((url, kwargs))
			for suffix, response in responses.items():
				if url.endswith(suffix):
					return response
			raise AssertionError(f"relay posted somewhere unexpected: {url}")

		return sent, patch.object(twilio_content.requests, "post", side_effect=post)


class TestSubmittingATemplate(_Base):
	def test_a_text_template_is_created_then_submitted_and_its_sid_and_status_are_stored(self):
		doc = self._template()
		sent, fake = self._twilio(
			{
				"/v1/Content": _Response(201, _created()),
				f"/v1/Content/{SID}/ApprovalRequests/whatsapp": _Response(
					201, _approval_created(doc.template_name)
				),
			}
		)
		with fake:
			result = template_submission.submit_template(doc.name)

		self.assertEqual([url for url, _ in sent], [
			"https://content.twilio.com/v1/Content",
			f"https://content.twilio.com/v1/Content/{SID}/ApprovalRequests/whatsapp",
		])  # fmt: skip
		create, approve = sent[0][1], sent[1][1]
		self.assertEqual(create["auth"], (ACCOUNT_SID, "0" * 32))
		self.assertEqual(
			create["json"],
			{
				"friendly_name": doc.template_name,
				"language": "en",
				"variables": {"1": "Ann", "2": "RX-2026-00012"},
				"types": {"twilio/text": {"body": "Hi {{1}}, prescription {{2}} is ready. Thank you."}},
			},
		)
		self.assertEqual(approve["json"], {"name": doc.template_name, "category": "UTILITY"})

		stored = frappe.db.get_value(
			"Relay Template",
			doc.name,
			["provider_template_id", "status", "actual_name", "channel_config"],
			as_dict=True,
		)
		self.assertEqual(stored.provider_template_id, SID)
		self.assertEqual(stored.status, "Pending")  # Twilio "received" -> Pending
		self.assertEqual(stored.actual_name, doc.template_name)
		self.assertEqual(json.loads(stored.channel_config)["requested_category"], "UTILITY")
		self.assertTrue(result["submitted"])
		self.assertEqual(result["provider_template_id"], SID)

	def test_a_url_button_ending_in_a_variable_makes_a_call_to_action(self):
		doc = self._template(
			body="Hi {{1}}, prescription {{2}} is ready for payment. Please use the button below to pay securely.",
			parameters=[
				{"parameter_name": "customer_name", "parameter_index": 1, "sample_value": "Ann"},
				{"parameter_name": "prescription", "parameter_index": 2, "sample_value": "RX-1"},
				{"parameter_name": "payment_path", "parameter_index": 3, "sample_value": "order-pay/12"},
			],
			buttons=[
				{
					"button_label": "Pay now",
					"button_type": "Visit Website",
					"url_type": "Dynamic",
					"website_url": f"{STORE}/{{{{3}}}}",
				}
			],
		)
		payload = template_submission.preview(doc.name)["content"]

		self.assertEqual(
			payload["types"]["twilio/call-to-action"]["actions"],
			[{"type": "URL", "title": "Pay now", "url": f"{STORE}/{{{{3}}}}"}],
		)
		self.assertEqual(payload["variables"]["3"], "order-pay/12")

	def test_a_template_that_breaks_a_rule_is_refused_before_any_call(self):
		doc = self._template(body="{{1}}, prescription {{2}}")
		with patch.object(twilio_content.requests, "post") as post:
			with self.assertRaises(frappe.ValidationError) as caught:
				template_submission.submit_template(doc.name)
		post.assert_not_called()
		self.assertIn("starts with a variable", str(caught.exception))
		self.assertIn("ends with a variable", str(caught.exception))
		self.assertEqual(frappe.db.get_value("Relay Template", doc.name, "status"), "Draft")

	def test_the_placeholder_store_domain_is_refused_before_any_call(self):
		doc = self._template(
			body="Hi {{1}}, prescription {{2}} is ready for payment. Please use the button below to pay securely.",
			parameters=[
				{"parameter_name": "a", "parameter_index": 1, "sample_value": "Ann"},
				{"parameter_name": "b", "parameter_index": 2, "sample_value": "RX-1"},
				{"parameter_name": "c", "parameter_index": 3, "sample_value": "order-pay/12"},
			],
			buttons=[
				{
					"button_label": "Pay now",
					"button_type": "Visit Website",
					"url_type": "Dynamic",
					"website_url": f"{wt.PLACEHOLDER_URL_BASE}/{{{{3}}}}",
				}
			],
		)
		with patch.object(twilio_content.requests, "post") as post:
			with self.assertRaises(frappe.ValidationError) as caught:
				template_submission.submit_template(doc.name)
		post.assert_not_called()
		self.assertIn("placeholder store domain", str(caught.exception))

	def test_a_template_already_submitted_is_not_submitted_again(self):
		doc = self._template(status="Pending", provider_template_id=SID)
		with patch.object(twilio_content.requests, "post") as post:
			with self.assertRaises(frappe.ValidationError) as caught:
				template_submission.submit_template(doc.name)
		post.assert_not_called()
		self.assertIn("Pending", str(caught.exception))

	def test_a_template_on_a_meta_channel_is_refused(self):
		doc = self._template(channel=META_CHANNEL)
		with self.assertRaises(frappe.ValidationError) as caught:
			template_submission.submit_template(doc.name)
		self.assertIn("Twilio", str(caught.exception))

	def test_a_refused_approval_request_keeps_the_created_sid_so_a_retry_does_not_duplicate(self):
		doc = self._template()
		sent, fake = self._twilio(
			{
				"/v1/Content": _Response(201, _created()),
				f"/v1/Content/{SID}/ApprovalRequests/whatsapp": _Response(
					400, {"code": 20001, "message": "Invalid name"}
				),
			}
		)
		with fake, patch("frappe.log_error"):
			result = template_submission.submit_template(doc.name)

		self.assertFalse(result["submitted"])
		self.assertIn("Invalid name", result["error"])
		self.assertEqual(frappe.db.get_value("Relay Template", doc.name, "provider_template_id"), SID)
		self.assertEqual(frappe.db.get_value("Relay Template", doc.name, "status"), "Draft")

		# The retry asks for approval only: the content already exists.
		sent, fake = self._twilio(
			{
				f"/v1/Content/{SID}/ApprovalRequests/whatsapp": _Response(
					201, _approval_created(doc.template_name)
				)
			}
		)
		with fake:
			result = template_submission.submit_template(doc.name)
		self.assertEqual(len(sent), 1)
		self.assertTrue(result["submitted"])
		self.assertEqual(frappe.db.get_value("Relay Template", doc.name, "status"), "Pending")

	def test_a_refused_create_is_reported_and_stores_nothing(self):
		doc = self._template()
		_, fake = self._twilio({"/v1/Content": _Response(400, {"code": 20001, "message": "bad types"})})
		with fake, patch("frappe.log_error"):
			with self.assertRaises(frappe.ValidationError) as caught:
				template_submission.submit_template(doc.name)
		self.assertIn("bad types", str(caught.exception))
		self.assertFalse(frappe.db.get_value("Relay Template", doc.name, "provider_template_id"))


class TestSyncingTemplates(_Base):
	def _approval(self, sid, status, category="UTILITY"):
		return _Response(
			200,
			{
				"sid": sid,
				"account_sid": ACCOUNT_SID,
				"whatsapp": {
					"type": "whatsapp",
					"name": "x",
					"category": category,
					"content_type": "twilio/text",
					"status": status,
					"rejection_reason": "",
					"allow_category_change": True,
				},
			},
		)

	def test_sync_moves_status_and_category_and_feeds_the_capability_template_dimension(self):
		approved = self._template(
			status="Pending", provider_template_id=SID, channel_config={"requested_category": "UTILITY"}
		)
		with patch.object(twilio_adapter.requests, "get", return_value=self._approval(SID, "approved")):
			result = template_status.sync_account_templates(self.account)

		self.assertEqual(frappe.db.get_value("Relay Template", approved.name, "status"), "Approved")
		self.assertIn(approved.name, result["changed"])
		row = frappe.db.get_value(
			"Relay Account Capability",
			{"account": self.account, "dimension": rules.TEMPLATE},
			["status", "detail"],
			as_dict=True,
		)
		self.assertEqual(row.status, rules.OK)
		self.assertNotIn("No WhatsApp templates found", row.detail)
		self.assertIn("1 Approved", row.detail)

	def test_a_recategorisation_by_whatsapp_is_stored_and_shown(self):
		moved = self._template(
			status="Pending", provider_template_id=SID, channel_config={"requested_category": "UTILITY"}
		)
		with patch.object(
			twilio_adapter.requests,
			"get",
			return_value=self._approval(SID, "approved", category="MARKETING"),
		):
			template_status.sync_account_templates(self.account)

		stored = frappe.db.get_value("Relay Template", moved.name, ["status", "category"], as_dict=True)
		self.assertEqual((stored.status, stored.category), ("Approved", "MARKETING"))
		detail = frappe.db.get_value(
			"Relay Account Capability", {"account": self.account, "dimension": rules.TEMPLATE}, "detail"
		)
		self.assertIn(f"{moved.name} UTILITY -> MARKETING", detail)

	def test_one_template_that_cannot_be_read_does_not_stop_the_others(self):
		broken = self._template(status="Pending", provider_template_id="HX" + "d" * 32)
		fine = self._template(status="Pending", provider_template_id=SID)

		def get(url, **kwargs):
			if SID in url:
				return self._approval(SID, "approved")
			return _Response(404, {"code": 20404, "message": "not found"})

		with patch.object(twilio_adapter.requests, "get", side_effect=get), patch("frappe.log_error"):
			result = template_status.sync_account_templates(self.account)

		self.assertEqual(frappe.db.get_value("Relay Template", fine.name, "status"), "Approved")
		self.assertEqual(frappe.db.get_value("Relay Template", broken.name, "status"), "Pending")
		self.assertTrue(any(broken.name in e for e in result["errors"]))


class TestEndpoints(_Base):
	def test_submit_and_sync_are_post_only(self):
		for fn in (templates_api.submit, templates_api.sync):
			self.assertEqual(
				list(frappe.allowed_http_methods_for_whitelisted_func[fn]), ["POST"], fn.__name__
			)

	def test_submit_refuses_a_user_who_cannot_write_the_template(self):
		doc = self._template()
		with (
			patch.object(frappe, "has_permission", return_value=False),
			patch.object(template_submission, "submit_template") as service,
		):
			with self.assertRaises(frappe.PermissionError):
				templates_api.submit(doc.name)
		service.assert_not_called()

	def test_sync_refuses_a_user_who_cannot_write_the_account(self):
		with (
			patch.object(frappe, "has_permission", return_value=False),
			patch.object(template_status, "sync_account_templates") as service,
		):
			with self.assertRaises(frappe.PermissionError):
				templates_api.sync(self.account)
		service.assert_not_called()

	def test_submit_calls_the_service_for_a_permitted_user(self):
		doc = self._template()
		with patch.object(
			template_submission, "submit_template", return_value={"submitted": True}
		) as service:
			self.assertEqual(templates_api.submit(doc.name), {"submitted": True})
		service.assert_called_once_with(doc.name)


class TestTheSixApprovedTemplates(_Base):
	def test_the_seeder_holds_no_definitions_of_its_own(self):
		"""#52: the definitions are the consuming app's; relay seeds what it is given."""
		self.assertFalse(hasattr(seed, "APPROVED"))
		self.assertFalse(hasattr(seed, "create_approved_drafts"))
		self.assertEqual(
			seed.create_drafts([], channel=CHANNEL), {"created": [], "updated": [], "existing": []}
		)

	def test_the_seed_creates_six_drafts_without_calling_anyone_and_twice_is_harmless(self):
		for name in APPROVED_BODIES:
			if frappe.db.exists("Relay Template", f"{name}-en"):
				frappe.delete_doc("Relay Template", f"{name}-en", force=True, ignore_permissions=True)

		first = seed.create_drafts(DEFINITIONS, channel=CHANNEL)
		second = seed.create_drafts(DEFINITIONS, channel=CHANNEL)

		self.assertEqual(sorted(first["created"]), sorted(f"{n}-en" for n in APPROVED_BODIES))
		self.assertEqual(second["created"], [])
		for name, body in APPROVED_BODIES.items():
			doc = frappe.get_doc("Relay Template", f"{name}-en")
			self.assertEqual(doc.status, "Draft")
			self.assertEqual(doc.body_text, body)
			self.assertFalse(doc.provider_template_id)
			self.assertTrue(all(p.sample_value for p in doc.parameters), name)

	def test_each_approved_template_is_checked_against_the_rules(self):
		seed.create_drafts(DEFINITIONS, channel=CHANNEL)
		found = {name: template_submission.problems_for(f"{name}-en") for name in APPROVED_BODIES}

		for name in (
			"prescription_receipt",
			"refill_reminder",
			"delivery_update",
			"prescription_not_filled",
			"prescription_ready",
		):
			self.assertEqual(found[name], [], name)
		# Its URL button is seeded on the placeholder domain: nothing else is wrong.
		self.assertTrue(found["payment_request"], "payment_request")
		self.assertTrue(all("placeholder" in p for p in found["payment_request"]), found["payment_request"])

	def test_a_body_ending_in_a_variable_and_a_full_stop_is_still_refused(self):
		# T6 as first worded: Twilio says Meta treats "{{n}}." as ending on a
		# variable (using-variables-with-content-api).
		doc = self._template(
			body=OLD_T6_BODY,
			parameters=[
				{"parameter_name": "a", "parameter_index": 1, "sample_value": "Ann"},
				{"parameter_name": "b", "parameter_index": 2, "sample_value": "RX-1"},
				{"parameter_name": "c", "parameter_index": 3, "sample_value": "Roseau Branch"},
			],
		)
		found = template_submission.problems_for(doc.name)
		self.assertEqual(len(found), 1, found)
		self.assertIn("ends with a variable", found[0])

	def _seeded_with_old_t6(self, status, provider_template_id=None):
		name = "prescription_ready-en"
		if frappe.db.exists("Relay Template", name):
			frappe.delete_doc("Relay Template", name, force=True, ignore_permissions=True)
		seed.create_drafts(DEFINITIONS, channel=CHANNEL)
		frappe.db.set_value(
			"Relay Template",
			name,
			{"body_text": OLD_T6_BODY, "status": status, "provider_template_id": provider_template_id},
		)
		return name

	def test_the_seed_brings_a_draft_up_to_the_approved_wording(self):
		name = self._seeded_with_old_t6("Draft")

		result = seed.create_drafts(DEFINITIONS, channel=CHANNEL)

		self.assertIn(name, result["updated"])
		stored = frappe.db.get_value("Relay Template", name, ["body_text", "status"], as_dict=True)
		self.assertEqual(stored.body_text, APPROVED_BODIES["prescription_ready"])
		self.assertEqual(stored.status, "Draft")

	def test_the_seed_never_touches_a_submitted_template(self):
		for status in ("Pending", "Approved", "Rejected", "Paused", "Disabled"):
			name = self._seeded_with_old_t6(status, SID)
			modified = frappe.db.get_value("Relay Template", name, "modified")

			result = seed.create_drafts(DEFINITIONS, channel=CHANNEL)

			self.assertNotIn(name, result["updated"], status)
			self.assertIn(name, result["existing"], status)
			stored = frappe.db.get_value(
				"Relay Template", name, ["body_text", "status", "modified"], as_dict=True
			)
			self.assertEqual(
				(stored.body_text, stored.status, stored.modified), (OLD_T6_BODY, status, modified), status
			)

	def test_a_draft_already_submitted_to_twilio_is_not_rewritten(self):
		# Content cannot be edited at Twilio once it exists; a Draft holding a
		# ContentSid (approval refused after create) keeps its wording.
		name = self._seeded_with_old_t6("Draft", SID)

		result = seed.create_drafts(DEFINITIONS, channel=CHANNEL)

		self.assertNotIn(name, result["updated"])
		self.assertEqual(frappe.db.get_value("Relay Template", name, "body_text"), OLD_T6_BODY)
