# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""In-session interactive Content: what relay asks Twilio to create (#58). Pure: no database.

The shapes are Twilio's own pages (fetched 2026-12-07):
https://www.twilio.com/docs/content/twiliolist-picker and
https://www.twilio.com/docs/content/twilio-quick-reply.
"""

import unittest

from relay.compliance import interactive_content as ic

ITEMS = [
	{"id": "opt-a", "title": "Option A", "description": "The first option"},
	{"id": "opt-b", "title": "Option B", "description": "The second option"},
]
BUTTONS = [{"id": "yes", "title": "Yes"}, {"id": "no", "title": "No"}]


class TestListPicker(unittest.TestCase):
	def spec(self, **kw):
		kw.setdefault("body", "Choose one")
		kw.setdefault("button_text", "See options")
		kw.setdefault("items", ITEMS)
		return ic.build_spec(**kw)

	def test_a_list_builds_the_documented_list_picker_payload(self):
		spec = self.spec()
		self.assertEqual(spec.content_type, ic.TYPE_LIST_PICKER)
		self.assertEqual(ic.problems(spec), [])
		self.assertEqual(
			ic.content_payload(spec, "relay_interactive_x"),
			{
				"friendly_name": "relay_interactive_x",
				"language": "en",
				"types": {
					"twilio/list-picker": {
						"body": "Choose one",
						"button": "See options",
						"items": [
							{"id": "opt-a", "item": "Option A", "description": "The first option"},
							{"id": "opt-b", "item": "Option B", "description": "The second option"},
						],
					}
				},
			},
		)

	def test_ten_items_go_and_eleven_are_refused(self):
		ten = [{"id": f"i{n}", "title": f"Item {n}", "description": "d"} for n in range(10)]
		self.assertEqual(ic.problems(self.spec(items=ten)), [])
		eleven = [*ten, {"id": "i10", "title": "Item 10", "description": "d"}]
		self.assertTrue(any("at most 10" in p for p in ic.problems(self.spec(items=eleven))))

	def test_documented_lengths_are_refused_by_name(self):
		long_title = [{"id": "a", "title": "x" * 25, "description": "d"}]
		self.assertTrue(any("24" in p for p in ic.problems(self.spec(items=long_title))))
		long_desc = [{"id": "a", "title": "t", "description": "x" * 73}]
		self.assertTrue(any("72" in p for p in ic.problems(self.spec(items=long_desc))))
		long_id = [{"id": "x" * 201, "title": "t", "description": "d"}]
		self.assertTrue(any("200" in p for p in ic.problems(self.spec(items=long_id))))
		self.assertTrue(any("1024" in p for p in ic.problems(self.spec(body="x" * 1025))))

	def test_missing_parts_are_refused(self):
		self.assertTrue(ic.problems(self.spec(body="  ")))
		self.assertTrue(ic.problems(self.spec(button_text="")))
		self.assertTrue(ic.problems(self.spec(items=[{"id": "", "title": "t", "description": "d"}])))
		self.assertTrue(ic.problems(self.spec(items=[{"id": "a", "title": "t", "description": ""}])))
		self.assertTrue(ic.problems(self.spec(items=[])))

	def test_duplicate_ids_are_refused(self):
		twice = [ITEMS[0], {**ITEMS[1], "id": "opt-a"}]
		self.assertTrue(any("opt-a" in p for p in ic.problems(self.spec(items=twice))))


class TestQuickReply(unittest.TestCase):
	def spec(self, **kw):
		kw.setdefault("body", "Confirm?")
		kw.setdefault("buttons", BUTTONS)
		return ic.build_spec(**kw)

	def test_buttons_build_the_documented_quick_reply_payload(self):
		spec = self.spec()
		self.assertEqual(spec.content_type, ic.TYPE_QUICK_REPLY)
		self.assertEqual(ic.problems(spec), [])
		self.assertEqual(
			ic.content_payload(spec, "n")["types"],
			{
				"twilio/quick-reply": {
					"body": "Confirm?",
					"actions": [
						{"type": "QUICK_REPLY", "title": "Yes", "id": "yes"},
						{"type": "QUICK_REPLY", "title": "No", "id": "no"},
					],
				}
			},
		)

	def test_three_buttons_go_and_four_are_refused_in_session(self):
		three = [{"id": f"b{n}", "title": f"B{n}"} for n in range(3)]
		self.assertEqual(ic.problems(self.spec(buttons=three)), [])
		four = [*three, {"id": "b3", "title": "B3"}]
		self.assertTrue(any("at most 3" in p for p in ic.problems(self.spec(buttons=four))))

	def test_button_lengths_take_the_strictest_documented_limit(self):
		self.assertTrue(ic.problems(self.spec(buttons=[{"id": "a", "title": "x" * 21}])))
		self.assertTrue(ic.problems(self.spec(buttons=[{"id": "x" * 129, "title": "t"}])))


class TestShapeOfTheCall(unittest.TestCase):
	def test_items_and_buttons_together_or_neither_are_refused(self):
		with self.assertRaises(ValueError):
			ic.build_spec(body="b", items=ITEMS, buttons=BUTTONS, button_text="x")
		with self.assertRaises(ValueError):
			ic.build_spec(body="b")

	def test_the_definition_key_is_stable_and_distinguishes_every_part(self):
		a = ic.build_spec(body="Choose", button_text="Open", items=ITEMS)
		same = ic.build_spec(body="Choose", button_text="Open", items=[dict(i) for i in ITEMS])
		self.assertEqual(ic.definition_key("Acct", a), ic.definition_key("Acct", same))
		self.assertEqual(len(ic.definition_key("Acct", a)), 64)
		others = [
			ic.definition_key("Other", a),
			ic.definition_key("Acct", ic.build_spec(body="Choose!", button_text="Open", items=ITEMS)),
			ic.definition_key("Acct", ic.build_spec(body="Choose", button_text="Open", items=ITEMS[:1])),
			ic.definition_key("Acct", ic.build_spec(body="Choose", button_text="Go", items=ITEMS)),
			ic.definition_key(
				"Acct", ic.build_spec(body="Choose", button_text="Open", items=ITEMS, language="es")
			),
		]
		self.assertNotIn(ic.definition_key("Acct", a), others)
		self.assertEqual(len(set(others)), len(others))

	def test_the_module_is_pure(self):
		import ast
		import inspect

		tree = ast.parse(inspect.getsource(ic))
		imported = {
			(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
		} | {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import)
			for alias in node.names
		}
		self.assertFalse(imported & {"frappe", "requests", "relay"}, imported)
