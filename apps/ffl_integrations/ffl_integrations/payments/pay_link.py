"""Payment links: a customer pays a Sales Invoice on the card processor's own payment page.

ERPNext's Payment Request is the record; this module gives it a link (and the store's own email) that
works with whichever card processor the store runs. It needs nothing from a processor beyond the
hosted-page half of the :class:`~ffl_integrations.payments.base.CardProcessor` contract
(``supports_keyed_entry`` / ``start_keyed_charge`` / ``keyed_page`` / ``poll`` / ``cancel``), so a
processor that implements it takes payment links with no change here.

* **Send** — submitting an Inward Payment Request against a Sales Invoice (``on_validate``,
  a Payment Request ``validate`` doc_event, so ERPNext's own email in ``before_submit`` is muted;
  ``on_submit`` queues the store's, ``send_link_email``) addresses it to the customer (the invoice contact, else the customer's primary contact, else
  the customer's email; never the clerk who made it) and puts ``/pay#t=<token>`` in it. The token
  is 256 random bits, looked up by its sha256 and good for :data:`LINK_DAYS` days. The link itself
  stays in ``payment_url`` (ERPNext's Resend Payment Email sends it again, in ERPNext's own
  wording), so whoever can read the request can
  open it — as the customer can.
* **Pay** — the page ``/pay`` (``www/pay.*``) reads the token from the fragment (kept out of
  access logs and Referer headers) and calls the two Guest endpoints below. Paying starts a keyed
  charge on the invoice through the counter's own path (``api.start_sales_invoice_charge``): one
  Card Terminal Payment row, tagged with the Payment Request, and the processor's page. The
  processor sends the browser back to ``/pay``.
* **Record** — the outcome is read from the processor, never from the redirect: when the page
  loads again, and every ten minutes (``sweep``) for a customer who closed the window. An
  approval books the Payment Entry exactly as a counter charge does, and the Payment Request
  follows the money (``_sync_request``). A page left open holds the invoice's card charge, so the
  sweep cancels a link charge still open after :data:`OPEN_MINUTES`.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, add_to_date, flt, fmt_money, get_url, getdate, now_datetime, nowdate

from ffl_core.store_identity import company_brand
from ffl_core.utils import commit, guest_job_elevated

LINK_DAYS = 14  # lazy: one fixed validity for every store; a Payments page setting when one asks
PAGE = "/pay"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
REQUEST = "Payment Request"
SALES_INVOICE = "Sales Invoice"
OPEN_MINUTES = 60
# A link charge cancelled for sitting open can still be submitted on the processor's page; it is
# looked up again for this long.
LATE_DAYS = 2
# A counter charge this old whose screen never read the answer is read by the sweep.
COUNTER_MINUTES = 5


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
	# ERPNext fills email_to with the invoice's owner when the invoice has no contact. An
	# address the sender typed (send_payment_link) stands, even when it is the owner's.
	typed = bool(doc.flags.pay_link_typed)
	if not typed and (not doc.email_to or doc.email_to == inv.owner):
		doc.email_to = customer_email(doc.reference_name) or doc.email_to
	if doc.get("_action") != "submit":
		return
	from ffl_integrations.payments import registry

	p = registry.active_processor()
	if not (p and p.supports_keyed_entry()):
		frappe.throw(_("Payment links need a card processor with its payment page set up "
			"(Settings → Payments)."))
	if not (doc.mute_email or doc.flags.mute_email) and (
			not doc.email_to or (not typed and doc.email_to == inv.owner)):
		frappe.throw(_("{0} has no email address. Type one in, or add one to the customer."
			).format(inv.customer_name or doc.party))
	token = secrets.token_urlsafe(32)
	doc.pay_link_hash = _hash(token)
	doc.pay_link_expires = add_days(nowdate(), LINK_DAYS)
	doc.payment_url = get_url(f"{PAGE}#t={token}")
	# The store's own email (on_submit below) instead of ERPNext's generic one.
	if not (doc.mute_email or doc.flags.mute_email):
		doc.flags.mute_email = True
		doc.flags.pay_link_mail = True


def on_submit(doc, method=None):
	"""Payment Request on_submit: email the customer their link once the submit commits."""
	if doc.flags.pay_link_mail:
		_queue_link_email(doc.name)


def _queue_link_email(payment_request: str) -> None:
	frappe.enqueue("ffl_integrations.payments.pay_link.send_link_email", queue="long",
		enqueue_after_commit=True, payment_request=payment_request)


def send_link_email(payment_request: str) -> None:
	"""The store's payment link email, with the invoice attached (rendered when it is sent,
	like the receipts in ffl_core.receipts) and a Communication on the invoice's timeline.
	Runs as a background job; a failure is logged with the request and the invoice."""
	pr = frappe.get_doc(REQUEST, payment_request)
	if pr.docstatus != 1 or pr.status != "Requested" or not (pr.email_to and pr.payment_url):
		return
	try:
		_send_link_email(pr)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=f"Payment link email not sent: {pr.name} ({pr.reference_name})",
			reference_doctype=REQUEST, reference_name=pr.name)
		frappe.db.commit()


def _send_link_email(pr) -> None:
	from ffl_core.receipts import _RECEIPT_PRINT_FORMAT

	brand = company_brand(pr.company).get("name") or ""
	amount = fmt_money(pr.grand_total, currency=pr.currency)
	esc = frappe.utils.escape_html
	hello = _("Hello {0},").format(esc(pr.party_name)) if pr.party_name else _("Hello,")
	subject = _("Payment request from {0}: {1}").format(brand, amount)
	message = (f"<p>{hello}</p>"
		f"<p>{esc(_('{0} has requested {1} for invoice {2}.').format(brand, amount, pr.reference_name))}</p>"
		f'<p><a href="{esc(pr.payment_url)}" style="display:inline-block;padding:12px 24px;'
		f'background:#111;color:#fff;border-radius:6px;text-decoration:none">'
		f"{esc(_('Pay {0}').format(amount))}</a></p>"
		f"<p>{esc(_('This link works until {0}.').format(frappe.utils.formatdate(pr.pay_link_expires, 'MMMM d, yyyy')))}</p>")
	comm = frappe.get_doc({"doctype": "Communication", "communication_type": "Communication",
		"communication_medium": "Email", "sent_or_received": "Sent", "subject": subject,
		"content": message, "recipients": pr.email_to, "reference_doctype": SALES_INVOICE,
		"reference_name": pr.reference_name}).insert(ignore_permissions=True)
	q = frappe.sendmail(
		recipients=[pr.email_to],
		subject=subject,
		message=message,
		reference_doctype=REQUEST,
		reference_name=pr.name,
		communication=comm.name,
		attachments=[frappe.attach_print(SALES_INVOICE, pr.reference_name, lang="en",
			print_format=_RECEIPT_PRINT_FORMAT.get(SALES_INVOICE)
				or frappe.get_meta(SALES_INVOICE).default_print_format or "Standard")],
		now=False,
	)
	# Out now, not at the next queue flush (every few minutes, and never for a mail younger than
	# ten seconds). send() commits the queued mail before it claims it; a failure stays queued
	# and the flush retries it.
	if q:
		q.send()


def cancel_with_invoice(doc, method=None):
	"""Sales Invoice before_cancel: cancel its submitted Payment Requests, so cancelling an order
	is never refused for a link the customer was sent (ERPNext refuses one with linked
	documents). What a link's page took is recorded first, and while the customer may still be
	paying on it the cancel is refused. A request ERPNext will not cancel (a Paid one whose
	payment still stands) is left for that check to name. An order edit (cancel and rebuild)
	says so, since the rebuilt invoice has no link."""
	names = frappe.get_all(REQUEST, filters={"reference_doctype": SALES_INVOICE,
		"reference_name": doc.name, "docstatus": 1}, fields=["name", "pay_link_hash", "status"])
	for r in names:
		if r.pay_link_hash and r.status in ("Requested", "Partially Paid"):
			settle(r.name)
			if _page_may_pay(r.name):
				frappe.throw(_("The customer has the payment link of {0} open. Try again in about "
					"an hour.").format(r.name))
	voided = []
	for r in names:
		pr = frappe.get_doc(REQUEST, r.name)
		if pr.status == "Cancelled":
			continue
		pr.flags.ignore_permissions = True
		try:
			with _savepoint():
				pr.cancel()
		except frappe.ValidationError:
			frappe.clear_last_message()
			continue
		if r.pay_link_hash and r.status in ("Requested", "Partially Paid"):
			voided.append(r.name)
	if voided and doc.flags.get("ffl_edit_carry_forward"):
		frappe.msgprint(_("The payment link was cancelled with the edit ({0}). Send a new one.").format(
			", ".join(voided)), alert=True, indicator="orange")


@contextmanager
def _savepoint():
	sp = f"pay_link_{frappe.generate_hash(length=8)}"
	frappe.db.savepoint(sp)
	try:
		yield
	except Exception:
		frappe.db.rollback(save_point=sp)
		raise


# ------------------------------------------------------------------ sending from the counter


@contextmanager
def _as_store():
	"""ERPNext gives Payment Request to the accounts roles only; a clerk sends a link through
	the endpoint below, which runs the request as Administrator and files it under the clerk.
	``frappe.set_user`` empties the session in place, and the request saves the session after
	the response, so the clerk's sid and session data are put back as they were."""
	session = frappe.local.session
	user, sid, data = session.user, session.sid, session.data
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(user)
		session.sid, session.data = sid, data


