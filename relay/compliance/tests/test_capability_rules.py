# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The capability rules as a decision table (#46). Pure: no database.

Provider shapes are Twilio's own OpenAPI (github.com/twilio/twilio-oai,
spec/json: twilio_trusthub_v1.json, twilio_messaging_v2.json,
twilio_content_v1.json) and Meta's phone-number reference; each fixture
says which.
"""

import json
import pathlib
import unittest
from datetime import datetime, timedelta
from typing import ClassVar

from relay.compliance import capability as c

NOW = datetime(2026, 12, 7, 12, 0, 0)
KINDS = ("reply", "media", "template:UTILITY", "template:MARKETING", "template:AUTHENTICATION")
JPEG = c.MediaSpec(mime_type="image/jpeg", size=1024)

DOCTYPE = (
	pathlib.Path(__file__).resolve().parents[2]
	/ "relay"
	/ "doctype"
	/ "relay_account_capability"
	/ "relay_account_capability.json"
)


def snap(provider=c.TWILIO, **kw):
	observations = kw.pop("observations", {})
	return c.Snapshot(provider=provider, observations={o.dimension: o for o in observations}, **kw)


def contact(**kw):
	kw.setdefault("window_open", True)
	return c.ContactState(**kw)


def decide(snapshot, state, kind, **kw):
	media = kw.pop("media", JPEG if kind == "media" else None)
	return c.decide(snapshot, state, kind, NOW, media=media, **kw)


class TestKinds(unittest.TestCase):
	def test_every_documented_kind_parses(self):
		self.assertEqual(c.parse_kind("reply"), ("reply", ""))
		self.assertEqual(c.parse_kind("media"), ("media", ""))
		self.assertEqual(c.parse_kind("template:utility"), ("template", "UTILITY"))

	def test_an_unknown_kind_is_refused_by_name(self):
		for bad in ("", "sms", "template", "template:PROMO"):
			with self.assertRaises(ValueError):
				c.parse_kind(bad)


class TestAccountWideGates(unittest.TestCase):
	"""identity, credentials, sender, quality: a Blocked one refuses every kind."""

	def test_each_blocking_dimension_refuses_every_kind(self):
		for dimension in (c.IDENTITY, c.CREDENTIALS, c.SENDER, c.QUALITY):
			blocked = c.Observation(dimension, c.BLOCKED, f"{dimension} says no")
			for kind in KINDS:
				with self.subTest(dimension=dimension, kind=kind):
					decision = decide(snap(observations=[blocked]), contact(), kind)
					self.assertFalse(decision.allowed)
					self.assertEqual(decision.dimension, dimension)
					self.assertEqual(decision.reason, f"{dimension} says no")

	def test_unknown_and_warning_never_refuse(self):
		for status in (c.UNKNOWN, c.WARNING, c.OK):
			observations = [
				c.Observation(d, status) for d in (c.IDENTITY, c.CREDENTIALS, c.SENDER, c.QUALITY)
			]
			for kind in KINDS:
				with self.subTest(status=status, kind=kind):
					self.assertTrue(decide(snap(observations=observations), contact(), kind).allowed)

	def test_an_expired_refusal_is_no_longer_trusted(self):
		stale = c.Observation(c.QUALITY, c.BLOCKED, "131048", expires_at=NOW - timedelta(minutes=1))
		self.assertTrue(decide(snap(observations=[stale]), contact(), "reply").allowed)
		fresh = c.Observation(c.QUALITY, c.BLOCKED, "131048", expires_at=NOW + timedelta(minutes=1))
		self.assertFalse(decide(snap(observations=[fresh]), contact(), "reply").allowed)

	def test_identity_preempts_twilio_20003(self):
		blocked = c.Observation(c.IDENTITY, c.BLOCKED, "not approved")
		self.assertEqual(decide(snap(observations=[blocked]), contact(), "reply").code, "20003")

	def test_email_ignores_whatsapp_dimensions_but_not_consent(self):
		blocked = c.Observation(c.IDENTITY, c.BLOCKED, "x")
		self.assertTrue(
			decide(snap("Email", observations=[blocked]), contact(window_open=None), "reply").allowed
		)
		self.assertFalse(decide(snap("Email"), contact(blocked=True, window_open=None), "reply").allowed)


class TestContactAndKind(unittest.TestCase):
	def test_opted_out_refuses_every_kind(self):
		for kind in KINDS:
			decision = decide(snap(), contact(blocked=True), kind)
			self.assertEqual((decision.allowed, decision.dimension), (False, c.CONSENT))
			self.assertEqual(decision.reason, c.REASONS["consent.optout"])

	def test_session_messages_need_an_open_window_templates_do_not(self):
		closed = contact(window_open=False, window_detail="the last inbound was 3 days ago")
		for kind in ("reply", "media"):
			decision = decide(snap(), closed, kind)
			self.assertEqual(
				(decision.allowed, decision.dimension, decision.code), (False, c.SESSION_WINDOW, "63016")
			)
			self.assertIn(c.REASONS["wa.outside_24h_window"], decision.reason)
			self.assertIn("3 days ago", decision.reason)
		for kind in ("template:UTILITY", "template:MARKETING", "template:AUTHENTICATION"):
			self.assertTrue(decide(snap(), closed, kind).allowed)
		self.assertEqual(decide(snap(c.META), closed, "reply").code, "131047")

	def test_free_tier_refuses_session_messages_only_without_billing(self):
		spent = dict(service_messages_month=c.SERVICE_FREE_TIER)
		for kind in ("reply", "media"):
			decision = decide(snap(**spent), contact(), kind)
			self.assertEqual((decision.allowed, decision.dimension), (False, c.SERVICE_TIER))
			self.assertTrue(decide(snap(billing_method_on_file=True, **spent), contact(), kind).allowed)
		self.assertTrue(decide(snap(**spent), contact(), "template:UTILITY").allowed)
		self.assertTrue(decide(snap(service_messages_month=999), contact(), "reply").allowed)

	def test_marketing_stop_and_hold_refuse_marketing_only(self):
		for state, code in (
			(contact(marketing_opt_out=True), "131050"),
			(contact(marketing_hold_until=NOW + timedelta(hours=1)), "131049"),
		):
			decision = decide(snap(), state, "template:MARKETING")
			self.assertEqual((decision.allowed, decision.dimension, decision.code), (False, c.CONSENT, code))
			for kind in ("reply", "media", "template:UTILITY", "template:AUTHENTICATION"):
				self.assertTrue(decide(snap(), state, kind).allowed)
		past = contact(marketing_hold_until=NOW - timedelta(seconds=1))
		self.assertTrue(decide(snap(), past, "template:MARKETING").allowed)

	def test_recorded_opt_in_is_required_only_when_the_account_asks_and_only_to_start(self):
		strict = snap(require_recorded_opt_in=True)
		cold = contact(window_open=False)
		decision = decide(strict, cold, "template:UTILITY")
		self.assertEqual((decision.allowed, decision.dimension), (False, c.CONSENT))
		self.assertTrue(
			decide(strict, contact(window_open=False, opt_in_recorded=True), "template:UTILITY").allowed
		)
		self.assertTrue(decide(strict, contact(), "template:UTILITY").allowed)  # inside a window
		self.assertTrue(decide(snap(), cold, "template:UTILITY").allowed)  # account does not ask


class TestMessagingLimit(unittest.TestCase):
	def test_new_recipients_are_refused_at_the_limit_known_ones_are_not(self):
		full = snap(messaging_limit=250, distinct_recipients_24h=250)
		cold = contact(window_open=False)
		decision = decide(full, cold, "template:UTILITY")
		self.assertEqual(
			(decision.allowed, decision.dimension, decision.code), (False, c.MESSAGING_LIMIT, "63018")
		)
		self.assertIn("250", decision.reason)
		self.assertTrue(
			decide(full, contact(window_open=False, counted_in_24h=True), "template:UTILITY").allowed
		)
		self.assertTrue(decide(full, contact(), "template:UTILITY").allowed)  # in-window: not counted
		self.assertTrue(decide(full, contact(), "reply").allowed)
		self.assertTrue(
			decide(snap(messaging_limit=250, distinct_recipients_24h=249), cold, "template:UTILITY").allowed
		)
		self.assertTrue(
			decide(snap(distinct_recipients_24h=10**6), cold, "template:UTILITY").allowed
		)  # unknown

	def test_a_63018_refusal_holds_new_recipients_until_it_expires(self):
		held = c.observation_for_error(63018, NOW)
		self.assertEqual((held.dimension, held.status), (c.MESSAGING_LIMIT, c.BLOCKED))
		self.assertEqual(held.expires_at, NOW + timedelta(hours=1))
		state = contact(window_open=False)
		self.assertFalse(decide(snap(observations=[held]), state, "template:UTILITY").allowed)
		self.assertTrue(decide(snap(observations=[held]), contact(), "reply").allowed)


class TestTemplates(unittest.TestCase):
	def test_template_state_refuses_with_metas_codes(self):
		for status, code in (("Paused", "132015"), ("Disabled", "132016"), ("Pending", ""), ("Rejected", "")):
			decision = decide(
				snap(), contact(), "template:UTILITY", template=c.TemplateState("t1", status, "UTILITY")
			)
			self.assertEqual((decision.allowed, decision.dimension, decision.code), (False, c.TEMPLATE, code))
			self.assertIn("t1", decision.reason)
		approved = c.TemplateState("t1", "Approved", "UTILITY")
		self.assertTrue(decide(snap(), contact(), "template:UTILITY", template=approved).allowed)

	def test_the_templates_own_category_wins(self):
		recategorised = c.TemplateState("t1", "Approved", "MARKETING")
		decision = decide(snap(), contact(marketing_opt_out=True), "template:UTILITY", template=recategorised)
		self.assertEqual(decision.code, "131050")


class TestMedia(unittest.TestCase):
	def test_twilio_limits(self):
		big_image = c.MediaSpec("image/jpeg", 5 * c.MB + 1)
		self.assertFalse(c.check_media(c.TWILIO, big_image).allowed)
		self.assertTrue(c.check_media(c.TWILIO, c.MediaSpec("image/png", 5 * c.MB)).allowed)
		# 16 MB, the lower of Twilio's conflicting 16/20 MB.
		self.assertFalse(c.check_media(c.TWILIO, c.MediaSpec("application/pdf", 16 * c.MB + 1)).allowed)
		self.assertTrue(c.check_media(c.TWILIO, c.MediaSpec("application/pdf", 16 * c.MB)).allowed)
		self.assertFalse(
			c.check_media(c.TWILIO, c.MediaSpec("application/pdf", 100, has_caption=True)).allowed
		)
		self.assertTrue(c.check_media(c.TWILIO, c.MediaSpec("image/jpeg", 100, has_caption=True)).allowed)
		self.assertFalse(c.check_media(c.TWILIO, c.MediaSpec("image/gif", 100)).allowed)
		self.assertFalse(c.check_media(c.TWILIO, c.MediaSpec("", 100)).allowed)

	def test_meta_limits(self):
		self.assertTrue(c.check_media(c.META, c.MediaSpec("application/pdf", 100 * c.MB)).allowed)
		self.assertFalse(c.check_media(c.META, c.MediaSpec("video/mp4", 16 * c.MB + 1)).allowed)

	def test_media_kind_applies_the_limits(self):
		decision = decide(snap(), contact(), "media", media=c.MediaSpec("image/jpeg", 6 * c.MB))
		self.assertEqual((decision.allowed, decision.dimension), (False, c.MEDIA))


class TestErrorCodes(unittest.TestCase):
	EXPECTED: ClassVar[dict] = {
		20003: c.IDENTITY,
		63018: c.MESSAGING_LIMIT,
		63016: c.SESSION_WINDOW,
		131047: c.SESSION_WINDOW,
		63051: c.SENDER,
		63112: c.SENDER,
		132015: c.TEMPLATE,
		132016: c.TEMPLATE,
		21610: c.CONSENT,
		63049: c.CONSENT,
		131050: c.CONSENT,
		131049: c.CONSENT,
		131048: c.QUALITY,
	}

	def test_every_mapped_code_reveals_its_dimension(self):
		for code, dimension in self.EXPECTED.items():
			for spelled in (code, str(code)):
				observation = c.observation_for_error(spelled, NOW, "provider text")
				self.assertEqual(observation.dimension, dimension, code)
				self.assertEqual(observation.code, str(code))
				self.assertEqual(observation.source, c.SOURCE_REFUSAL)
				self.assertNotIn("REASON:", observation.detail)

	def test_an_unmapped_code_reveals_nothing(self):
		self.assertIsNone(c.observation_for_error(30007, NOW))
		# SMS codes are out of scope (WhatsApp only, operator ruling 2026-12-07).
		for sms in (30034, 30023, 30032, 21614, 21408, 30941, 30565):
			self.assertIsNone(c.observation_for_error(sms, NOW), sms)
		self.assertIsNone(c.observation_for_error("not-a-code", NOW))

	def test_20003_is_credentials_when_the_profile_is_approved(self):
		approved = c.Observation(
			c.IDENTITY,
			c.OK,
			provider_value="twilio-approved/individual",
			facts={"profile_status": "twilio-approved"},
		)
		observation = c.observation_for_error(20003, NOW, identity=approved)
		self.assertEqual((observation.dimension, observation.status), (c.CREDENTIALS, c.BLOCKED))
		self.assertEqual(observation.detail, c.REASONS["credentials"])
		reviewing = c.Observation(c.IDENTITY, c.BLOCKED, facts={"profile_status": "in-review"})
		self.assertEqual(c.observation_for_error(20003, NOW, identity=reviewing).dimension, c.IDENTITY)
		self.assertEqual(c.observation_for_error(20003, NOW).dimension, c.IDENTITY)

	def test_a_refusal_derived_identity_is_not_evidence_of_approval(self):
		refusal = c.Observation(
			c.IDENTITY, c.BLOCKED, source=c.SOURCE_REFUSAL, facts={"profile_status": "twilio-approved"}
		)
		self.assertFalse(c.identity_is_approved(refusal))


def profile(status, policy_name, sid="BU1", **kw):
	return c.TrustHubProfile(
		sid=sid, status=status, policy_sid=kw.pop("policy_sid", "RNprimary"), policy_name=policy_name, **kw
	)


INDIVIDUAL_POLICY = "Primary Customer Profile of type Individual"
BUSINESS_POLICY = "Primary Customer Profile of type Business"


class TestIdentity(unittest.TestCase):
	def test_no_profile_is_blocked(self):
		observation = c.identity_observation([])
		self.assertEqual((observation.status, observation.facts["profile_status"]), (c.BLOCKED, "none"))
		self.assertEqual(observation.detail, c.REASONS["profile.none"])

	def test_each_unapproved_status_blocks_with_its_reason(self):
		for status, key in (
			("draft", "profile.draft"),
			("pending-review", "profile.reviewing"),
			("in-review", "profile.reviewing"),
			("twilio-rejected", "profile.rejected"),
		):
			observation = c.identity_observation([profile(status, INDIVIDUAL_POLICY)])
			self.assertEqual(observation.status, c.BLOCKED, status)
			self.assertTrue(observation.detail.startswith(c.REASONS[key]), status)
			self.assertEqual(observation.facts["profile_status"], status)

	def test_approved_individual_is_ok_and_shows_its_type(self):
		observation = c.identity_observation([profile("twilio-approved", INDIVIDUAL_POLICY)])
		self.assertEqual((observation.status, observation.profile_type), (c.OK, c.PROFILE_INDIVIDUAL))
		self.assertEqual(observation.detail, c.REASONS["profile.approved.individual"])
		self.assertEqual(observation.facts["policy_friendly_name"], INDIVIDUAL_POLICY)
		self.assertEqual(observation.facts["policy_sid"], "RNprimary")
		self.assertFalse(observation.facts["converting"])

	def test_business_type_comes_from_the_policy_or_the_business_end_user(self):
		end_user = ("customer_profile_business_information", "authorized_representative_1")
		by_name = profile("twilio-approved", BUSINESS_POLICY)
		by_end_user = profile("twilio-approved", "Primary Customer Profile", end_user_types=end_user)
		vague = profile("twilio-approved", "Primary Customer Profile")
		for business in (by_name, by_end_user):
			observation = c.identity_observation([business])
			self.assertEqual((observation.status, observation.profile_type), (c.OK, c.PROFILE_BUSINESS))
			self.assertEqual(observation.detail, c.REASONS["profile.approved.business"])
		self.assertEqual(c.identity_observation([by_end_user]).facts["end_user_types"], list(end_user))
		self.assertEqual(c.identity_observation([vague]).profile_type, c.PROFILE_UNKNOWN)
		self.assertEqual(c.identity_observation([vague]).status, c.OK)

	def test_converting_individual_keeps_sending_and_is_flagged(self):
		profiles = [
			profile("twilio-approved", INDIVIDUAL_POLICY, sid="BU1", policy_sid="RNind"),
			profile("in-review", BUSINESS_POLICY, sid="BU2", policy_sid="RNbiz"),
		]
		observation = c.identity_observation(profiles)
		self.assertEqual((observation.status, observation.profile_type), (c.OK, c.PROFILE_INDIVIDUAL))
		self.assertTrue(observation.facts["converting"])
		self.assertEqual(observation.detail, c.REASONS["profile.converting"])
		self.assertEqual(observation.facts["profile_sid"], "BU1")
		snapshot = snap(observations=[observation], profile_type=c.PROFILE_INDIVIDUAL)
		self.assertTrue(decide(snapshot, contact(), "reply").allowed)

	def test_published_non_primary_policies_are_never_the_primary(self):
		secondary = profile("twilio-approved", "Secondary Customer Profile", policy_sid="RNsecondary")
		pending = profile("pending-review", INDIVIDUAL_POLICY, sid="BU9")
		observation = c.identity_observation([secondary, pending])
		self.assertEqual(observation.status, c.BLOCKED)
		self.assertEqual(observation.facts["profile_sid"], "BU9")

	def test_identity_blocks_sends_and_approved_identity_does_not(self):
		blocked = c.identity_observation([profile("in-review", INDIVIDUAL_POLICY)])
		decision = decide(snap(observations=[blocked]), contact(), "template:UTILITY")
		self.assertEqual((decision.allowed, decision.dimension), (False, c.IDENTITY))
		self.assertEqual(decision.reason, c.REASONS["profile.reviewing"])
		approved = c.identity_observation([profile("twilio-approved", INDIVIDUAL_POLICY)])
		self.assertTrue(
			decide(snap(observations=[approved], profile_type="individual"), contact(), "reply").allowed
		)


class TestChannelGate(unittest.TestCase):
	"""WhatsApp only (operator ruling 2026-12-07): a disabled channel refuses."""

	def test_a_disabled_channel_refuses_every_kind_first(self):
		for provider in (c.TWILIO, "Email", "Meta Cloud API"):
			for kind in KINDS:
				with self.subTest(provider=provider, kind=kind):
					decision = decide(snap(provider, channel_enabled=False), contact(blocked=True), kind)
					self.assertFalse(decision.allowed)
					self.assertEqual(decision.reason, "This channel is not enabled.")
					self.assertEqual(decision.dimension, c.CHANNEL)

	def test_an_enabled_channel_is_not_refused_for_it(self):
		self.assertTrue(decide(snap(channel_enabled=True), contact(), "reply").allowed)


#: twilio_messaging_v2.json, GET /v2/Channels/Senders response example
#: (fields kept as documented; sender_id and SID placeholders).
SENDER = {
	"sid": "XEaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
	"status": "ONLINE",
	"sender_id": "whatsapp:+17675550000",
	"compliance": None,
	"properties": {"quality_rating": "HIGH", "messaging_limit": "250 Customers/24hr"},
	"offline_reasons": None,
}


class TestProviderState(unittest.TestCase):
	def test_messaging_limit_spellings(self):
		self.assertEqual(c.parse_messaging_limit("250 Customers/24hr"), (True, 250))
		self.assertEqual(c.parse_messaging_limit("10K Customers/24hr"), (True, 10000))
		self.assertEqual(c.parse_messaging_limit("TIER_2K"), (True, 2000))
		self.assertEqual(c.parse_messaging_limit("TIER_UNLIMITED"), (True, None))
		self.assertEqual(c.parse_messaging_limit(""), (False, None))
		self.assertEqual(c.parse_messaging_limit("whatever"), (False, None))

	def test_sender_online_at_250_records_the_raw_facts(self):
		sender, limit, quality = c.twilio_sender_observations([SENDER], "whatsapp:+17675550000")
		self.assertEqual((sender.status, limit.status, quality.status), (c.OK, c.WARNING, c.OK))
		self.assertEqual(limit.provider_value, "250 Customers/24hr")
		self.assertEqual(limit.detail, c.REASONS["wa.meta.unverified"].format(limit=250))
		self.assertEqual(sender.facts["messaging_limit"], "250 Customers/24hr")
		self.assertEqual(sender.facts["quality_rating"], "HIGH")

	def test_sender_not_online_and_missing_block(self):
		offline = {**SENDER, "status": "OFFLINE", "offline_reasons": [{"code": 63051, "message": "locked"}]}
		sender = c.twilio_sender_observations([offline], "whatsapp:+17675550000")[0]
		self.assertEqual(sender.status, c.BLOCKED)
		self.assertIn("63051", sender.detail)
		missing = c.twilio_sender_observations([SENDER], "whatsapp:+17675559999")[0]
		self.assertEqual((missing.status, missing.provider_value), (c.BLOCKED, "missing"))

	def test_declined_display_name_caps_the_limit_at_250(self):
		declined = {
			**SENDER,
			"pending_display_name_status": "DECLINED",
			"properties": {"quality_rating": "HIGH", "messaging_limit": "10K Customers/24hr"},
		}
		sender, limit, _quality = c.twilio_sender_observations([declined], "whatsapp:+17675550000")
		self.assertEqual((sender.status, sender.detail), (c.WARNING, c.REASONS["wa.displayname.rejected"]))
		self.assertEqual(c.parse_messaging_limit(limit.provider_value), (True, 250))

	def test_meta_phone_node(self):
		node = {
			"status": "CONNECTED",
			"quality_rating": "YELLOW",
			"name_status": "APPROVED",
			"whatsapp_business_manager_messaging_limit": "TIER_2K",
			"throughput": {"level": "STANDARD"},
		}
		by = {o.dimension: o for o in c.meta_phone_observations(node)}
		self.assertEqual(by[c.SENDER].status, c.OK)
		self.assertEqual(by[c.QUALITY].status, c.WARNING)
		self.assertEqual(c.parse_messaging_limit(by[c.MESSAGING_LIMIT].provider_value), (True, 2000))
		self.assertEqual(by[c.THROUGHPUT].provider_value, "STANDARD")
		restricted = {o.dimension: o for o in c.meta_phone_observations({"status": "RESTRICTED"})}
		self.assertEqual(restricted[c.SENDER].status, c.BLOCKED)

	def test_template_summary(self):
		contents = [
			{
				"sid": "HX1",
				"approval_requests": {"name": "ready", "status": "approved", "category": "UTILITY"},
			},
			{
				"sid": "HX2",
				"approval_requests": {"name": "refill", "status": "paused", "category": "UTILITY"},
			},
			{"sid": "HX3", "approval_requests": {"name": "other", "status": "rejected"}},
		]
		self.assertEqual(c.twilio_template_observation(contents, {"HX1"}).status, c.OK)
		observation = c.twilio_template_observation(contents, {"HX1", "HX2"})
		self.assertEqual(observation.status, c.WARNING)
		self.assertIn("refill: paused", observation.detail)
		self.assertEqual(c.twilio_template_observation([], None).status, c.UNKNOWN)


class TestTemplateDimensionFromRelaysOwnTemplates(unittest.TestCase):
	"""#47: the per-template approval status relay polls feeds the template dimension."""

	@staticmethod
	def row(name, status, category="UTILITY", requested=""):
		return {"name": name, "status": status, "category": category, "requested_category": requested}

	def test_no_submitted_template_reads_as_none_found(self):
		self.assertEqual(c.relay_template_observation([]).status, c.UNKNOWN)
		self.assertEqual(c.relay_template_observation([]).detail, "No WhatsApp templates found")

	def test_one_approved_template_is_ok_and_not_none_found(self):
		observation = c.relay_template_observation(
			[self.row("prescription_receipt-en", "Approved"), self.row("refill_reminder-en", "Pending")]
		)
		self.assertEqual(observation.status, c.OK)
		self.assertNotIn("No WhatsApp templates found", observation.detail)
		self.assertIn("1 Approved", observation.detail)
		self.assertIn("1 Pending", observation.detail)

	def test_only_pending_templates_is_a_warning(self):
		observation = c.relay_template_observation([self.row("a-en", "Pending")])
		self.assertEqual(observation.status, c.WARNING)
		self.assertIn("None approved yet", observation.detail)

	def test_a_paused_rejected_or_disabled_template_is_named(self):
		for status in ("Paused", "Rejected", "Disabled"):
			observation = c.relay_template_observation(
				[self.row("a-en", "Approved"), self.row("b-en", status)]
			)
			self.assertEqual(observation.status, c.WARNING, status)
			self.assertIn(f"b-en: {status}", observation.detail)

	def test_a_recategorised_template_is_shown(self):
		observation = c.relay_template_observation(
			[self.row("refill_reminder-en", "Approved", category="MARKETING", requested="UTILITY")]
		)
		self.assertEqual(observation.status, c.WARNING)
		self.assertIn("refill_reminder-en", observation.detail)
		self.assertIn("UTILITY -> MARKETING", observation.detail)
		self.assertEqual(observation.facts["recategorised"], ["refill_reminder-en"])

	def test_the_provider_list_wins_unless_it_found_nothing_or_relay_saw_a_recategorisation(self):
		provider_none = c.twilio_template_observation([], None)
		provider_ok = c.Observation(c.TEMPLATE, c.OK, "1 approved")
		local_ok = c.relay_template_observation([self.row("a-en", "Approved")])
		recategorised = c.relay_template_observation(
			[self.row("a-en", "Approved", category="MARKETING", requested="UTILITY")]
		)
		self.assertIs(c.combine_template_observations(provider_none, local_ok), local_ok)
		self.assertIs(c.combine_template_observations(provider_ok, local_ok), provider_ok)
		self.assertIs(c.combine_template_observations(provider_ok, recategorised), recategorised)
		empty = c.relay_template_observation([])
		self.assertIs(c.combine_template_observations(provider_none, empty), provider_none)


