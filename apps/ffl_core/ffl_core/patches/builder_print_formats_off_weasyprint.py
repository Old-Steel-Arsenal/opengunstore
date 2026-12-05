"""One-shot: the apps' standard builder print formats (ERPNext's Sales Invoice Classic,
Quotation Modern, ...) that a site still stores on WeasyPrint move to PlutoPrint.

Sites created before Frappe made the renderer a stored choice were left with
``pdf_generator = WeasyPrint`` on these formats, while the JSON the apps ship says
``chrome`` and keeps the same ``modified``, so migrate never re-syncs them. A WeasyPrint
builder format renders through Frappe's frozen v16 generator: it ignores the layout's
``visible_if`` / ``column_condition`` (a sale prints a "Credit Note" row and both
"Quantity" columns) and pins the letter head with ``position: fixed``, so a browser's
Print / Save as PDF lays the letter head over the top of the document.

PlutoPrint renders through the current generator with no browser on the server (it is a
Frappe dependency); ``resolve_pdf_generator`` falls back to Chrome for a format it cannot
render. Only formats whose shipped JSON names another renderer move; a format the app
ships on WeasyPrint, and every non-standard format, is left alone. Idempotent.
"""
from __future__ import annotations

import json
import os

import frappe
from frappe.modules import get_module_path, scrub


def shipped_generator(name: str, module: str) -> str | None:
	path = os.path.join(get_module_path(module), "print_format", scrub(name), scrub(name) + ".json")
	if not os.path.exists(path):
		return None
	with open(path) as f:
		return json.load(f).get("pdf_generator")


def execute() -> None:
	for row in frappe.get_all(
		"Print Format",
		filters={
			"standard": "Yes", "print_format_builder_beta": 1, "custom_format": 0,
			"raw_printing": 0, "pdf_generator": "WeasyPrint",
		},
		fields=["name", "module"],
	):
		shipped = shipped_generator(row.name, row.module)
		if shipped and shipped != "WeasyPrint":
			frappe.db.set_value("Print Format", row.name, "pdf_generator", "PlutoPrint", update_modified=False)
