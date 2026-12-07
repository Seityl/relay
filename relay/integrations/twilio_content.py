# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Twilio's Content API, write side: create a template, ask WhatsApp to approve it (#47).

Split from twilio_adapter.py (as twilio_capability.py is) so the adapter
stays a sender. The read side -- a template's approval status -- stays on the
adapter, where the hourly poll already uses it.

Endpoints and bodies, from Twilio's Content API reference
(https://www.twilio.com/docs/content/content-api-resources, fetched
2026-12-07) and its OpenAPI (github.com/twilio/twilio-oai,
spec/json/twilio_content_v1.json):

- Create: `POST https://content.twilio.com/v1/Content`, a JSON body of
  `friendly_name`, `language`, `variables`, `types`. The response's `sid`
  (HX...) is the ContentSid every send uses.
- Submit for WhatsApp approval:
  `POST https://content.twilio.com/v1/Content/{ContentSid}/ApprovalRequests/whatsapp`,
  a JSON body of `name` (lowercase alphanumerics and underscores) and
  `category` (UTILITY | MARKETING | AUTHENTICATION). The reference's heading
  spells the last segment `WhatsApp`; its curl example, the create response's
  `links.approval_create` and the OpenAPI path all spell it `whatsapp`, which
  is what is used here. The response carries `status` ("received" at first).

Both authenticate with HTTP Basic (Account SID, Auth Token), as every other
Twilio call relay makes.
"""

import frappe
import requests

from relay.integrations.base_adapter import ProviderError
from relay.integrations.twilio_adapter import CONTENT_API_ROOT, _error_body

CONTENT_URL = f"{CONTENT_API_ROOT}/Content"
APPROVAL_URL = CONTENT_API_ROOT + "/Content/{sid}/ApprovalRequests/whatsapp"


class TwilioContentClient:
	"""Create and submit Content templates with one TwilioAdapter's credentials."""

	def __init__(self, adapter):
		self.adapter = adapter

	def create(self, payload: dict) -> dict:
		"""Create a Content resource; returns Twilio's answer (its `sid` is the ContentSid)."""
		return self._post(CONTENT_URL, payload)

	def request_whatsapp_approval(self, content_sid: str, payload: dict) -> dict:
		"""Ask WhatsApp to review a Content resource; returns the approval request."""
		return self._post(APPROVAL_URL.format(sid=content_sid), payload)

	def _post(self, url: str, payload: dict) -> dict:
		try:
			response = requests.post(url, json=payload, auth=self.adapter._auth(), timeout=30)
		except requests.RequestException as e:
			frappe.log_error(title="Relay Twilio Content Transport Error", message=f"{url}\n{e}")
			raise ProviderError(f"Could not reach Twilio ({url}): {e}", provider="Twilio") from e
		if response.status_code >= 400:
			body = _error_body(response)
			frappe.log_error(title="Relay Twilio Content API Error", message=f"{url}\n{response.text}")
			raise ProviderError(
				f"Twilio refused {url} (HTTP {response.status_code}"
				+ (f", code {body.get('code')}" if body.get("code") else "")
				+ f"): {body.get('message') or response.text[:300]}",
				code=body.get("code"),
				provider="Twilio",
			)
		try:
			return response.json() or {}
		except ValueError as e:
			raise ProviderError(
				f"Twilio answered {url} with something that is not JSON", provider="Twilio"
			) from e
