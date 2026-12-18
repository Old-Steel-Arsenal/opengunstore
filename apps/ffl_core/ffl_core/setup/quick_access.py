"""The register's quick access tabs live on the POS Profile (``api/quick_access.py``).

Installed idempotently via create_custom_fields; wired into after_install + after_migrate.
"""
from __future__ import annotations

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

_FIELDS = {
	"POS Profile": [
		{
			"fieldname": "ffl_quick_access",
			"fieldtype": "JSON",
			"label": "Quick Access",
			"insert_after": "item_groups",
			"hidden": 1,
			"read_only": 1,
		},
	],
}


def ensure() -> None:
	try:
		create_custom_fields(_FIELDS, ignore_validate=True)
	except Exception:
		frappe.log_error(
			title="ffl_core.setup.quick_access: ensure failed",
			message=frappe.get_traceback())
