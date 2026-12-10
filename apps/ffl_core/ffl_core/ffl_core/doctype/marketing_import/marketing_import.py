"""Marketing Import: the Desk's import of a list of contacts (CSV), a form that previews and then imports.
It stores only the file, and only until it is imported (the consent answer and the tags are never
kept); the import itself is ffl_core.api.marketing.import_contacts, the same function every other
import goes through."""
from __future__ import annotations

import frappe
from frappe.model.document import Document

from ffl_core.roles import MARKETING_MANAGER_ROLES

IMPORT = "Marketing Import"


@frappe.whitelist(methods=["POST"])
def forget_file() -> dict:
	"""Remove the list file from the Marketing Import form, once it has been imported.

	The file holds customers' email addresses and has no use after the import: every file attached to
	the form is deleted and the form is left empty.

	Returns:
	    {"removed": how many files were deleted}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	files = frappe.get_all("File", filters={"attached_to_doctype": IMPORT, "attached_to_name": IMPORT}, pluck="name")
	for name in files:
		frappe.delete_doc("File", name, ignore_permissions=True)
	frappe.db.set_single_value(IMPORT, "csv_file", None)
	return {"removed": len(files)}


class MarketingImport(Document):
	def before_save(self):
		# The consent answer and the tags are one import's, on the screen. Stored, the next import would
		# open with the last one's answer already chosen.
		self.agreed = "No"
		self.tags = None
