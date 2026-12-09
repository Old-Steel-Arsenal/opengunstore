"""Marketing Import: the Desk's import of a list of contacts (CSV), a form that previews and then imports.
It stores only the file, the consent answer and the tags; the import itself is
ffl_core.api.marketing.import_contacts, the same function every other import goes through."""
from __future__ import annotations

from frappe.model.document import Document


class MarketingImport(Document):
	pass
