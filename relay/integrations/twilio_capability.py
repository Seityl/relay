# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""What Twilio's read APIs say a Relay Account can do (#46).

Split from twilio_adapter.py so the adapter stays a transport; every call
here is a GET. The adapter's `fetch_capabilities` is the only caller.
"""

import json

import frappe
import requests

from relay.compliance import capability as rules
from relay.compliance.capability.credentials import ACCEPTED as CREDENTIALS_ACCEPTED
from relay.compliance.capability.credentials import twilio_credential_problems
from relay.integrations.twilio_adapter import _error_body

#: Read-only endpoints for the capability model (#46). Shapes are Twilio's own
#: OpenAPI (github.com/twilio/twilio-oai, spec/json): twilio_trusthub_v1.json
#: (`results[]` of customer_profile: sid, policy_sid, friendly_name, status,
#: errors, valid_until), twilio_messaging_v2.json (`senders[]`: sender_id,
#: status, properties.quality_rating/messaging_limit, offline_reasons,
#: pending_display_name_status) and twilio_content_v2.json (`contents[]` with
#: approval_requests {name, category, status, rejection_reason}). Every list
#: pages by `meta.next_page_url`.
TRUST_HUB_PROFILES = "https://trusthub.twilio.com/v1/CustomerProfiles"
TRUST_HUB_POLICY = "https://trusthub.twilio.com/v1/Policies/{sid}"
TRUST_HUB_ASSIGNMENTS = "https://trusthub.twilio.com/v1/CustomerProfiles/{sid}/EntityAssignments"
TRUST_HUB_END_USER = "https://trusthub.twilio.com/v1/EndUsers/{sid}"
SENDERS_V2 = "https://messaging.twilio.com/v2/Channels/Senders"
CONTENT_AND_APPROVALS = "https://content.twilio.com/v2/ContentAndApprovals"
#: Never follow more pages than this; an account with more is reported partially.
MAX_PAGES = 20


class TwilioCapabilityReader:
	"""Reads capability state with one TwilioAdapter's credentials."""

	def __init__(self, adapter):
		self.adapter = adapter

	def read(self) -> list:
		"""Every capability observation Twilio's read APIs give for this account."""
		try:
			sid, token = self.adapter._auth()
			sender_id = self.adapter._sender()
		except frappe.ValidationError as e:
			return [rules.Observation(rules.IDENTITY, rules.UNKNOWN, f"Account is not configured: {e}")]

		# #49: a malformed SID or token never reaches `requests` -- the
		# placeholder `AC…` raised UnicodeEncodeError in the Basic auth header
		# and crashed the refresh. It is a credentials failure, with the reason.
		problems = twilio_credential_problems(str(sid), token)
		if problems:
			return [rules.Observation(rules.CREDENTIALS, rules.BLOCKED, " ".join(problems))]

		found = []
		answered = refused = False
		try:
			found.append(rules.identity_observation(self._trust_hub_profiles()))
			answered = True
		except _ReadFailed as e:
			refused = refused or e.is_auth_refusal
			found += e.observations(rules.IDENTITY)

		try:
			senders = self._get_all(SENDERS_V2, "senders", {"Channel": "whatsapp"})
			found += rules.twilio_sender_observations(senders, sender_id)
			answered = True
		except _ReadFailed as e:
			refused = refused or e.is_auth_refusal
			found += e.observations(rules.SENDER)

		try:
			contents = self._get_all(CONTENT_AND_APPROVALS, "contents")
			provider = rules.twilio_template_observation(contents, self._known_content_sids() or None)
			found.append(rules.combine_template_observations(provider, self._local_template_observation()))
			answered = True
		except _ReadFailed as e:
			refused = refused or e.is_auth_refusal
			found += e.observations(rules.TEMPLATE)

		if answered and not refused:
			# #49: only a 20003 ever wrote this row, so after a clean poll it
			# read "Never observed". Twilio answering an authenticated read is
			# the observation that the credentials work. Not claimed when any
			# read was refused 20003: that refusal decides the row instead.
			found.append(rules.Observation(rules.CREDENTIALS, rules.OK, CREDENTIALS_ACCEPTED))

		found.append(rules.documented_throughput(rules.TWILIO))
		found.append(rules.documented_media(rules.TWILIO))
		return _dedupe(found)

	def _trust_hub_profiles(self) -> list:
		"""Every CustomerProfile, resolved at runtime into rules.TrustHubProfile.

		Listed on every refresh, never cached by BU SID: whether conversion
		to a business profile keeps the BU SID is UNCONFIRMED
		(twilio-profile-types.md §(c)). The type comes from the Policy's
		friendly_name (GET /v1/Policies/{sid}) and, for a primary profile,
		from its EndUsers (EntityAssignments -> EndUsers: `type`). Neither
		primary policy SID is published, so none is hardcoded.
		"""
		policy_names: dict = {}
		resolved = []
		for raw in self._get_all(TRUST_HUB_PROFILES, "results"):
			policy_sid = raw.get("policy_sid") or ""
			if policy_sid not in policy_names:
				policy_names[policy_sid] = self._policy_name(policy_sid)
			policy_name = policy_names[policy_sid]
			end_user_types = ()
			if rules.is_primary_policy(policy_name) or not policy_name:
				end_user_types = self._end_users(raw.get("sid") or "")
			resolved.append(
				rules.TrustHubProfile(
					sid=raw.get("sid") or "",
					status=(raw.get("status") or "").lower(),
					policy_sid=policy_sid,
					friendly_name=raw.get("friendly_name") or "",
					policy_name=policy_name,
					end_user_types=end_user_types,
					errors=tuple(
						(e.get("code") if isinstance(e, dict) else e) for e in (raw.get("errors") or [])
					),
				)
			)
		return resolved

	def _policy_name(self, policy_sid: str) -> str:
		if not policy_sid:
			return ""
		try:
			return (self._get(TRUST_HUB_POLICY.format(sid=policy_sid)) or {}).get("friendly_name") or ""
		except _ReadFailed:
			return ""

	def _end_users(self, profile_sid: str) -> tuple:
		"""The EndUser types attached to one profile, recorded as seen (the
		individual EndUser type's name is undocumented)."""
		if not profile_sid:
			return ()
		try:
			assignments = self._get_all(TRUST_HUB_ASSIGNMENTS.format(sid=profile_sid), "results")
		except _ReadFailed:
			return ()
		types = []
		for assignment in assignments:
			object_sid = assignment.get("object_sid") or ""
			if not object_sid.startswith("IT"):
				continue  # supporting documents (RD...) and addresses carry no type
			try:
				types.append(self._get(TRUST_HUB_END_USER.format(sid=object_sid)).get("type") or "")
			except _ReadFailed:
				continue
		return tuple(t for t in types if t)

	def _local_template_observation(self):
		"""What relay's own per-template poll holds (#47): it fills in when the
		account-wide list finds none of relay's templates, and it alone knows
		what category relay asked for."""
		from relay.integrations.template_status import local_template_observation

		return local_template_observation(self.adapter.account.name)

	def _known_content_sids(self) -> set:
		return (
			set(
				frappe.get_all(
					"Relay Template",
					filters={"channel": self.adapter.account.channel, "provider_template_id": ["is", "set"]},
					pluck="provider_template_id",
				)
			)
			if self.adapter.account.get("channel")
			else set()
		)

	def _get(self, url: str, params: dict | None = None) -> dict:
		try:
			response = requests.get(url, params=params, auth=self.adapter._auth(), timeout=30)
		except requests.RequestException as e:
			raise _ReadFailed(f"Could not reach Twilio ({url}): {e}") from e
		if response.status_code >= 400:
			body = _error_body(response)
			raise _ReadFailed(
				f"Twilio answered HTTP {response.status_code} for {url}: "
				f"{body.get('message') or response.text[:200]}",
				code=body.get("code"),
			)
		try:
			return response.json()
		except ValueError as e:
			raise _ReadFailed(f"Twilio answered {url} with something that is not JSON") from e

	def _get_all(self, url: str, key: str, params: dict | None = None) -> list:
		"""Every item of a paged Twilio list, following meta.next_page_url."""
		items = []
		page = self._get(url, {**(params or {}), "PageSize": 50})
		for _ in range(MAX_PAGES):
			items += page.get(key) or []
			next_url = (page.get("meta") or {}).get("next_page_url")
			if not next_url:
				break
			page = self._get(next_url)
		return items


