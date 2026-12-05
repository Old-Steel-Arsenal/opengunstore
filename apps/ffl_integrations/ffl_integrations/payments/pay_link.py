"""Payment links: a customer pays a Sales Invoice on the card processor's own payment page.

ERPNext's Payment Request is the record and sends the email; this module gives it a link that
works with whichever card processor the store runs. It needs nothing from a processor beyond the
hosted-page half of the :class:`~ffl_integrations.payments.base.CardProcessor` contract
(``supports_keyed_entry`` / ``start_keyed_charge`` / ``keyed_page`` / ``poll`` / ``cancel``), so a
processor that implements it takes payment links with no change here.

* **Send** — submitting an Inward Payment Request against a Sales Invoice (``on_validate``,
  a Payment Request ``validate`` doc_event, because ERPNext sends the email in ``before_submit``)
  addresses it to the customer (the invoice contact, else the customer's primary contact, else
  the customer's email; never the clerk who made it) and puts ``/pay#t=<token>`` in it. The token
  is 256 random bits; only its sha256 is kept, with an expiry :data:`LINK_DAYS` days out.
* **Pay** — the page ``/pay`` (``www/pay.*``) reads the token from the fragment (kept out of
  access logs and Referer headers) and calls the two Guest endpoints below. Paying starts a keyed
  charge on the invoice through the counter's own path (``api.start_sales_invoice_charge``): one
  Card Terminal Payment row, tagged with the Payment Request, and the processor's page. The
  processor sends the browser back to ``/pay``.
* **Record** — the outcome is read from the processor, never from the redirect: when the page
  loads again, and every ten minutes (``sweep``) for a customer who closed the window. An
  approval books the Payment Entry exactly as a counter charge does, and the Payment Request
  follows the money (``_sync_request``).
"""
from __future__ import annotations

import hashlib
import re
import secrets

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, flt, fmt_money, get_url, getdate, nowdate

from ffl_core.store_identity import company_brand
from ffl_core.utils import atomic, commit, guest_job_elevated

LINK_DAYS = 14  # lazy: one fixed validity for every store; a Payments page setting when one asks
PAGE = "/pay"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
REQUEST = "Payment Request"
SALES_INVOICE = "Sales Invoice"


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _applies(doc) -> bool:
	return doc.payment_request_type == "Inward" and doc.reference_doctype == SALES_INVOICE \
		and not doc.payment_gateway


def customer_email(sales_invoice: str) -> str:
	"""Where the customer gets the link: the invoice's contact, else the customer's primary
	contact, else the email on the customer record. "" when none has one."""
	inv = frappe.db.get_value(SALES_INVOICE, sales_invoice, ["contact_email", "contact_person",
		"customer"], as_dict=True) or frappe._dict()
	if inv.contact_email:
		return inv.contact_email
	if inv.contact_person:
		email = frappe.db.get_value("Contact", inv.contact_person, "email_id")
		if email:
			return email
	if not inv.customer:
		return ""
	cust = frappe.db.get_value("Customer", inv.customer, ["customer_primary_contact", "email_id"],
		as_dict=True) or frappe._dict()
	primary = frappe.db.get_value("Contact", cust.customer_primary_contact, "email_id") \
		if cust.customer_primary_contact else None
	return primary or cust.email_id or ""


def on_validate(doc, method=None):
	"""Payment Request validate: address it to the customer, and on submit give it a link."""
	if not _applies(doc):
		return
	inv = frappe.db.get_value(SALES_INVOICE, doc.reference_name, ["owner", "customer_name"],
		as_dict=True) or frappe._dict()
	# ERPNext fills email_to with the invoice's owner when the invoice has no contact.
	if not doc.email_to or doc.email_to == inv.owner:
		doc.email_to = customer_email(doc.reference_name) or doc.email_to
	if doc.get("_action") != "submit":
		return
	from ffl_integrations.payments import registry

	p = registry.active_processor()
	if not (p and p.supports_keyed_entry()):
		frappe.throw(_("Payment links need a card processor with its payment page set up "
			"(Settings → Payments)."))
	if not (doc.mute_email or doc.flags.mute_email) and (not doc.email_to or doc.email_to == inv.owner):
		frappe.throw(_("{0} has no email address. Add one to the customer or type it in To."
			).format(inv.customer_name or doc.party))
	token = secrets.token_urlsafe(32)
	doc.pay_link_hash = _hash(token)
	doc.pay_link_expires = add_days(nowdate(), LINK_DAYS)
	doc.payment_url = get_url(f"{PAGE}#t={token}")


# ------------------------------------------------------------------ the customer's page (Guest)


def _by_token(token):
	"""The Payment Request this token opens, or throw one message for every bad token."""
	name = frappe.db.get_value(REQUEST, {"pay_link_hash": _hash(token), "docstatus": 1}, "name") \
		if isinstance(token, str) and _TOKEN_RE.match(token) else None
	if not name:
		frappe.throw(_("This payment link is not valid."), title=_("Payment link"))
	return frappe.get_doc(REQUEST, name)


def _state(pr) -> str:
	"""paid | expired | void | open."""
	outstanding = flt(frappe.db.get_value(SALES_INVOICE, pr.reference_name, "outstanding_amount"))
	if pr.status == "Paid" or outstanding <= 0.01:
		return "paid"
	if pr.status == "Cancelled" or frappe.db.get_value(SALES_INVOICE, pr.reference_name,
			"docstatus") != 1:
		return "void"
	if pr.pay_link_expires and getdate(pr.pay_link_expires) < getdate(nowdate()):
		return "expired"
	return "open"