@frappe.whitelist()
def recipient(sales_invoice: str) -> dict:
	"""Where a payment link for this invoice goes by default.

	Args:
	    sales_invoice: The Sales Invoice.

	Returns:
	    {"email": the customer's address ("" when none is on file), "available": whether the
	    store's card processor can take a payment link}.
	"""
	from ffl_integrations.payments import api, registry

	api._check_perm()
	frappe.has_permission(SALES_INVOICE, "read", sales_invoice, throw=True)

	p = registry.active_processor()
	return {"email": customer_email(sales_invoice), "available": bool(p and p.supports_keyed_entry())}


@frappe.whitelist(methods=["POST"])
def send_payment_link(sales_invoice: str, amount=None, email: str | None = None) -> dict:
	"""Email the customer a link to pay a counter order by card on the processor's page.

	Creates and submits a Payment Request for the invoice; the store's email goes out right after. The links
	this invoice already has are read from the processor first, then cancelled, so the customer
	only ever holds one; while one of their pages may still take a card, nothing is sent. A typed
	address is also saved on a customer who has none, unless it is a staff member's.

	Args:
	    sales_invoice: Submitted Sales Invoice with an outstanding balance.
	    amount: What the link asks for (blank = the whole balance; less = a deposit).
	    email: Where to send it (blank = the customer's email on file).

	Returns:
	    {"payment_request", "email_to", "amount", "expires"}.
	"""
	from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

	from ffl_core.api.manual_order import _remember_customer_email
	from ffl_integrations.payments import api

	api._check_perm()
	frappe.has_permission(SALES_INVOICE, "read", sales_invoice, throw=True)
	# The links this invoice already has: record whatever their pages took before replacing them.
	old = frappe.get_all(REQUEST, filters={"reference_doctype": SALES_INVOICE,
		"reference_name": sales_invoice, "docstatus": 1, "payment_gateway": ["is", "not set"],
		"status": ["in", ["Requested", "Partially Paid"]]}, pluck="name")
	for name in old:
		settle(name)
	frappe.db.get_value(SALES_INVOICE, sales_invoice, "name", for_update=True)
	si = frappe.db.get_value(SALES_INVOICE, sales_invoice, ["docstatus", "outstanding_amount",
		"customer"], as_dict=True) or frappe._dict()
	if si.docstatus != 1:
		frappe.throw(_("{0} is not a submitted invoice.").format(sales_invoice))
	for name in old:
		if _page_may_pay(name):
			frappe.throw(_("The customer has the payment link of {0} open. Try again in about "
				"an hour.").format(name))
	amt = api._charge_amount(sales_invoice, si.outstanding_amount, amount)
	email = (email or "").strip()
	if email:
		email = frappe.utils.validate_email_address(email, throw=True)
	user = frappe.session.user
	with _as_store():
		for name in old:
			if frappe.db.get_value(REQUEST, name, "status") in ("Requested", "Partially Paid"):
				frappe.get_doc(REQUEST, name).cancel()
		for draft in frappe.get_all(REQUEST, filters={"reference_doctype": SALES_INVOICE,
				"reference_name": sales_invoice, "docstatus": 0,
				"payment_gateway": ["is", "not set"]}, pluck="name"):
			frappe.delete_doc(REQUEST, draft, ignore_permissions=True)
		pr = make_payment_request(dt=SALES_INVOICE, dn=sales_invoice, recipient_id=email or None,
			return_doc=1)
		pr.grand_total = amt
		if email:
			pr.email_to = email
			pr.flags.pay_link_typed = True
		pr.flags.ignore_permissions = True
		if pr.is_new():
			pr.insert()
		pr.submit()
	frappe.db.set_value(REQUEST, pr.name, "owner", user, update_modified=False)   # who sent it
	# A staff address (sending a test link to oneself) is never saved on the customer.
	if email and si.customer and not frappe.db.exists("User", {"email": email, "user_type": "System User"}):
		_remember_customer_email(si.customer, email)
	return {"payment_request": pr.name, "email_to": pr.email_to, "amount": flt(pr.grand_total),
		"expires": str(pr.pay_link_expires)}


