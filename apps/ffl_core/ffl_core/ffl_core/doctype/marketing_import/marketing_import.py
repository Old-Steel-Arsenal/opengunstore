"""Marketing Import: the Desk's import of a list of contacts (CSV), a form that previews and then imports.
It stores only the file (the consent answer and the tags are never kept); the import itself is
ffl_core.api.marketing.import_contacts, the same function every other import goes through."""
from __future__ import annotations

from frappe.model.document import Document


class MarketingImport(Document):
	def before_save(self):
		# The consent answer and the tags are one import's, on the screen. Stored, the next import would
		# open with the last one's answer already chosen.
		self.agreed = "No"
		self.tags = None
