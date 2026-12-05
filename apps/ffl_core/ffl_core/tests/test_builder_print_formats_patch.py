"""The patch that moves the apps' standard builder print formats off the frozen
WeasyPrint generator (ffl_core.patches.builder_print_formats_off_weasyprint)."""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.patches import builder_print_formats_off_weasyprint as patch

SHIPPED = "Sales Invoice Classic"  # ERPNext ships it as a builder format on chrome


class TestBuilderPrintFormatsPatch(FrappeTestCase):
	def generator(self, name):
		return frappe.db.get_value("Print Format", name, "pdf_generator")

	def test_standard_format_stuck_on_weasyprint_moves(self):
		self.assertNotEqual(patch.shipped_generator(SHIPPED, "Accounts"), "WeasyPrint")
		frappe.db.set_value("Print Format", SHIPPED, "pdf_generator", "WeasyPrint", update_modified=False)
		patch.execute()
		self.assertEqual(self.generator(SHIPPED), "PlutoPrint")

	def test_own_formats_are_left_alone(self):
		pf = frappe.get_doc({
			"doctype": "Print Format", "name": "_Test Builder WeasyPrint", "doc_type": "Sales Invoice",
			"standard": "No", "print_format_builder_beta": 1, "pdf_generator": "WeasyPrint",
			"format_data": frappe.as_json({"header": {}, "sections": [], "footer": {}}),
		})
		pf.db_insert()  # a new format can no longer pick WeasyPrint; an old one still holds it
		patch.execute()
		self.assertEqual(self.generator(pf.name), "WeasyPrint")