def _page_may_pay(payment_request: str) -> bool:
	"""The customer may still pay on this link's page: a charge is open, or was cancelled so
	recently that the processor's page could still be up (the window the counter also waits)."""
	from ffl_integrations.payments import api

	for row in frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request,
			"status": ["in", ["IN_PROGRESS", "CANCELED"]]}, fields=["name"]):
		if api._link_page_open(row):
			return True
	return bool(frappe.db.exists(api.TERMINAL_PAYMENT, {"payment_request": payment_request,
		"status": "IN_PROGRESS"}))


# ------------------------------------------------------------------ the customer's page (Guest)

UNAVAILABLE = "Online payment is not available. Please contact the store."


def _by_token(token):
	"""The Payment Request this token opens, or throw one message for every bad token."""
	name = frappe.db.get_value(REQUEST, {"pay_link_hash": _hash(token), "docstatus": ["in", [1, 2]]},
		"name") if isinstance(token, str) and _TOKEN_RE.match(token) else None
	if not name:
		frappe.throw(_("This payment link is not valid."), title=_("Payment link"))
	return frappe.get_doc(REQUEST, name)


def _state(pr) -> str:
	"""paid | void | expired | open."""
	si = frappe.db.get_value(SALES_INVOICE, pr.reference_name, ["outstanding_amount", "docstatus"],
		as_dict=True) or frappe._dict()
	if pr.docstatus == 2 or si.docstatus != 1:
		return "void"
	if pr.status == "Paid" or flt(si.outstanding_amount) <= 0.01 or _unbooked(pr.name):
		return "paid"
	if pr.pay_link_expires and getdate(pr.pay_link_expires) < getdate(nowdate()):
		return "expired"
	return "open"