class _ReadFailed(Exception):
	"""A capability read that did not succeed, with the provider's code if any."""

	def __init__(self, message: str, code=None):
		super().__init__(message)
		self.code = code

	@property
	def is_auth_refusal(self) -> bool:
		"""Twilio refused the credentials (20003), so they are not proven good."""
		return str(self.code or "") == "20003"

	def observations(self, dimension: str) -> list:
		"""Unknown for what was being read, plus what the code itself reveals (20003)."""
		found = [rules.Observation(dimension, rules.UNKNOWN, str(self), code=str(self.code or ""))]
		revealed = rules.observation_for_error(self.code, frappe.utils.now_datetime(), str(self))
		if revealed is not None:
			revealed = rules.Observation(
				revealed.dimension,
				revealed.status,
				revealed.detail,
				source=rules.SOURCE_POLL,
				code=revealed.code,
			)
			found = [o for o in found if o.dimension != revealed.dimension] + [revealed]
		return found


def _dedupe(observations: list) -> list:
	"""One observation per dimension; a later Blocked/known one wins over Unknown.

	A 20003 is kept apart from the Trust Hub read: the service decides
	whether it is KYC (identity) or credentials, by the identity it read.
	"""
	by_key = {}
	for observation in observations:
		key = (observation.dimension, observation.code == "20003")
		current = by_key.get(key)
		if current is None or current.status == rules.UNKNOWN or observation.status == rules.BLOCKED:
			by_key[key] = observation
	return list(by_key.values())
