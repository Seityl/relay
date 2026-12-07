# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""Relay is domain-neutral: no consuming app's names or vocabulary in relay code (#52).

Relay is the generic messaging layer. A consuming app (rxflow) registers its
intents as Relay Intent fixtures, seeds its own rules and templates, and links
threads through the generic reference_doctype/reference_name -- relay names
none of it. This sweep is the property, enforced:

- every .py under the app, tests excluded, is PARSED (ENGINEERING_STANDARDS
  §4.7.4): every string literal that is not a docstring, and every
  identifier (names, attributes, arguments, function and class names),
  is checked. Comments and docstrings are not code and are not checked;
- every JSON file under the app (DocType, Page, Workspace, fixtures), tests
  excluded, is parsed and every string value checked;
- the JavaScript the app serves is TEXT-scanned -- a recorded deviation, see
  `JS_DEVIATION`.

ALLOWED is empty by design (ENGINEERING_STANDARDS §4.7.3): an addition is a
diff, and needs a reason in review.
"""

import ast
import json
import os
import re
import unittest

import relay

APP_DIR = os.path.dirname(relay.__file__)

#: A consuming app's name or the pharmacy domain's vocabulary.
DOMAIN_TERMS = re.compile(r"rxflow|pharmac|prescription|refill|patient|medication|\brx\b", re.IGNORECASE)

#: (path relative to the app package, offending text) pairs deliberately allowed.
#: Empty by design -- an addition here needs a reason in review.
ALLOWED: set[tuple[str, str]] = set()

#: Recorded deviation (ENGINEERING_STANDARDS §4.7.4, ARCHITECTURE_RULES §3.7):
#: the JavaScript is scanned as TEXT, not parsed. The test environment has no
#: JavaScript parser (relay ships no node toolchain and bench's Python has no
#: esprima), and adding one for a few hundred lines of Desk page code is not
#: worth a dependency. The cost is that comments are scanned too: a domain
#: word in a JS comment fails this test, which errs on the strict side.
#: Ticket: none needed -- revisit if relay ever ships a JS build step.
JS_DEVIATION = "text scan, no JS parser available"


def _is_test_path(rel_path: str) -> bool:
	parts = rel_path.split(os.sep)
	return "tests" in parts or parts[-1].startswith("test_")


def _walk(extensions: tuple[str, ...]):
	for root, dirs, files in os.walk(APP_DIR):
		dirs[:] = [d for d in dirs if d not in ("__pycache__", "node_modules", "dist")]
		for name in files:
			if not name.endswith(extensions):
				continue
			path = os.path.join(root, name)
			rel = os.path.relpath(path, APP_DIR)
			if _is_test_path(rel):
				continue
			yield path, rel


def _docstring_nodes(tree: ast.AST) -> set[int]:
	"""ids of the Constant nodes that are module/class/function docstrings."""
	found = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
			body = node.body
			if (
				body
				and isinstance(body[0], ast.Expr)
				and isinstance(body[0].value, ast.Constant)
				and isinstance(body[0].value.value, str)
			):
				found.add(id(body[0].value))
	return found


def python_hits(source: str) -> list[str]:
	"""Every non-docstring string literal and every identifier in `source`
	that names a domain term."""
	tree = ast.parse(source)
	docstrings = _docstring_nodes(tree)
	texts = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Constant) and isinstance(node.value, str):
			if id(node) not in docstrings:
				texts.append(node.value)
		elif isinstance(node, ast.Name):
			texts.append(node.id)
		elif isinstance(node, ast.Attribute):
			texts.append(node.attr)
		elif isinstance(node, ast.arg):
			texts.append(node.arg)
		elif isinstance(node, ast.keyword) and node.arg:
			texts.append(node.arg)
		elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
			texts.append(node.name)
		elif isinstance(node, ast.alias):
			texts.append(node.name)
			if node.asname:
				texts.append(node.asname)
	return [text for text in texts if DOMAIN_TERMS.search(text)]


def json_hits(data) -> list[str]:
	"""Every string key or value anywhere in parsed JSON that names a domain term."""
	hits = []
	if isinstance(data, dict):
		for key, value in data.items():
			hits += json_hits(key) + json_hits(value)
	elif isinstance(data, list):
		for value in data:
			hits += json_hits(value)
	elif isinstance(data, str) and DOMAIN_TERMS.search(data):
		hits.append(data)
	return hits


def text_hits(text: str) -> list[str]:
	return [line.strip() for line in text.splitlines() if DOMAIN_TERMS.search(line)]


class TestDomainNeutral(unittest.TestCase):
	def _assert_clean(self, found: list[tuple[str, str]]):
		found = [hit for hit in found if hit not in ALLOWED]
		self.assertEqual(
			found,
			[],
			"relay code names a consuming app or the pharmacy domain:\n"
			+ "\n".join(f"  {path}: {text!r}" for path, text in found),
		)

	def test_python_is_domain_neutral(self):
		found = []
		for path, rel in _walk((".py",)):
			with open(path) as f:
				found += [(rel, hit) for hit in python_hits(f.read())]
		self._assert_clean(found)

	def test_json_is_domain_neutral(self):
		found = []
		for path, rel in _walk((".json",)):
			with open(path) as f:
				found += [(rel, hit) for hit in json_hits(json.load(f))]
		self._assert_clean(found)

	def test_javascript_is_domain_neutral(self):
		"""Text scan: see JS_DEVIATION."""
		found = []
		for path, rel in _walk((".js",)):
			if rel.startswith(os.path.join("public", "dist")):
				continue
			with open(path) as f:
				found += [(rel, hit) for hit in text_hits(f.read())]
		self._assert_clean(found)

	def test_the_sweep_actually_scans(self):
		"""A sweep that walks nothing passes everything."""
		self.assertGreater(len(list(_walk((".py",)))), 50)
		self.assertTrue(any(rel.endswith("relay_auto_reply_rule.json") for _p, rel in _walk((".json",))))
		self.assertTrue(any(rel.endswith("relay_inbox.js") for _p, rel in _walk((".js",))))
		self.assertFalse(any(_is_test_path(rel) for _p, rel in _walk((".py", ".json", ".js"))))


class TestTheScannerItself(unittest.TestCase):
	"""Self-check: the scanner flags what it must and ignores what it must."""

	def test_a_planted_literal_is_flagged(self):
		self.assertEqual(python_hits('X = "RxFlow Prescription"\n'), ["RxFlow Prescription"])
		self.assertEqual(python_hits('f"Welcome to our {0} pharmacy"\n'), [" pharmacy"])

	def test_a_planted_identifier_is_flagged(self):
		self.assertIn("prescription_only", python_hits("def get(prescription_only=False):\n\tpass\n"))
		self.assertIn("REFILL_KEYWORDS", python_hits("REFILL_KEYWORDS = set()\n"))

	def test_docstrings_and_comments_are_not_flagged(self):
		source = '"""Used by rxflow."""\n\ndef f():\n\t"""A patient\'s refill."""\n\t# rxflow calls this\n\treturn 1\n'
		self.assertEqual(python_hits(source), [])

	def test_a_string_that_merely_looks_like_a_docstring_later_is_flagged(self):
		self.assertEqual(python_hits('def f():\n\tx = 1\n\t"patient"\n'), ["patient"])

	def test_planted_json_is_flagged(self):
		doctype = {"fields": [{"fieldname": "intent", "options": "\nQuestion\nRefill"}]}
		self.assertEqual(json_hits(doctype), ["\nQuestion\nRefill"])
		self.assertEqual(json_hits({"fields": [{"options": "Relay Intent"}]}), [])

	def test_planted_javascript_is_flagged(self):
		self.assertEqual(
			text_hits('if (x === "RxFlow Prescription") {}\nok();'), ['if (x === "RxFlow Prescription") {}']
		)

	def test_ordinary_words_are_not_flagged(self):
		for word in ("proxy", "rxjs_free", "context", "deliver", "Directory", "Transaction"):
			self.assertFalse(DOMAIN_TERMS.search(word), word)


if __name__ == "__main__":
	unittest.main()
