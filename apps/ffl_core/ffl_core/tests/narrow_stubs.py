"""Stub a Frappe primitive for the calls a test is about, and nothing else (docs/testing.md rule 4).

Frappe calls `get_doc`, `db.sql`, `db.get_value`, `db.get_single_value` and `get_all` itself,
under the code a test runs. The one that bites is the site clock: `now_datetime()` reads the
time zone from System Settings, which normally comes from the client cache. When an earlier
test in the same process has cleared the caches (`frappe.clear_cache()`, e.g. store setup), that
read loads System Settings and its Meta from the database — through whatever the test stubbed.
A blanket `return_value` then becomes the System Settings document or its DocType, and the test
fails (`StopIteration`, `'Meta' object has no attribute 'istable'`) or runs on the wrong date,
depending on which module ran before it on the same worker.

`answer_only` answers the calls `applies` accepts from a mock the test can assert on, and hands
every other call to the real function.
"""
from __future__ import annotations

from contextlib import contextmanager
from pkgutil import resolve_name
from unittest.mock import MagicMock, patch


class _Answering(MagicMock):
	"""A mock that records and answers only the calls `applies` accepts and hands the rest to `real`."""

	def __init__(self, *args, real=None, applies=None, **kwargs):
		super().__init__(*args, **kwargs)
		self.__dict__["_ns_real"] = real
		self.__dict__["_ns_applies"] = applies

	def __call__(self, *args, **kwargs):
		if self.__dict__["_ns_applies"](*args, **kwargs):
			return super().__call__(*args, **kwargs)
		return self.__dict__["_ns_real"](*args, **kwargs)

	def _get_child_mock(self, **kwargs):
		return MagicMock(**kwargs)


def answer_only(target: str, applies, **mock_kwargs):
	"""`patch(target)` for the calls `applies(*args, **kwargs)` accepts; every other call goes to the real one.

	Used like `patch`: as a context manager, a decorator (the mock is passed in) or with
	`start()` / `stop()`.

	Args:
		target: dotted path, as for `unittest.mock.patch` (e.g. ``"frappe.db.sql"``).
		applies: predicate over the call's arguments.
		**mock_kwargs: ``return_value`` / ``side_effect`` for the answered calls.

	Returns:
		A patcher whose mock records the answered calls only, so ``call_args`` is the call under test.
	"""
	def make():
		return _Answering(real=resolve_name(target), applies=applies, **mock_kwargs)  # resolved at start

	return patch(target, new_callable=make)


def doctype_is(*doctypes: str):
	"""An `applies` for the primitives that take the doctype first (`get_doc`, `get_value`, `get_all`, ...).

	`get_doc({"doctype": ...})` is matched on the dict's doctype.
	"""
	def applies(doctype=None, *args, **kwargs):
		if isinstance(doctype, dict):
			doctype = doctype.get("doctype")
		return doctype in doctypes

	return applies


def query_on(table: str):
	"""An `applies` for `frappe.db.sql`: the query names this table (e.g. ``"tabGunBroker Order"``)."""
	return lambda query, *args, **kwargs: f"`{table}`" in str(query)


@contextmanager
def before_migrate(*columns: str):
	"""The new code on the old schema, as in a deploy until its `bench migrate` ends: *columns* are not there
	yet, so a query that names one fails the way the database would fail it. Name the doctype too
	(``"FFL Disposition.purchase_receipt"``) when another table has a column of that name."""
	import frappe

	sql, has_column = frappe.db.sql, frappe.db.has_column

	def old_sql(query, *args, **kwargs):
		missing = next((c for c in columns if all(part in str(query) for part in c.split("."))), None)
		if missing:
			raise frappe.db.OperationalError(1054, f"Unknown column '{missing}'")
		return sql(query, *args, **kwargs)

	with patch("frappe.db.sql", old_sql), \
			patch("frappe.db.has_column", lambda doctype, column: not {column, f"{doctype}.{column}"} & {*columns}
				and has_column(doctype, column)):
		yield
