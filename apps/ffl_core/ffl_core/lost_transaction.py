"""A save the database has dropped must not end as if it had worked.

MariaDB answers a deadlock, or a row changed since the request began, by dropping everything the request
has done. Code that logs an error and carries on (a hook that must not block a sale, a step somebody can
retry) then lets the save end normally with nothing of it in the database, and the clerk hands over a gun
the POS still has in stock. The error is no sign to go by: by the time it is caught it may have turned
into another one ("SAVEPOINT does not exist"), or have been swallowed further down.

So the database is asked. A savepoint is set where the work begins and released where it ends, and it is
gone if the transaction was dropped in between. Every submit and cancel is watched (hooks,
``doc_events["*"]``). A function that carries on after an error outside a document is wrapped in
:func:`fail_if_lost`.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager

import frappe
from frappe import _

_SAVEPOINT_GONE = 1305
# Rows a document writes by the hundred while it is watched itself.
_LEDGER_ROWS = {"GL Entry", "Payment Ledger Entry", "Stock Ledger Entry", "Serial and Batch Bundle"}


def watch() -> Callable[[], None]:
	"""Start watching. The function returned raises when the work done in between was dropped."""
	point, settled = f"kept_{frappe.generate_hash(length=12)}", []
	# Work committed, or rolled back on purpose, is not lost, though its savepoint is gone just the same.
	frappe.db.after_commit.add(lambda: settled.append(True))
	frappe.db.after_rollback.add(lambda: settled.append(True))
	frappe.db.savepoint(point)

	def check() -> None:
		if settled:
			return
		try:
			frappe.db.release_savepoint(point)
		except Exception as exc:
			if not exc.args or exc.args[0] != _SAVEPOINT_GONE:
				raise
			frappe.throw(_("Somebody else was saving at the same moment, so nothing was saved here. Try again."),
				exc=frappe.QueryDeadlockError, title=_("Not saved"))

	return check


@contextmanager
def fail_if_lost():
	"""Block or function whose errors are carried on from: raise if one of them cost the caller its work."""
	check = watch()
	try:
		yield
	finally:
		check()


def watch_document(doc, method: str | None = None) -> None:
	"""Every document, before_submit and before_cancel. Kept beside the document, not on it: a job queued
	from a hook may take the document along."""
	if doc.doctype not in _LEDGER_ROWS:
		_watched()[(doc.doctype, doc.name)] = watch()


def document_was_kept(doc, method: str | None = None) -> None:
	"""Every document, on_submit and on_cancel, after the document's own hooks."""
	check = _watched().pop((doc.doctype, doc.name), None)
	if check:
		check()


def _watched() -> dict:
	if getattr(frappe.local, "ffl_watched_documents", None) is None:
		frappe.local.ffl_watched_documents = {}
	return frappe.local.ffl_watched_documents
