# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""What an in-session interactive WhatsApp message must look like before relay asks Twilio to create it (#58).

Layer contract (ARCHITECTURE_RULES §3.1): no framework imports. Primitives in,
a list of problems (plain sentences), a Content API payload, or a cache key
out. The service (relay.integrations.interactive_messages) builds a spec from
what the consumer supplied, refuses on any problem, and only then calls
Twilio.

Relay stays generic: the consumer supplies the body, the button text and the
items or buttons. Nothing here knows what the choices mean.

Rules, each from the official page (fetched 2026-12-07):

- `twilio/list-picker`: `body` (required, max 1,024), `button` (required),
  `items` (1 to 10), each item `item` (max 24), `id` (max 200, not visible to
  the recipient) and `description` (max 72, marked Required on the page; the
  OpenAPI's listItem requires only id and item -- the page is followed).
  "List-picker templates are only available once the end user is in a 24 hour
  session" and "can't be submitted for approval":
  https://www.twilio.com/docs/content/twiliolist-picker
- `twilio/quick-reply`: `body` (max 1,024), `actions` of `{"type":
  "QUICK_REPLY", "title", "id"}`; "When you send an in-session WhatsApp
  message that does not require template approval, only three buttons are
  allowed":
  https://www.twilio.com/docs/content/twilio-quick-reply
  The title limit is 20 on that page and 25 "for WhatsApp" on the overview's
  common components; the id limit is 200 on that page, 128 "for WhatsApp" and
  256 "for unapproved WhatsApp templates in session" on the overview
  (https://www.twilio.com/docs/content/content-types-overview#common-components).
  The pages conflict, so the strictest of each is enforced: title 20, id 128.
- The list-picker `button` text has no documented maximum on Twilio's page;
  only its presence is checked here.
- Create payload (`friendly_name`, `language`, `types`): Twilio's Content API
  (https://www.twilio.com/docs/content/content-api-resources).
"""

import hashlib
import json
from dataclasses import dataclass, field

TYPE_LIST_PICKER = "twilio/list-picker"
TYPE_QUICK_REPLY = "twilio/quick-reply"
CONTENT_TYPES = (TYPE_LIST_PICKER, TYPE_QUICK_REPLY)

BODY_MAX = 1024
LIST_ITEMS_MAX = 10
LIST_TITLE_MAX = 24
LIST_ID_MAX = 200
LIST_DESCRIPTION_MAX = 72
SESSION_BUTTONS_MAX = 3
BUTTON_TITLE_MAX = 20
BUTTON_ID_MAX = 128


@dataclass(frozen=True)
class Choice:
	"""One list item or one quick-reply button, as the consumer supplied it."""

	id: str
	title: str
	description: str = ""


@dataclass(frozen=True)
class InteractiveSpec:
	content_type: str
	body: str
	button_text: str = ""
	choices: tuple = field(default_factory=tuple)
	language: str = "en"


def _choice(raw) -> Choice:
	raw = raw or {}
	return Choice(
		id=str(raw.get("id") or "").strip(),
		title=str(raw.get("title") or "").strip(),
		description=str(raw.get("description") or "").strip(),
	)


def build_spec(
	body: str,
	items: list | None = None,
	buttons: list | None = None,
	button_text: str = "",
	language: str = "en",
) -> InteractiveSpec:
	"""A list (`items`) or quick-reply (`buttons`) from plain dicts.

	Exactly one of `items` and `buttons` is given; anything else is a caller
	error and raises ValueError (not a problem the consumer can fix in data).
	"""
	if (items is None) == (buttons is None):
		raise ValueError("give exactly one of items (a list) or buttons (a quick reply)")
	is_list = items is not None
	return InteractiveSpec(
		content_type=TYPE_LIST_PICKER if is_list else TYPE_QUICK_REPLY,
		body=(body or "").strip(),
		button_text=(button_text or "").strip() if is_list else "",
		choices=tuple(_choice(c) for c in (items if is_list else buttons)),
		language=(language or "en").strip() or "en",
	)


def problems(spec: InteractiveSpec) -> list:
	"""Why Twilio/WhatsApp would refuse this message; [] when it can be created."""
	found = []
	if not spec.body:
		found.append("The message body is empty.")
	elif len(spec.body) > BODY_MAX:
		found.append(f"The message body is {len(spec.body)} characters; the limit is {BODY_MAX}.")

	is_list = spec.content_type == TYPE_LIST_PICKER
	noun = "item" if is_list else "button"
	limit = LIST_ITEMS_MAX if is_list else SESSION_BUTTONS_MAX
	if not spec.choices:
		found.append(f"There must be at least one {noun}.")
	elif len(spec.choices) > limit:
		found.append(f"There are {len(spec.choices)} {noun}s; a session message allows at most {limit}.")
	if is_list and not spec.button_text:
		found.append("A list needs the text of the button that opens it.")

	title_max = LIST_TITLE_MAX if is_list else BUTTON_TITLE_MAX
	id_max = LIST_ID_MAX if is_list else BUTTON_ID_MAX
	seen = set()
	for n, choice in enumerate(spec.choices, start=1):
		label = f"{noun.capitalize()} {n}"
		if not choice.id:
			found.append(f"{label} has no id.")
		elif len(choice.id) > id_max:
			found.append(f"{label}'s id is {len(choice.id)} characters; the limit is {id_max}.")
		elif choice.id in seen:
			found.append(f"{label}'s id '{choice.id}' is used twice; ids must be unique.")
		seen.add(choice.id)
		if not choice.title:
			found.append(f"{label} has no title.")
		elif len(choice.title) > title_max:
			found.append(f"{label}'s title is {len(choice.title)} characters; the limit is {title_max}.")
		if is_list:
			if not choice.description:
				found.append(f"{label} has no description (Twilio requires one).")
			elif len(choice.description) > LIST_DESCRIPTION_MAX:
				found.append(
					f"{label}'s description is {len(choice.description)} characters; "
					f"the limit is {LIST_DESCRIPTION_MAX}."
				)
	return found


def type_body(spec: InteractiveSpec) -> dict:
	"""The `types[<content type>]` object Twilio documents for this spec."""
	if spec.content_type == TYPE_LIST_PICKER:
		return {
			"body": spec.body,
			"button": spec.button_text,
			"items": [{"id": c.id, "item": c.title, "description": c.description} for c in spec.choices],
		}
	return {
		"body": spec.body,
		"actions": [{"type": "QUICK_REPLY", "title": c.title, "id": c.id} for c in spec.choices],
	}


def content_payload(spec: InteractiveSpec, friendly_name: str) -> dict:
	"""The JSON body of `POST https://content.twilio.com/v1/Content` for this spec."""
	return {
		"friendly_name": friendly_name,
		"language": spec.language,
		"types": {spec.content_type: type_body(spec)},
	}


def definition_key(account: str, spec: InteractiveSpec) -> str:
	"""sha256 over the account and everything that reaches Twilio: one ContentSid per key.

	The account is in the key because a ContentSid belongs to one Twilio
	account. Canonical JSON (sorted keys, no whitespace) so equal definitions
	always hash equal.
	"""
	canonical = json.dumps(
		{"account": account or "", "language": spec.language, "types": {spec.content_type: type_body(spec)}},
		sort_keys=True,
		separators=(",", ":"),
		ensure_ascii=False,
	)
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def friendly_name_for(key: str) -> str:
	"""The Content resource's friendly_name: recognisable in the Twilio Console, never a meaning."""
	return f"relay_interactive_{key[:16]}"
