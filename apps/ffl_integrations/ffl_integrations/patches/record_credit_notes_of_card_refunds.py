"""Record on each card charge the credit notes its refunds made (Card refund, type Return).

Cancel Order reads them there to leave out what the card already got back. Refunds made before the
field existed name the invoice only in the credit note's remarks: the one the card was charged on, which
an order edit since may have replaced. A rerun writes the same names.
"""
from __future__ import annotations

import frappe


def execute() -> None:
	for card in frappe.get_all("Card Terminal Payment", filters={"refunded_amount": [">", 0],
			"sales_invoice": ["is", "set"], "credit_notes": ["is", "not set"]},
			fields=["name", "sales_invoice", "origin_invoice"]):
		notes = frappe.get_all("Sales Invoice", filters={"is_return": 1, "docstatus": 1},
			or_filters=[["remarks", "like", f"Card refund on {invoice}: %"]
				for invoice in (card.sales_invoice, card.origin_invoice) if invoice], pluck="name", order_by="creation asc")
		if notes:
			frappe.db.set_value("Card Terminal Payment", card.name, "credit_notes", "\n".join(notes),
				update_modified=False)
