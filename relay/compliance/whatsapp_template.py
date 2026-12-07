# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""What a WhatsApp template must look like before relay asks Twilio to create it (#47).

Layer contract (ARCHITECTURE_RULES §3.1): no framework imports. Primitives in,
a list of problems (plain sentences) or a payload dict out. The service
(relay.integrations.template_submission) builds a `TemplateSpec` from a Relay
Template, refuses on any problem, and only then calls Twilio.

Every rule cites the official page it comes from (fetched 2026-12-07):

- Variables, adjacency, start/end, samples, newline ban, the 2x+1 words rule
  and "URL variable must be preceded with a slash":
  https://www.twilio.com/docs/content/using-variables-with-content-api
- `twilio/text` body max 1,600 characters:
  https://www.twilio.com/docs/content/twilio-text
- `twilio/call-to-action` body max 640, button title max 20, URL variables
  only at the end of the URL, a path sample in `variables`:
  https://www.twilio.com/docs/content/twilio-call-to-action
- Template body max 1,024 characters:
  https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/components
- Names: "a maximum of 512 characters, consisting of lowercase alphanumeric
  characters and underscores":
  https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview
- Create payload (`friendly_name`, `language`, `variables`, `types`) and the
  WhatsApp approval request (`name`, `category`):
  https://www.twilio.com/docs/content/content-api-resources