class TestReportAndDoctype(unittest.TestCase):
	def test_the_doctype_select_lists_exactly_the_dimensions(self):
		fields = {f["fieldname"]: f for f in json.loads(DOCTYPE.read_text())["fields"]}
		self.assertEqual(tuple(fields["dimension"]["options"].split("\n")), c.DIMENSIONS)
		self.assertEqual(tuple(fields["status"]["options"].split("\n")), c.STATUSES)
		self.assertEqual(tuple(fields["source"]["options"].split("\n")), c.SOURCES)
		self.assertEqual(tuple(fields["profile_type"]["options"].split("\n")[1:]), c.PROFILE_TYPES)

	def test_summarize(self):
		self.assertEqual(c.summarize([c.Observation(c.SENDER, c.OK)])[0], "OK")
		self.assertEqual(
			c.summarize([c.Observation(c.SENDER, c.OK), c.Observation(c.IDENTITY, c.BLOCKED, "x")])[0],
			"Failed",
		)
		self.assertEqual(c.summarize([c.Observation(c.SENDER, c.UNKNOWN)])[0], "Unknown")
		self.assertEqual(c.summarize([])[0], "Unknown")


class TestInteractiveKind(unittest.TestCase):
	"""#58: an in-session list or quick-reply is its own kind, not a template."""

	def test_interactive_parses_as_its_own_kind(self):
		self.assertEqual(c.parse_kind("interactive"), (c.KIND_INTERACTIVE, ""))

	def test_interactive_goes_only_inside_the_window(self):
		self.assertTrue(decide(snap(), contact(window_open=True), "interactive").allowed)
		for state in (
			contact(window_open=False, window_detail="the last inbound was 3 days ago"),
			contact(window_open=None),
		):
			decision = decide(snap(), state, "interactive")
			self.assertEqual(
				(decision.allowed, decision.dimension, decision.code), (False, c.SESSION_WINDOW, "63016")
			)
			self.assertIn(c.REASONS["wa.interactive_outside_24h_window"], decision.reason)
		closed = decide(snap(), contact(window_open=False, window_detail="3 days ago"), "interactive")
		self.assertIn("3 days ago", closed.reason)

	def test_interactive_never_asks_for_template_approval(self):
		for status in ("Draft", "Pending", "Rejected", ""):
			template = c.TemplateState(name="session_list", status=status)
			self.assertTrue(decide(snap(), contact(), "interactive", template=template).allowed, status)

	def test_template_semantics_are_unchanged(self):
		draft = c.TemplateState(name="t", status="Draft", category="UTILITY")
		decision = decide(snap(), contact(), "template:UTILITY", template=draft)
		self.assertEqual((decision.allowed, decision.dimension), (False, c.TEMPLATE))

	def test_interactive_is_a_service_message_and_spends_the_free_tier(self):
		spent = snap(service_messages_month=c.SERVICE_FREE_TIER)
		self.assertEqual(decide(spent, contact(), "interactive").dimension, c.SERVICE_TIER)
		self.assertTrue(
			decide(
				snap(billing_method_on_file=True, service_messages_month=c.SERVICE_FREE_TIER),
				contact(),
				"interactive",
			).allowed
		)

	def test_account_gates_and_consent_still_refuse_interactive(self):
		blocked = c.Observation(c.IDENTITY, c.BLOCKED, "not approved")
		self.assertEqual(decide(snap(observations=[blocked]), contact(), "interactive").dimension, c.IDENTITY)
		self.assertEqual(decide(snap(), contact(blocked=True), "interactive").dimension, c.CONSENT)

	def test_interactive_is_refused_where_there_is_no_whatsapp(self):
		decision = decide(snap("Email"), contact(window_open=None), "interactive")
		self.assertFalse(decision.allowed)
		self.assertEqual(decision.reason, c.REASONS["interactive.unsupported"])