def _unbooked(payment_request: str) -> bool:
	"""A link charge the processor captured whose Payment Entry is not booked yet (the booking
	failed and the store was alerted): the customer has paid and is never asked again."""
	from ffl_integrations.payments import api

	return bool(frappe.db.exists(api.TERMINAL_PAYMENT, {"payment_request": payment_request,
		"status": "CHARGED", "payment_entry": ["is", "not set"]}))


def _amount(pr) -> float:
	"""What the link takes now: the request's balance, never more than the invoice owes."""
	outstanding = flt(frappe.db.get_value(SALES_INVOICE, pr.reference_name, "outstanding_amount"))
	asked = flt(pr.outstanding_amount) if pr.outstanding_amount is not None else flt(pr.grand_total)
	return flt(min(asked or outstanding, outstanding), 2)


def _last_charge(payment_request: str) -> str:
	"""declined | "" — whether the link's latest charge was declined, for the page."""
	from ffl_integrations.payments import api

	last = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request},
		fields=["status"], order_by="creation desc", limit=1)
	return "declined" if last and last[0].status == "DECLINED" else ""


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=3600)
@rate_limit(key="token", limit=60, seconds=3600, ip_based=False)
def load(token: str) -> dict:
	"""What the payment page shows for a link (Guest).

	Records the outcome of a payment the customer just made on the card processor's page (read
	from the processor, never from the redirect). Every invalid link gets the same error.

	Args:
	    token: The token from the link's ``#t=`` fragment.

	Returns:
	    {"store_name", "invoice", "amount" (formatted), "state": open | paid | expired | void,
	    "charge": "declined" when the link's latest card charge was, else ""}.
	"""
	pr = _by_token(token)
	_settle_for_page(pr)
	state = _state(pr)
	return {"store_name": company_brand(pr.company).get("name") or "", "invoice": pr.reference_name,
		"amount": fmt_money(_amount(pr), currency=pr.currency), "state": state,
		"charge": _last_charge(pr.name) if state == "open" else ""}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=300, seconds=3600)