"""

import re
from dataclasses import dataclass, field

TYPE_TEXT = "twilio/text"
TYPE_CALL_TO_ACTION = "twilio/call-to-action"

BUTTON_URL = "URL"

CATEGORIES = ("UTILITY", "MARKETING", "AUTHENTICATION")

#: The base URL a template is seeded with until a pharmacy sets its own store
#: domain. `.invalid` is reserved (RFC 2606), so it can never resolve -- and
#: WhatsApp requires the URL to resolve to a public website.
PLACEHOLDER_URL_BASE = "https://set-your-store-domain.invalid"

NAME_MAX = 512
META_BODY_MAX = 1024
BODY_MAX = {TYPE_TEXT: 1600, TYPE_CALL_TO_ACTION: 640}
BUTTON_TITLE_MAX = 20
URL_MAX = 2000

_NAME = re.compile(r"^[a-z0-9_]+$")
_VARIABLE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
#: Two variables with only whitespace between them. Twilio: "Meta considers
#: variables separated only by a space as next to each other." Punctuation
#: between them ("{{2}}: {{3}}") is not called adjacent by either Twilio or
#: Meta, so it is not refused here.
_ADJACENT = re.compile(r"\}\}\s*\{\{")
#: What may trail a final variable and still leave it "at the end".
_TRAILING = " \t\r\n.,;:!?)]\"'"


@dataclass(frozen=True)
class ButtonSpec:
	label: str
	kind: str  # BUTTON_URL is the only kind this builder sends
	url: str = ""


@dataclass(frozen=True)
class TemplateSpec:
	name: str
	language: str
	category: str
	body: str
	samples: dict = field(default_factory=dict)  # {1: "Ann", 2: "RX-2026-00012"}
	buttons: tuple = ()
	header_type: str = ""
	footer_text: str = ""


def _variables(text: str) -> list:
	return [m.group(1) for m in _VARIABLE.finditer(text or "")]


def content_type(spec: TemplateSpec) -> str:
	"""`twilio/call-to-action` when the template carries a URL button, else `twilio/text`."""
	return TYPE_CALL_TO_ACTION if any(b.kind == BUTTON_URL for b in spec.buttons) else TYPE_TEXT


def problems(spec: TemplateSpec) -> list:
	"""Every reason WhatsApp would refuse this template, as sentences. Empty = submittable."""
	found = []
	found += _name_problems(spec.name)
	if spec.category not in CATEGORIES:
		found.append(
			f"Category '{spec.category or ''}' is not one WhatsApp accepts; use one of {', '.join(CATEGORIES)}."
		)
	if not (spec.language or "").strip():
		found.append("Language code is missing; WhatsApp needs one (for example 'en').")
	if spec.header_type:
		found.append(
			f"A {spec.header_type} header is not supported by relay's template builder yet; "
			"remove it rather than have it silently dropped."
		)
	if spec.footer_text:
		found.append(
			"A footer is not supported by relay's template builder yet; "
			"remove it rather than have it silently dropped."
		)
	found += _body_problems(spec)
	found += _button_problems(spec)
	found += _variable_problems(spec)
	return found


def _name_problems(name: str) -> list:
	found = []
	if not name or not _NAME.match(name):
		found.append(
			f"Template name '{name or ''}' must be lowercase letters, digits and underscores only "
			"(for example 'prescription_ready')."
		)
	if len(name or "") > NAME_MAX:
		found.append(f"Template name is {len(name)} characters; WhatsApp allows at most {NAME_MAX}.")
	return found


def _body_problems(spec: TemplateSpec) -> list:
	body = spec.body or ""
	if not body.strip():
		return ["The body is empty."]
	found = []
	limit = min(META_BODY_MAX, BODY_MAX[content_type(spec)])
	if len(body) > META_BODY_MAX:
		found.append(f"The body is {len(body)} characters; WhatsApp allows at most {META_BODY_MAX} (1024).")
	elif len(body) > limit:
		found.append(
			f"The body is {len(body)} characters; a {content_type(spec)} template allows at most {limit}."
		)
	if body.lstrip().startswith("{{"):
		found.append("The body starts with a variable; WhatsApp needs words before the first one.")
	if body.rstrip(_TRAILING).endswith("}}"):
		found.append(
			"The body ends with a variable (trailing punctuation does not count as words); "
			"WhatsApp needs words after the last one."
		)
	if _ADJACENT.search(body):
		found.append(
			"Two variables are next to each other with no words between them; WhatsApp refuses that."
		)
	count = len(_variables(body))
	words = [w for w in body.split() if "{{" not in w and "}}" not in w]
	if count and len(words) < 2 * count + 1:
		found.append(
			f"The body has too many variables for its length: {count} variables need at least "
			f"{2 * count + 1} other words, and it has {len(words)}."
		)
	return found


def _button_problems(spec: TemplateSpec) -> list:
	found = []
	for button in spec.buttons:
		if button.kind != BUTTON_URL:
			found.append(
				f"Button '{button.label}' is a {button.kind} button, which is not supported by "
				"relay's template builder yet; only website (URL) buttons are."
			)
			continue
		if len(button.label or "") > BUTTON_TITLE_MAX:
			found.append(
				f"Button label '{button.label}' is {len(button.label)} characters; "
				f"WhatsApp allows at most {BUTTON_TITLE_MAX}."
			)
		url = button.url or ""
		if not url.startswith("https://"):
			found.append(f"Button '{button.label}' needs a full https:// URL; it has '{url}'.")
		if len(url) > URL_MAX:
			found.append(f"Button '{button.label}' URL is longer than {URL_MAX} characters.")
		if url.startswith(PLACEHOLDER_URL_BASE):
			found.append(
				f"Button '{button.label}' still points at the placeholder store domain "
				f"({PLACEHOLDER_URL_BASE}); set this pharmacy's own store domain before submitting."
			)
		in_url = list(_VARIABLE.finditer(url))
		if len(in_url) > 1:
			found.append(f"Button '{button.label}' URL may carry only one variable.")
		if in_url:
			last = in_url[-1]
			if last.end() != len(url):
				found.append(
					f"Button '{button.label}': a URL variable is only allowed at the end of the URL."
				)
			if not url[: last.start()].endswith("/"):
				found.append(
					f"Button '{button.label}': the URL variable must follow a slash "
					"(https://domain/{{n}}), or WhatsApp rejects the URL."
				)
	return found


def _v(name) -> str:
	"""`3` -> `{{3}}`, for messages."""
	return "{{" + str(name) + "}}"


def _variable_problems(spec: TemplateSpec) -> list:
	found = []
	raw = _variables(spec.body) + [v for b in spec.buttons for v in _variables(b.url)]
	numbers = []
	for name in raw:
		if not name.isdigit():
			found.append(f"Variable {_v(name)} must be a number ({_v(1)}, {_v(2)}, ...).")
			continue
		numbers.append(int(name))
	used = sorted(set(numbers))
	if used and used != list(range(1, len(used) + 1)):
		missing = [n for n in range(1, max(used) + 1) if n not in used]
		found.append(
			f"Variables must be sequential from {_v(1)}: missing {', '.join(_v(n) for n in missing)}. "
			f"The template uses {', '.join(_v(n) for n in used)}."
		)
	samples = {int(k): v for k, v in (spec.samples or {}).items()}
	for number in used:
		value = samples.get(number)
		if value is None or not str(value).strip():
			found.append(f"Variable {_v(number)} has no sample value; WhatsApp needs one to review it.")
		elif "\n" in str(value):
			found.append(f"The sample for {_v(number)} contains a newline; WhatsApp variables cannot.")
	for number in sorted(set(samples) - set(used)):
		found.append(f"There is a sample for {_v(number)} but the template has no such variable.")
	return found


def content_payload(spec: TemplateSpec) -> dict:
	"""The JSON body for POST https://content.twilio.com/v1/Content."""
	kind = content_type(spec)
	if kind == TYPE_CALL_TO_ACTION:
		types = {
			kind: {
				"body": spec.body,
				"actions": [
					{"type": BUTTON_URL, "title": b.label, "url": b.url}
					for b in spec.buttons
					if b.kind == BUTTON_URL
				],
			}
		}
	else:
		types = {kind: {"body": spec.body}}
	return {
		"friendly_name": spec.name,
		"language": spec.language,
		"variables": {str(k): str(v) for k, v in sorted((spec.samples or {}).items())},
		"types": types,
	}


def approval_payload(spec: TemplateSpec) -> dict:
	"""The JSON body for POST .../Content/{sid}/ApprovalRequests/whatsapp."""
	return {"name": spec.name, "category": spec.category}
