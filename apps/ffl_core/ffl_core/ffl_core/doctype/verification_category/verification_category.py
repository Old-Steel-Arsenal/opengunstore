"""Verification Category — a kind of proof the store checks (Military, Law Enforcement, Medical).
Rules: ``ffl_core.verification``."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class VerificationCategory(Document):
	def validate(self):
		if cint(self.valid_days) <= 0:
			frappe.throw(_("Set how many days a verification stays valid (more than 0)."))