def _amount(pr) -> float:
	"""What the link takes now: the request's balance, never more than the invoice owes."""
	outstanding = flt(frappe.db.get_value(SALES_INVOICE, pr.reference_name, "outstanding_amount"))
	asked = flt(pr.outstanding_amount) if pr.outstanding_amount is not None else flt(pr.grand_total)
	return flt(min(asked or outstanding, outstanding), 2)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=3600)
@rate_limit(key="token", limit=60, seconds=3600)
def load(token: str) -> dict:
	"""What the payment page shows for a link (Guest).

	Records the outcome of a payment the customer just made on the card processor's page (read
	from the processor, never from the redirect). Every invalid link gets the same error.

	Args:
	    token: The token from the link's ``#t=`` fragment.

	Returns:
	    {"store_name", "invoice", "amount" (formatted), "state": open | paid | expired | void}.
	"""
	pr = _by_token(token)
	settle(pr.name)
	pr.reload()
	return {"store_name": company_brand(pr.company).get("name") or "", "invoice": pr.reference_name,
		"amount": fmt_money(_amount(pr), currency=pr.currency), "state": _state(pr)}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=300, seconds=3600)
@rate_limit(key="token", limit=30, seconds=3600)
def start(token: str) -> dict:
	"""Open the card processor's payment page for a link (Guest).

	Starts a keyed charge on the invoice for the request's balance, or hands back the page of
	the charge this link already started.

	Args:
	    token: The token from the link's ``#t=`` fragment.

	Returns:
	    {"url": the processor's payment page} or {"state": paid | expired | void}.
	"""
	from ffl_integrations.payments import api, registry

	pr = _by_token(token)
	settle(pr.name)
	pr.reload()
	state = _state(pr)
	if state != "open":
		return {"state": state}
	p = registry.active_processor()
	if not (p and p.supports_keyed_entry()):
		frappe.throw(_("Online payment is not available. Please contact the store."))
	# The charge runs through the counter's money path, which books as a signed-in user would.
	with guest_job_elevated():
		out = api.start_sales_invoice_charge(pr.reference_name, amount=_amount(pr), keyed=1,
			pay_link={"payment_request": pr.name, "return_path": PAGE})
	if out.get("keyed_url"):
		return {"url": out["keyed_url"]}
	_sync_request(pr.name)
	return {"state": _state(frappe.get_doc(REQUEST, pr.name))}


# ------------------------------------------------------------------ recording the outcome


def settle(payment_request: str, cancel_expired: bool = False) -> None:
	"""Read every charge this link started that is still open from its processor, and record
	an approval or a decline. A charge the processor holds no answer for stays open; with
	``cancel_expired`` (the sweep), one on a link past its expiry is cancelled."""
	from ffl_integrations.payments import api
	from ffl_integrations.payments.registry import LEGACY_PROCESSOR

	rows = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request,
		"status": "IN_PROGRESS"}, fields=api._TP_FIELDS)
	if not rows:
		return
	expires = frappe.db.get_value(REQUEST, payment_request, "pay_link_expires")
	stale = cancel_expired and bool(expires) and getdate(expires) < getdate(nowdate())
	gateway = api._gateways()
	with guest_job_elevated():
		for row in rows:
			p = gateway(row.processor or LEGACY_PROCESSOR)
			res = p.poll(row.instruction_id)
			if api._still_on_device(res):
				if not stale:
					continue
				try:
					res = p.cancel(row.instruction_id)
				except frappe.ValidationError:
					continue        # the processor already holds an answer: the next pass records it
			api._settle_terminal_payment(p, res, row)
	_sync_request(payment_request)


def _sync_request(payment_request: str) -> None:
	"""The request's balance and status after the charges its link took."""
	from ffl_integrations.payments import api

	pr = frappe.db.get_value(REQUEST, payment_request, ["grand_total", "status"], as_dict=True)
	if not pr or pr.status == "Cancelled":
		return
	paid = sum(flt(r.amount) for r in frappe.get_all(api.TERMINAL_PAYMENT,
		filters={"payment_request": payment_request, "status": "CHARGED"}, fields=["amount"]))
	if not paid:
		return
	left = max(flt(pr.grand_total) - paid, 0)
	frappe.db.set_value(REQUEST, payment_request, {"outstanding_amount": left,
		"status": "Paid" if left <= 0.01 else "Partially Paid"}, update_modified=False)


def sweep() -> None:
	"""Scheduled: record what customers paid on links whose window they closed before coming
	back, and cancel the charges of expired links that were never paid."""
	from ffl_integrations.payments import api

	names = {r.payment_request for r in frappe.get_all(api.TERMINAL_PAYMENT,
		filters={"payment_request": ["is", "set"], "status": "IN_PROGRESS"},
		fields=["payment_request"])}
	for name in sorted(names):
		try:
			with atomic(f"pay link {name}"):
				settle(name, cancel_expired=True)
			commit()  # one link's money facts must not ride on the next one's
		except Exception:
			frappe.log_error(title=f"Payment link {name}: could not record the charge",
				message=frappe.get_traceback())
