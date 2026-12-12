"""A campaign is named by staff (``title``) and keyed from that name. Campaigns made before keep their key and
are named by it."""
import frappe


def execute():
	frappe.db.sql("update `tabMarketing Campaign` set title = name where ifnull(title, '') = ''")
