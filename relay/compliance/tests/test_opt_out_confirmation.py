# Copyright (c) 2026, Jeriel Francis (trading as Seityl) and contributors
# For license information, please see license.txt

"""The opt-out confirmation exemption, as a pure predicate (#54)."""

import unittest

from relay.compliance.opt_out_confirmation import is_opt_out_confirmation

STOP_INBOUND = "MSG-STOP"
CONTACT = "CONTACT-1"


def _facts(**overrides):
	facts = {
		"reference_doctype": "Relay Message",
		"reference_name": STOP_INBOUND,
		"row_contact": CONTACT,
		"inbound_direction": "Incoming",
		"inbound_contact": CONTACT,
		"inbound_text": "STOP",
		"opted_out_by": STOP_INBOUND,
		"replies_to_inbound": 1,
	}
	facts.update(overrides)
	return facts


class TestOptOutConfirmation(unittest.TestCase):
	def test_the_single_reply_to_the_stop_that_opted_the_contact_out_is_exempt(self):
		self.assertTrue(is_opt_out_confirmation(**_facts()))
		self.assertTrue(is_opt_out_confirmation(**_facts(inbound_text=" stop. ")))

	def test_anything_else_is_not_exempt(self):
		cases = {
			"no reference": _facts(reference_doctype="", reference_name=""),
			"references another doctype": _facts(reference_doctype="RxFlow Prescription"),
			"references an outgoing message": _facts(inbound_direction="Outgoing"),
			"to a different contact": _facts(row_contact="CONTACT-2"),
			"the inbound is not a whole-message opt-out": _facts(inbound_text="don't stop my refill"),
			"the inbound is an opt-in": _facts(inbound_text="START"),
			"the opt-out in force came from another message": _facts(opted_out_by="MSG-EARLIER-STOP"),
			"the contact is no longer opted out by it": _facts(opted_out_by=""),
			"a second reply to the same STOP": _facts(replies_to_inbound=2),
			"no reply rows counted": _facts(replies_to_inbound=0),
		}
		for label, facts in cases.items():
			with self.subTest(label):
				self.assertFalse(is_opt_out_confirmation(**facts))

	def test_the_predicate_module_is_pure(self):
		import ast
		import inspect

		from relay.compliance import opt_out_confirmation

		tree = ast.parse(inspect.getsource(opt_out_confirmation))
		imported = {
			(node.module or "") if isinstance(node, ast.ImportFrom) else alias.name
			for node in ast.walk(tree)
			if isinstance(node, ast.Import | ast.ImportFrom)
			for alias in node.names
		}
		self.assertFalse({m for m in imported if m.split(".")[0] == "frappe"}, imported)
