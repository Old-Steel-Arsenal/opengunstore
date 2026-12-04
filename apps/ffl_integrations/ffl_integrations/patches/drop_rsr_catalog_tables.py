"""The RSR catalog now comes from the Data Service (or the local catalog's dc_* tables);
nothing reads the old per-site mirror. Its DocTypes are gone from the code. Migrate's
orphan sweep deletes a DocType record but keeps its table, so drop both here, with the
saved reports, cards, charts and user permissions that pointed at them.

Rows are a copy of RSR's feed, re-derivable from RSR; nothing on the site links to them."""
import frappe

DOCTYPES = ("RSR Catalog Item", "RSR Ship Restriction")
# Site records that name a DocType: they break once it is gone.
REFERENCES = (("Report", "ref_doctype"), ("Number Card", "document_type"),
	("Dashboard Chart", "document_type"), ("User Permission", "allow"))


def execute():
	for dt in DOCTYPES:
		for ref, field in REFERENCES:
			frappe.db.delete(ref, {field: dt})
		if frappe.db.exists("DocType", dt):
			frappe.delete_doc("DocType", dt, force=True, ignore_missing=True, delete_permanently=True)
		frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{dt}`")
