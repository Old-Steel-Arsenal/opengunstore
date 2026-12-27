"""The patch that removes the hidden POS Invoice field ERPNext no longer needs
(ffl_core.patches.drop_pos_invoice_pos_flag)."""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.patches import drop_pos_invoice_pos_flag as patch

FIELD = "POS Invoice-is_created_using_pos"


class TestDropPosInvoicePosFlag(FrappeTestCase):
	def test_the_field_goes_and_a_second_run_does_nothing(self):
		if not frappe.db.exists("Custom Field", FIELD):
			field = frappe.get_doc({"doctype": "Custom Field", "dt": "POS Invoice", "fieldname": "is_created_using_pos",
				"fieldtype": "Check", "label": "Is created using POS", "insert_after": "is_pos"})
			field.name = FIELD
			field.db_insert()   # the row only: an insert would alter the table, which commits
		for _run in range(2):
			patch.execute()
			self.assertFalse(frappe.db.exists("Custom Field", FIELD))
