"""Customer sale-receipt email on Sales Invoice / POS Invoice submit.

A receipt says the sale is paid, so a Sales Invoice that still owes at submit (an order on
account, a deposit, a payment link sent) gets none then: ``ffl_receipt_due`` is set on it and
the receipt goes out once it is paid off — from the Payment Entry that does it
(``send_when_paid``), or within the hour for a balance cleared any other way
(``send_paid_off``). An invoice submitted without a receipt on purpose (a membership renewal)
is never marked; an order edit carries the mark to the rebuilt invoice when the buyer stays.

The on_submit hook only ENQUEUES (after the submit commits); the actual template
render + PDF attach + send run in a background task, so a receipt failure can
never slow or roll back the sale.
"""
from __future__ import annotations

import frappe
from frappe.utils import flt

from ffl_core.compliance.channel_invoice import is_channel_mirrored_invoice

_TEMPLATE = "Sale Receipt"

# Customer receipt print format per invoice doctype (firearm-clean: no UOM / In-Words,
# store logo + store address embedded). Falls back to the doctype default if unmapped.
_RECEIPT_PRINT_FORMAT = {"Sales Invoice": "Sales Receipt", "POS Invoice": "POS Receipt"}

DUE = "ffl_receipt_due"
# Paid off: what membership settles with too.
PAID_TOLERANCE = 0.01


def _customer_email(doc) -> str:
	email = (doc.get("contact_email") or "").strip()
	if not email and doc.get("customer"):
		email = (frappe.db.get_value("Customer", doc.get("customer"), "email_id") or "").strip()
	return email


def send_sale_receipt(doc, method=None) -> None:
	"""on_submit hook: queue the receipt email AFTER the submit commits. No-op if
	the customer has no email (avoids enqueuing a job that would do nothing).

	Skip the consolidated Sales Invoice that POS closing creates from the day's
	POS Invoices (``is_consolidated=1``): the POS Invoice already emailed the
	receipt at sale time, so sending again here double-mails the customer. Direct
	(non-POS) Sales Invoices have ``is_consolidated=0`` and still send."""
	# The Edit rebuild (manual_order.update_order) sets this: an edited order must
	# never auto re-email a receipt — a buyer swap would mail buyer B's firearm
	# receipt to buyer A, and any edit would duplicate-mail. Staff re-send the
	# corrected invoice deliberately from the SI. This on_submit hook enqueues
	# in-process during the rebuild's submit, so the in-process flag is reliable.
	if frappe.flags.get("ffl_suppress_sale_receipt"):
		return
	if doc.doctype == "Sales Invoice" and doc.get("is_consolidated"):
		return
	# Channel-mirrored invoices: the marketplace already emailed the buyer their
	# order confirmation at checkout — don't double-mail. Mirrors interstate_tax /
	# customer_tax_exempt, which skip the same invoices. Both channels book the
	# real buyer (with their email) onto the invoice, so without this guard every
	# web and GunBroker sale would send a second, POS-branded receipt. A web
	# order's in-store pickup ticket (a POS Invoice) is the same sale.
	if is_channel_mirrored_invoice(doc):
		return
	# A counter pickup's 4473 ticket (api/counter_pickup): the sale, its price
	# and its receipt all belong to the counter order the ticket links; the
	# ticket itself totals $0. Mailing it would send the buyer a second,
	# POS-branded receipt listing their gun at $0.00.
	if doc.doctype == "POS Invoice" and (doc.get("ffl_counter_order") or "").strip():
		return
	# Marked whether or not an address is on file yet: one may be by the payoff (a payment link).
	if doc.doctype == "Sales Invoice" and not doc.get("is_return") \
			and flt(doc.get("outstanding_amount")) > PAID_TOLERANCE:
		frappe.db.set_value("Sales Invoice", doc.name, DUE, 1, update_modified=False)
		return
	if not _customer_email(doc):
		return
	_enqueue(doc.doctype, doc.name)


def receipt_queued(doc) -> bool:
	"""Did submitting this Sales Invoice queue its receipt? One that owed then is marked DUE and waits."""
	return bool(_customer_email(doc)) and not frappe.flags.get("ffl_suppress_sale_receipt") \
		and not frappe.db.get_value("Sales Invoice", doc.name, DUE)


def _enqueue(doctype: str, name: str) -> None:
	frappe.enqueue(
		"ffl_core.receipts.send_sale_receipt_task",
		queue="long", enqueue_after_commit=True,
		job_id=f"sale_receipt::{doctype}::{name}", deduplicate=True,
		doctype=doctype, name=name,
	)


def send_when_paid(doc, method=None) -> None:
	"""Payment Entry on_submit: the receipt of an order that owed at submit, once this payment
	clears its balance. A deposit sends nothing."""
	if doc.get("payment_type") != "Receive":
		return
	for name in {r.reference_name for r in doc.get("references") or []
			if r.reference_doctype == "Sales Invoice"}:
		si = frappe.db.get_value("Sales Invoice", name, [DUE, "outstanding_amount", "docstatus"],
			as_dict=True)
		if si and si.get(DUE) and si.docstatus == 1 and flt(si.outstanding_amount) <= PAID_TOLERANCE:
			_enqueue("Sales Invoice", name)


def send_paid_off() -> None:
	"""Hourly: receipts for marked invoices whose balance cleared without a Payment Entry
	submit (an advance reconciled, a journal entry)."""
	for name in frappe.get_all("Sales Invoice", filters={DUE: 1, "docstatus": 1,
			"outstanding_amount": ["<=", PAID_TOLERANCE]}, pluck="name", limit=500):
		_enqueue("Sales Invoice", name)


def carry_due(old_si: str, new_si: str) -> None:
	"""An order edit rebuilt ``old_si`` as ``new_si`` for the same buyer: a receipt still owed
	follows it."""
	if frappe.db.get_value("Sales Invoice", old_si, DUE):
		frappe.db.set_value("Sales Invoice", new_si, DUE, 1, update_modified=False)



def _link_email(sales_invoice: str) -> str:
	"""Where the invoice's last payment link went (an address typed when none was on file)."""
	return (frappe.db.get_value("Payment Request", {"reference_doctype": "Sales Invoice",
		"reference_name": sales_invoice, "docstatus": ["!=", 0]}, "email_to",
		order_by="creation desc") or "").strip()

@frappe.task(queue="long", timeout=120)
def send_sale_receipt_task(doctype: str, name: str) -> None:
	"""Render the Sale Receipt template + attach the invoice PDF and email the
	customer. Runs in the background; a failure here is an isolated failed job and
	never affects the already-committed sale."""
	doc = frappe.get_doc(doctype, name)
	due = doc.get(DUE)
	if due:
		# Once: the payment and the hourly pass can both ask.
		if doc.docstatus != 1 or flt(doc.outstanding_amount) > PAID_TOLERANCE:
			return
		frappe.db.set_value(doctype, name, DUE, 0, update_modified=False)
	email = _customer_email(doc) or (_link_email(name) if due else "")
	if not email:
		return
	template = frappe.get_doc("Email Template", _TEMPLATE)
	context = {"doc": doc, "customer_name": doc.get("customer_name") or doc.get("customer")}
	body = template.response_html if template.use_html else template.response
	frappe.sendmail(
		recipients=[email],
		subject=frappe.render_template(template.subject, context),
		message=frappe.render_template(body, context),
		reference_doctype=doctype,
		reference_name=name,
		attachments=[frappe.attach_print(
			doctype, name,
			print_format=_RECEIPT_PRINT_FORMAT.get(doctype) or doc.meta.default_print_format or "Standard",
			lang="en")],
		now=False,
	)