@rate_limit(key="token", limit=30, seconds=3600, ip_based=False)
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
	_settle_for_page(pr)
	state = _state(pr)
	if state != "open":
		return {"state": state}
	p = registry.active_processor()
	if not (p and p.supports_keyed_entry()):
		frappe.throw(_(UNAVAILABLE))
	# The charge runs through the counter's money path, which books as a signed-in user would.
	# Its refusals are written for staff: the customer gets one plain answer.
	try:
		with guest_job_elevated():
			out = api.start_sales_invoice_charge(pr.reference_name, amount=_amount(pr), keyed=1,
				pay_link={"payment_request": pr.name, "return_path": PAGE})
	except frappe.ValidationError:
		frappe.log_error(title=f"Payment link {pr.name}: could not open the payment page",
			message=frappe.get_traceback(), defer_insert=True)
		frappe.clear_messages()
		frappe.throw(_(UNAVAILABLE))
	if out.get("keyed_url"):
		return {"url": out["keyed_url"]}
	_sync_request(pr.name)
	return {"state": _state(frappe.get_doc(REQUEST, pr.name))}


def _settle_for_page(pr) -> None:
	"""settle() for the customer's page: a charge that cannot be recorded here is left to the
	sweep and the store (its message is written for staff)."""
	if pr.docstatus != 1:
		return
	try:
		settle(pr.name)
		frappe.clear_messages()    # written for staff too (a charge over the balance)
	except frappe.ValidationError:
		frappe.clear_messages()
		frappe.log_error(title=f"Payment link {pr.name}: could not record the charge",
			message=frappe.get_traceback(), defer_insert=True)
	pr.reload()


# ------------------------------------------------------------------ recording the outcome


def settle(payment_request: str, cancel_open: bool = False) -> None:
	"""Read the charges this link started from their processor and record approvals and
	declines. A charge cancelled lately is looked at again (the customer may have submitted the
	page after all). With ``cancel_open`` (the sweep), a charge still open after
	:data:`OPEN_MINUTES`, or on an expired link, is cancelled."""
	from ffl_integrations.payments import api
	from ffl_integrations.payments.registry import LEGACY_PROCESSOR

	fields = api._TP_FIELDS + ["creation"]
	gateway = api._gateways()
	with guest_job_elevated():
		late = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request,
			"status": "CANCELED", "creation": [">", add_to_date(now_datetime(), days=-LATE_DAYS)]},
			fields=fields)
		if late:
			api._reopen_late_keyed(late, gateway, api.TERMINAL_PAYMENT)
		rows = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request,
			"status": "IN_PROGRESS"}, fields=fields)
		expires = frappe.db.get_value(REQUEST, payment_request, "pay_link_expires")
		expired = bool(expires) and getdate(expires) < getdate(nowdate())
		stale_before = add_to_date(now_datetime(), minutes=-OPEN_MINUTES)
		for row in rows:
			p = gateway(row.processor or LEGACY_PROCESSOR)
			res = p.poll(row.instruction_id)
			if api._still_on_device(res):
				if not (cancel_open and (expired or row.creation < stale_before)):
					continue
				try:
					res = p.cancel(row.instruction_id)
				except frappe.ValidationError:
					continue        # the processor already holds an answer: the next pass records it
			api._settle_terminal_payment(p, res, row)
	_sync_request(payment_request)


