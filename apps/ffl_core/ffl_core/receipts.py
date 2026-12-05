"""Customer sale-receipt email on Sales Invoice / POS Invoice submit.

A receipt says the sale is paid, so a Sales Invoice that still owes at submit (an order on
account, a deposit, a payment link sent) gets none then: it is marked pending and the receipt
goes out from the Payment Entry that pays it off (``send_when_paid``). An invoice submitted
without a receipt on purpose (an order edit, a membership renewal) is never marked.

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

# lazy: the pending mark lives in the cache (Redis) for 60 days; a cache wiped in between loses
# that invoice's receipt at payoff (staff can still send the invoice). Upgrade: a field on the SI.
_PENDING_KEY = "ffl_receipt_when_paid::{0}"
_PENDING_SECONDS = 60 * 24 * 3600
_EPS = 0.005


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
	if not _customer_email(doc):
		return
	if doc.doctype == "Sales Invoice" and not doc.get("is_return") \
			and (doc.get("outstanding_amount") or 0) > _EPS:
		frappe.cache.set_value(_PENDING_KEY.format(doc.name), 1, expires_in_sec=_PENDING_SECONDS)
		return
	_enqueue(doc.doctype, doc.name)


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
		key = _PENDING_KEY.format(name)
		if not frappe.cache.get_value(key):
			continue
		if flt(frappe.db.get_value("Sales Invoice", name, "outstanding_amount")) > _EPS:
			continue
		frappe.cache.delete_value(key)
		_enqueue("Sales Invoice", name)


@frappe.task(queue="long", timeout=120)
def send_sale_receipt_task(doctype: str, name: str) -> None:
	"""Render the Sale Receipt template + attach the invoice PDF and email the
	customer. Runs in the background; a failure here is an isolated failed job and
	never affects the already-committed sale."""
	doc = frappe.get_doc(doctype, name)
	email = _customer_email(doc)
	if not email:
		return
	# Once per sale: the payoff and a membership's own send can both ask.
	if frappe.db.exists("Email Queue", {"reference_doctype": doctype, "reference_name": name,
			"status": ["!=", "Error"]}):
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
