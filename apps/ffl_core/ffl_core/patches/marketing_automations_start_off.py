"""Automatic emails start Off: a Marketing Automation row saved before any code read the table (it was a
placeholder) is set Off, so an upgrade never starts sending mail on a mode nobody chose for the code that
now sends it. A row's ``since`` stays empty until someone sets its mode on Marketing Settings."""
import frappe


def execute():
	if frappe.db.table_exists("Marketing Automation"):
		frappe.db.sql("update `tabMarketing Automation` set mode = 'Off', since = null")
