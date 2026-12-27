"""Remove the hidden POS Invoice field made for an ERPNext that read ``is_created_using_pos`` on every
invoice; the pinned one reads it only where it exists. The column stays, unused."""
from __future__ import annotations

import frappe


def execute():
	frappe.delete_doc_if_exists("Custom Field", "POS Invoice-is_created_using_pos")
