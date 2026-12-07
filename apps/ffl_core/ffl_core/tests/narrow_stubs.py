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

import contextlib
from pkgutil import resolve_name
from unittest.mock import MagicMock, patch


@contextlib.contextmanager
def answer_only(target: str, applies, **mock_kwargs):
	"""`patch(target)` for the calls `applies(*args, **kwargs)` accepts; every other call goes to the real one.

	Args:
		target: dotted path, as for `unittest.mock.patch` (e.g. ``"frappe.db.sql"``).
		applies: predicate over the call's arguments.
		**mock_kwargs: ``return_value`` / ``side_effect`` for the answered calls.

	Yields:
		The mock of the answered calls only, so ``call_args`` is the call under test.
	"""
	real = resolve_name(target)
	answered = MagicMock(**mock_kwargs)

	def route(*args, **kwargs):
		return answered(*args, **kwargs) if applies(*args, **kwargs) else real(*args, **kwargs)

	with patch(target, side_effect=route):
		yield answered


def doctype_is(*doctypes: str):
	"""An `applies` for the primitives that take the doctype first (`get_doc`, `get_value`, `get_all`, ...)."""
	return lambda doctype=None, *args, **kwargs: doctype in doctypes


def query_on(table: str):
	"""An `applies` for `frappe.db.sql`: the query names this table (e.g. ``"tabGunBroker Order"``)."""
	return lambda query, *args, **kwargs: f"`{table}`" in str(query)
