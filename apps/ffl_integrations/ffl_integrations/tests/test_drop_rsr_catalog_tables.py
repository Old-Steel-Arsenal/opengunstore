"""Retiring the local RSR catalog mirror drops its tables and what pointed at them."""
from __future__ import annotations

import unittest

import frappe

from ffl_integrations.patches import drop_rsr_catalog_tables as patch


class DropRsrCatalogTables(unittest.TestCase):
	def test_drops_the_tables_and_saved_reports_and_runs_twice(self):
		for dt in patch.DOCTYPES:
			frappe.db.sql_ddl(f"CREATE TABLE IF NOT EXISTS `tab{dt}` (name varchar(140) primary key)")
		frappe.db.sql(f"insert into `tab{patch.DOCTYPES[0]}` (name) values ('probe')")
		frappe.db.sql("""insert into tabReport (name, report_name, ref_doctype, report_type, is_standard)
			values ('RSR probe report', 'RSR probe report', %s, 'Report Builder', 'No')""",
			patch.DOCTYPES[0])

		patch.execute()
		patch.execute()

		for dt in patch.DOCTYPES:
			self.assertFalse(frappe.db.table_exists(dt, cached=False))
			self.assertFalse(frappe.db.exists("DocType", dt))
		self.assertFalse(frappe.db.exists("Report", "RSR probe report"))
		self.assertTrue(frappe.db.exists("DocType", "RSR Settings"))
