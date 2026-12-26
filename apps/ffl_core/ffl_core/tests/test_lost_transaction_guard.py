"""A hook that carries on after an error must not carry on after a lost transaction.

MariaDB answers a deadlock, or a row changed since the request's snapshot, by dropping everything the
request has done so far. A document hook that logs that error and returns lets the save end normally: the
register says the sale went through and nothing of it is in the database.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import frappe
from frappe.tests.utils import FrappeTestCase

APPS = ("ffl_core.", "ffl_integrations.", "ffl_woo_sync.")
# Called from inside a document's submit, and carrying on after an error like a hook does.
INSIDE_A_SUBMIT = (
	"ffl_integrations.gunbroker.fulfillment.raise_invoice",
	"ffl_integrations.gunbroker.revenue._accrue_fees",
	"ffl_integrations.gunbroker.revenue._book_overpayment",
	"ffl_integrations.gunbroker.revenue._ensure_modes",
)


def _hooks() -> list[str]:
	paths = {path for events in frappe.get_hooks("doc_events").values() for handlers in events.values()
		for path in ([handlers] if isinstance(handlers, str) else handlers)}
	return sorted(p for p in paths if p.startswith(APPS))


def carries_on(source: str) -> list[int]:
	"""Lines of the ``try`` blocks that swallow every error and let a lost transaction pass for a handled one."""
	found = []
	for block in ast.walk(ast.parse(textwrap.dedent(source))):
		if not isinstance(block, ast.Try):
			continue
		for handler in block.handlers:
			if isinstance(handler.type, ast.Name) and handler.type.id == "QueryDeadlockError" \
					or isinstance(handler.type, ast.Attribute) and handler.type.attr == "QueryDeadlockError":
				break   # caught first, by name
			if handler.type is not None and getattr(handler.type, "id", "") not in ("Exception", "BaseException"):
				continue
			body = ast.Module(handler.body, [])
			# Rolling back to a savepoint fails when the transaction it was in is gone.
			if not any(isinstance(n, ast.Raise) or isinstance(n, ast.keyword) and n.arg == "save_point"
					for n in ast.walk(body)):
				found.append(block.lineno)
	return found


class TestLostTransactionGuard(FrappeTestCase):
	def test_no_hook_swallows_a_lost_transaction(self):
		hooks = _hooks()
		self.assertGreater(len(hooks), 100)
		installed = frappe.get_installed_apps()
		paths = [p for p in (*hooks, *INSIDE_A_SUBMIT) if p.split(".")[0] in installed]
		bad = [p for p in paths if carries_on(inspect.getsource(frappe.get_attr(p)))]
		self.assertEqual(bad, [], "Put `except frappe.QueryDeadlockError: raise` before the `except Exception` of these: "
			"the database has already dropped the caller's work, so the save must fail.")

	def test_the_guard_tells_them_apart(self):
		swallows = "try:\n\tx()\nexcept Exception:\n\tlog()\n"
		self.assertEqual(carries_on(swallows), [1])
		for fine in ("try:\n\tx()\nexcept frappe.QueryDeadlockError:\n\traise\nexcept Exception:\n\tlog()\n",
				"try:\n\tx()\nexcept Exception:\n\tfrappe.db.rollback(save_point='a')\n",
				"try:\n\tx()\nexcept ValueError:\n\tlog()\n", "try:\n\tx()\nexcept Exception:\n\tlog()\n\traise\n"):
			self.assertEqual(carries_on(fine), [], fine)