def _sync_request(payment_request: str) -> None:
	"""The request's balance and status after the charges its link took (a void or refund of
	them included). A request its link never charged is left as ERPNext keeps it."""
	from ffl_integrations.payments import api

	pr = frappe.db.get_value(REQUEST, payment_request, ["grand_total", "status", "docstatus"],
		as_dict=True)
	if not pr or pr.docstatus != 1:
		return
	rows = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": payment_request,
		"status": ["in", ["CHARGED", "VOIDED", "REFUNDED"]]}, fields=["status", "amount", "refunded_amount"])
	if not rows:
		return
	paid = sum(max(flt(r.amount) - flt(r.refunded_amount), 0) for r in rows if r.status != "VOIDED")
	left = max(flt(pr.grand_total) - paid, 0)
	status = "Paid" if left <= 0.01 else ("Partially Paid" if paid > 0 else "Requested")
	frappe.db.set_value(REQUEST, payment_request, {"outstanding_amount": left, "status": status},
		update_modified=False)


def _sweep_counter_charges() -> None:
	"""Terminal and keyed charges with no answer yet. One still open is left to the counter. A saved card's
	charge is not here: its handle is an order reference only Charge saved card may look up."""
	from ffl_integrations.payments import api
	from ffl_integrations.payments.registry import LEGACY_PROCESSOR

	gateway = api._gateways()
	for row in frappe.get_all(api.TERMINAL_PAYMENT, filters={"status": "IN_PROGRESS", "payment_request": ["is", "not set"],
			"saved_card": ["is", "not set"], "creation": ["between", [add_to_date(now_datetime(), days=-LATE_DAYS),
				add_to_date(now_datetime(), minutes=-COUNTER_MINUTES)]]}, fields=api._TP_FIELDS):
		try:
			if not api._integration_ready(processor=row.processor or LEGACY_PROCESSOR):
				continue
			p = gateway(row.processor)
			res = p.poll(row.instruction_id)
			if not api._still_on_device(res):
				api._settle_terminal_payment(p, res, row)
				commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Card charge on {row.sales_invoice or row.gunbroker_order}: could not be recorded",
				message=frappe.get_traceback())
			commit()


def sweep() -> None:
	"""Scheduled: record what customers paid on links whose window they closed before coming
	back, cancel link charges left open, and record counter charges whose screen was closed."""
	from ffl_integrations.payments import api

	_sweep_counter_charges()
	names = {r.payment_request for r in frappe.get_all(api.TERMINAL_PAYMENT,
		filters={"payment_request": ["is", "set"], "status": "IN_PROGRESS"}, fields=["payment_request"])}
	names |= {r.payment_request for r in frappe.get_all(api.TERMINAL_PAYMENT,
		filters={"payment_request": ["is", "set"], "status": "CANCELED",
			"creation": [">", add_to_date(now_datetime(), days=-LATE_DAYS)]}, fields=["payment_request"])}
	# A link charge voided or refunded since: its request is still marked paid.
	names |= {r.payment_request for r in frappe.get_all(api.TERMINAL_PAYMENT,
		filters={"payment_request": ["is", "set"], "status": ["in", ["VOIDED", "REFUNDED"]]},
		fields=["payment_request"]) if frappe.db.get_value(REQUEST, r.payment_request, "status")
		in ("Paid", "Partially Paid")}
	for name in sorted(names):
		# settle commits at each money point itself (api._commit_money_point); this commit keeps
		# one link's request status from riding on the next link's outcome.
		try:
			settle(name, cancel_open=True)
			commit()
		except Exception:
			frappe.db.rollback()    # what settle had not committed at a money point
			frappe.log_error(title=f"Payment link {name}: could not record the charge",
				message=frappe.get_traceback())
			commit()
