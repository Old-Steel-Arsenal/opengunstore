"""A save the database has dropped must fail (ffl_core.lost_transaction).

The loss is played with an outer savepoint: rolling back to it takes every savepoint set since along, which
is what a deadlock does to a request.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.lost_transaction import document_was_kept, fail_if_lost, watch_document

APPS = ("ffl_core.", "ffl_integrations.", "ffl_woo_sync.")
WATCHED = ("before_submit", "on_submit", "before_cancel", "on_cancel")
# Nothing of the mail is written yet, and a mail is never lost over its rules.
CARRIES_ON = ("ffl_core.crm.mail.skip_unwanted",)


class TheWatch(FrappeTestCase):
	def setUp(self):
		frappe.db.savepoint("request")

	def lose(self):
		frappe.db.rollback(save_point="request")

	def test_work_that_was_kept_passes_with_or_without_an_error(self):
		with fail_if_lost():
			frappe.db.savepoint("inside")
			frappe.db.rollback(save_point="inside")
		with self.assertRaises(ZeroDivisionError), fail_if_lost():
			1 / 0

	def test_lost_work_fails_even_when_the_error_was_swallowed(self):
		with self.assertRaises(frappe.QueryDeadlockError), fail_if_lost():
			self.lose()

	def test_and_when_the_error_became_another_one(self):
		with self.assertRaises(frappe.QueryDeadlockError), fail_if_lost():
			self.lose()
			raise ValueError("SAVEPOINT x does not exist")

	def test_a_commit_or_a_deliberate_rollback_is_no_loss(self):
		for settle in (frappe.db.after_commit, frappe.db.after_rollback):
			frappe.db.savepoint("request")
			with fail_if_lost():
				self.lose()        # the savepoint goes the same way
				settle.run()

	def test_a_document_is_watched_from_before_its_submit_to_the_end_of_it(self):
		doc = frappe._dict(doctype="POS Invoice", name="T-1")
		watch_document(doc)
		document_was_kept(doc)
		watch_document(doc)
		self.lose()
		with self.assertRaises(frappe.QueryDeadlockError):
			document_was_kept(doc)
		document_was_kept(doc)   # a submit that was never watched

	def test_every_submit_and_cancel_is_watched_last(self):
		hooks = frappe.get_doc_hooks()["*"]
		for event in WATCHED:
			self.assertIn("ffl_core.lost_transaction.watch_document" if event.startswith("before")
				else "ffl_core.lost_transaction.document_was_kept", hooks[event])


def _hooks() -> list[str]:
	"""Our handlers of the events that are not watched."""
	paths = {path for events in frappe.get_hooks("doc_events").values() for event, handlers in events.items()
		if event not in WATCHED for path in ([handlers] if isinstance(handlers, str) else handlers)}
	return sorted(p for p in paths if p.startswith(APPS) and p not in CARRIES_ON)


def carries_on(source: str) -> list[int]:
	"""Lines of the ``try`` blocks that swallow every error and let a lost transaction pass for a handled one."""
	found = []
	for block in ast.walk(ast.parse(textwrap.dedent(source))):
		if not isinstance(block, ast.Try):
			continue
		for handler in block.handlers:
			if "QueryDeadlockError" in (getattr(handler.type, "id", ""), getattr(handler.type, "attr", "")):
				break   # caught first, by name
			if handler.type is not None and getattr(handler.type, "id", "") not in ("Exception", "BaseException"):
				continue
			body = ast.Module(handler.body, [])
			# Rolling back to a savepoint fails when the transaction it was in is gone.
			if not any(isinstance(n, ast.Raise) or isinstance(n, ast.keyword) and n.arg == "save_point"
					for n in ast.walk(body)):
				found.append(block.lineno)
	return found


class TheOtherHooks(FrappeTestCase):
	def test_no_hook_of_a_plain_save_swallows_a_lost_transaction(self):
		hooks = _hooks()
		self.assertGreater(len(hooks), 100)
		bad = [p for p in hooks if carries_on(inspect.getsource(frappe.get_attr(p)))]
		self.assertEqual(bad, [], "Put `except frappe.QueryDeadlockError: raise` before the `except Exception` of these: "
			"the database has already dropped the caller's work, so the save must fail.")

	def test_the_check_tells_them_apart(self):
		self.assertEqual(carries_on("try:\n\tx()\nexcept Exception:\n\tlog()\n"), [1])
		for fine in ("try:\n\tx()\nexcept frappe.QueryDeadlockError:\n\traise\nexcept Exception:\n\tlog()\n",
				"try:\n\tx()\nexcept Exception:\n\tfrappe.db.rollback(save_point='a')\n",
				"try:\n\tx()\nexcept ValueError:\n\tlog()\n", "try:\n\tx()\nexcept Exception:\n\tlog()\n\traise\n"):
			self.assertEqual(carries_on(fine), [], fine)
