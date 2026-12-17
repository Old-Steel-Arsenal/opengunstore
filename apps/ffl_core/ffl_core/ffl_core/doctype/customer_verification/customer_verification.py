"""Customer Verification — one check of a customer's proof. Rules: ``ffl_core.verification``.

Made only through ``ffl_core.verification.verify_customer``: who verified, the day and the
valid-until day are the system's, never typed. Kept as made; the only change is a manager's
revoke (``revoke_verification``).
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document


class CustomerVerification(Document):
	def validate(self):
		if self.is_new():
			if not self.flags.via_verification:
				frappe.throw(_("Verify a customer from the Customer form."))
			return
		before = self.get_doc_before_save()
		revoke = ("revoked", "revoked_by", "revoked_on", "revoke_reason")
		if before and any(self.get(f.fieldname) != before.get(f.fieldname) for f in self.meta.fields
				if f.fieldname not in revoke and not f.fetch_from):
			frappe.throw(_("A verification is kept as made. Revoke it and verify again."))
		if before and any(self.get(f) != before.get(f) for f in revoke) and not self.flags.via_verification:
			frappe.throw(_("Revoke a verification from the Customer form."))

	def on_trash(self):
		frappe.throw(_("A verification is kept. Revoke it instead."))
