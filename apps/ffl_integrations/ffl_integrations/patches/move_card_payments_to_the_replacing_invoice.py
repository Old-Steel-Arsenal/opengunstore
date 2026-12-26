"""Move card charge records off invoices that an order edit cancelled, to the invoice their payment pays now.

An edit used to leave the record on the cancelled invoice, where Card refund cannot find it. Only a
charge whose Payment Entry is applied in full to one submitted invoice moves: when an edit already
refunded part of it, giving the rest back needs a person to look at it. A rerun changes nothing.
"""
from __future__ import annotations

import frappe


def execute() -> None:
	for row in frappe.db.sql("""select card.name, card.sales_invoice old, max(ref.reference_name) new
			from `tabCard Terminal Payment` card
			join `tabSales Invoice` old on old.name = card.sales_invoice and old.docstatus = 2
			join `tabPayment Entry` pe on pe.name = card.payment_entry and pe.docstatus = 1
				and abs(pe.unallocated_amount) < 0.005
			join `tabPayment Entry Reference` ref on ref.parent = pe.name
			left join `tabSales Invoice` new on new.name = ref.reference_name
				and ref.reference_doctype = 'Sales Invoice' and new.docstatus = 1 and new.is_return = 0
			where card.status in ('CHARGED', 'REFUNDED')
			group by card.name, card.sales_invoice
			having count(distinct ref.reference_name) = 1 and sum(new.name is null) = 0""", as_dict=True):
		frappe.db.set_value("Card Terminal Payment", row.name, {"sales_invoice": row.new,
			"origin_invoice": row.old}, update_modified=False)
		frappe.get_doc("Card Terminal Payment", row.name).add_comment("Comment",
			f"Moved from {row.old} to {row.new}: the order was edited.")
