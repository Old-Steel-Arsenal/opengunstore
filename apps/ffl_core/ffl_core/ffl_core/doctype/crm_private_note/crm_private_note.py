"""CRM Private Note: one clerk's own note on a lead or conversation (ffl_core.crm.my_note)."""
from __future__ import annotations

import frappe
from frappe.model.document import Document


class CRMPrivateNote(Document):
	pass


def on_doctype_update():
	# One note per clerk per record: the database refuses a second.
	frappe.db.add_unique("CRM Private Note", ["user", "reference_doctype", "reference_name"],
		constraint_name="unique_user_reference")
