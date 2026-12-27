"""One-shot: Connector Audit Log rows written before ID numbers and birth dates were masked lose them,
in ``arguments`` and ``error``, by the rule new rows are written with (``api.connector._redact``).
Only a row that changes is written, and ``modified`` stays. Safe to run again.
"""
from __future__ import annotations

import json

import frappe

from ffl_core.api.connector import _error_text, _redact, _redact_text
from ffl_core.utils import commit

BATCH = 500


def execute() -> None:
	last = ""
	while rows := frappe.db.sql("""select name, arguments, error from `tabConnector Audit Log`
			where name > %s order by name limit %s""", (last, BATCH), as_dict=True):
		for row in rows:
			try:
				masked = {"arguments": _arguments(row.arguments), "error": _error_text(row.error)}
				changed = {k: v for k, v in masked.items() if v != (row[k] or None)}
				if changed:
					frappe.db.set_value("Connector Audit Log", row.name, changed, update_modified=False)
			except Exception:
				# One row must not stop a migrate; the title names it, the text never quotes it.
				frappe.log_error(title=f"Connector Audit Log {row.name} not masked", message=(
					"Run ffl_core.patches.mask_connector_audit_log.execute again."))
		commit()
		last = rows[-1].name


def _arguments(text: str | None) -> str | None:
	try:
		args = json.loads(text or "")
	except ValueError:
		return _redact_text(text or "") or None
	masked = _redact(args)
	return text if masked == args else json.dumps(masked, separators=(",", ":"))
