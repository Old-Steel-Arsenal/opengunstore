"""Give card money back on a counter Sales Invoice: void a charge, or refund part or all of it.

A counter Sales Invoice takes card money two ways — the terminal (``api.charge_sales_invoice``) and
a saved card (``saved_cards.charge_saved_card``). Each capture is one ``Card Terminal Payment`` row
plus the Receive Payment Entry that booked it. This module sends the money back through the
processor that took it and books what happened (cpa ruling, 2026-10-29):

* **Void** — the whole charge, before the processor settles it. The Payment Entry is cancelled when
  it was posted today, settles only this charge and is not bank-cleared; otherwise a Journal Entry
  today puts the amount back on the invoice (Dr Debtors / Cr the clearing account the payment went
  to). Either way the invoice owes again what the charge had paid on it.
* **Refund** — any part of what is left on the charge, settled or not:
  ``Return`` (goods or service given back, or the price lowered): a credit note against the invoice,
  scaled pro rata so revenue and tax come back in proportion, and a Pay Payment Entry out of the
  clearing account settling it. Only for invoices that never touched stock or the bound book —
  those go through Cancel Order / a return. Membership (deferred) lines only once the membership has
  been ended (every deferred line carries a service stop date); the credit note its ending made is
  paid out before another is written (:func:`_open_credit_note`).
  ``Collect again`` (the sale stands, the money comes another way): a Journal Entry today puts the
  amount back on the invoice; revenue and tax are untouched.

A charge can have taken more than the invoice owed (``api._book_overpaid_charge``): the rest is the
customer's credit, unapplied on the charge's Payment Entry. A void or a Collect again gives that
credit back first and never puts it on the invoice. On a cancelled invoice all of it is such credit
until it goes back: to the card from here, or another way (:func:`take_refund_from_cards`).

A charge whose booking failed has nothing in the books (:func:`_booked`): a void or a Collect again
books nothing, since the invoice never stopped owing it. A Return books the charge first.

The charge row is locked BEFORE the processor is asked (``reversal_lock``, committed): if the
answer never comes back — or the request dies after money moved — the row stays locked and nothing
can move money on it until a manager checks the processor's portal and resolves it
(:func:`resolve_card_reversal`). A definite refusal clears the lock and books nothing.
"""
from __future__ import annotations

import json as _json

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt, getdate, now_datetime, nowdate

from ffl_core.utils import commit as _commit
from ffl_integrations.payments import api
from ffl_integrations.payments.base import APPROVED, CardResult
from ffl_integrations.payments.setup import MODE_OF_PAYMENT_NAME

VOID, REFUND = "void", "refund"
RETURN, COLLECT_AGAIN = "Return", "Collect again"
REFUND_TYPES = (RETURN, COLLECT_AGAIN)
CHARGED, VOIDED, REFUNDED = "CHARGED", "VOIDED", "REFUNDED"
MARKER = "[card-refund]"
_EPS = 0.005


# ------------------------------------------------------------------ reading the charge

def _row(terminal_payment: str):
	"""The charge row, its invoice locked first (the same serialization every charge path uses)."""
	si_name = frappe.db.get_value(api.TERMINAL_PAYMENT, terminal_payment or "", "sales_invoice")
	if not si_name:
		frappe.throw(_("Card payment {0} not found.").format(terminal_payment))
	frappe.db.get_value("Sales Invoice", si_name, "name", for_update=True)
	row = frappe.db.get_value(api.TERMINAL_PAYMENT, terminal_payment,
		["name", "sales_invoice", "amount", "status", "unique_reference", "approval_code", "card_summary",
			"payment_entry", "processor", "refunded_amount", "reversal_lock"], as_dict=True, for_update=True)
	si = frappe.get_doc("Sales Invoice", si_name)
	by_hand = not _booked(row) and api.entry_by_hand(row, si.customer)
	if by_hand:
		row.payment_entry = by_hand
		frappe.db.set_value(api.TERMINAL_PAYMENT, row.name, "payment_entry", by_hand, update_modified=False)
	return row, si


def _booked(row) -> bool:
	"""Whether the charge is in the books: a failed booking left no Payment Entry, a cancelled one is none."""
	return bool(row.payment_entry) and frappe.db.get_value("Payment Entry", row.payment_entry, "docstatus") == 1


def _left(row, si) -> float:
	"""What the charge can still give back: less what went back to the card and what Cancel Order or an
	edit refunded another way. On a cancelled invoice, only what is still the customer's credit."""
	refs = frappe.get_all("Payment Entry Reference", filters={"parent": row.payment_entry, "docstatus": 1},
		fields=["reference_doctype", "reference_name", "allocated_amount"]) if row.payment_entry else []
	matched = {r.reference_name: flt(r.allocated_amount) for r in refs if r.reference_doctype == "Payment Entry"}
	left = flt(row.amount) - flt(row.refunded_amount) - sum(matched.values())
	if si.docstatus == 2:
		# A refund recorded before refunds were matched to their receipt names its invoice in the remarks only.
		orders = {si.name} | {r.reference_name for r in refs if r.reference_doctype == "Sales Invoice"}
		left = min(left, _overpaid(row) - sum(flt(p.paid_amount) for o in orders for p in frappe.get_all(
			"Payment Entry", filters={"payment_type": "Pay", "docstatus": 1, "name": ["not in", [*matched, ""]],
				"remarks": ["like", f"Refund for cancelled {o}.%"]}, fields=["paid_amount"])))
	return flt(left, 2)


def left_on_cards(sales_invoice: str) -> dict | None:
	"""What the invoice's card charges can still give back, for Cancel Order and Edit: {left, credit, live},
	or None. credit: the part the invoice did not owe, which Card refund gives back first. live: their
	processor is on, so the money goes back through Card refund and nowhere else."""
	total, credit, live = 0.0, 0.0, False
	for row in frappe.get_all(api.TERMINAL_PAYMENT, filters={"sales_invoice": sales_invoice,
			"status": ("in", (CHARGED, REFUNDED))}, fields=["amount", "refunded_amount", "payment_entry", "processor"]):
		left = _left(row, frappe._dict(name=sales_invoice, docstatus=1))
		if left <= _EPS:
			continue
		total += left
		credit += min(left, _overpaid(row))
		try:
			live = live or api._integration_ready(processor=row.processor or api.LEGACY_PROCESSOR)
		except Exception:
			pass                             # unreadable settings: the portal is the only way
	return {"left": flt(total, 2), "credit": flt(credit, 2), "live": live} if total else None


def card_returns(sales_invoices: list) -> dict:
	"""The credit notes Card refund made when it gave part of a sale back (type Return) and that still stand,
	per invoice: {invoice: {credit_notes, entries, amount}}. amount: what their refund entries paid out."""
	made = {}
	for row in frappe.get_all(api.TERMINAL_PAYMENT, filters={"sales_invoice": ["in", [*sales_invoices, ""]],
			"credit_notes": ["is", "set"]}, fields=["sales_invoice", "credit_notes"], order_by="creation asc"):
		made.setdefault(row.sales_invoice, {}).update(dict.fromkeys(row.credit_notes.split("\n")))
	out = {}
	for invoice, names in made.items():
		notes = [n for n in names if frappe.db.get_value("Sales Invoice", n, "docstatus") == 1]
		paid = frappe.get_all("Payment Entry Reference", filters={"reference_doctype": "Sales Invoice",
			"reference_name": ["in", notes], "docstatus": 1}, fields=["parent", "allocated_amount"]) if notes else []
		if notes:
			out[invoice] = frappe._dict(credit_notes=notes, entries=[p.parent for p in paid],
				amount=flt(-sum(flt(p.allocated_amount) for p in paid), 2))
	return out


def take_refund_from_cards(receipts: list, si, refund_entry: str) -> None:
	"""A refund booked by Cancel Order or an edit (cash, a check, the portal) comes out of the credit on the
	card receipts among *receipts*, so Card refund cannot give the same money back again."""
	left = flt(frappe.db.get_value("Payment Entry", refund_entry, "paid_amount"))
	for name in frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_entry": ["in", [*receipts, ""]],
			"status": ["in", (CHARGED, REFUNDED)]}, pluck="payment_entry"):
		take = min(left, _overpaid(frappe._dict(payment_entry=name)))
		if take > _EPS:
			_match_credit(name, si, refund_entry, take, doctype="Payment Entry")
			left = flt(left - take, 2)


def _check_live(row, si) -> None:
	if si.docstatus == 0:
		frappe.throw(_("{0} is not a submitted invoice.").format(si.name))
	if row.reversal_lock:
		frappe.throw(_("A void or refund on this charge was never confirmed. Check the card processor's "
			"portal, then use Resolve card reversal."), title=_("Unconfirmed"))
	if row.status not in (CHARGED, REFUNDED) or _left(row, si) <= _EPS:
		frappe.throw(_("This card charge has nothing left to give back."))


def _deferred(si) -> list:
	return [i for i in si.items if cint(i.enable_deferred_revenue)]


def _stock_or_book(si) -> str | None:
	"""Why a credit note from here would leave stock or the bound book wrong, or None."""
	if cint(si.update_stock):
		return _("it moved stock")
	codes = list({i.item_code for i in si.items})
	if codes and frappe.get_all("Item", filters={"name": ("in", codes), "is_stock_item": 1}, limit=1):
		return _("it sells stock items")
	if any(i.get("serial_no") or i.get("serial_and_batch_bundle") or i.get("delivery_note") for i in si.items):
		return _("it carries serial numbers or a delivery")
	if frappe.db.exists("Delivery Note Item", {"against_sales_invoice": si.name, "docstatus": 1}):
		return _("it has a delivery note")
	if frappe.db.exists("DocType", "FFL Disposition") and frappe.db.exists(
			"FFL Disposition", {"sales_invoice": si.name, "docstatus": 1}):
		return _("it has an FFL disposition")
	return None


def _clearing_account(row, si) -> str:
	"""Where the charge's money sits: the account its Payment Entry received into."""
	account = row.payment_entry and frappe.db.get_value("Payment Entry", row.payment_entry, "paid_to")
	if not account:
		from ffl_core.api.manual_order import _mode_of_payment_account
		account = _mode_of_payment_account(MODE_OF_PAYMENT_NAME, si.company)
	if not account:
		frappe.throw(_("No account is set for {0} in {1}. Add one under Mode of Payment.").format(
			MODE_OF_PAYMENT_NAME, si.company))
	return account


# ------------------------------------------------------------------ bookings

def _overpaid(row) -> float:
	"""The customer's credit still unapplied on the charge's Payment Entry."""
	return flt(row.payment_entry and frappe.db.get_value("Payment Entry",
		{"name": row.payment_entry, "docstatus": 1}, "unallocated_amount"))


def _back_on_invoice(row, si, amount: float, reference: str, remark: str) -> str:
	"""Journal Entry today: Dr the customer, Cr the clearing account (cpa C1/C2). The debit is against the
	invoice, which owes it again, except for what the charge took beyond the invoice's balance: that
	comes out of the credit on its Payment Entry, matched so it cannot be spent as well."""
	credit = min(amount, _overpaid(row))
	owed_again, applied = flt(amount - credit, 2), _applied(row, si)
	if applied or credit or si.docstatus == 2:
		# lazy: a credit already spent on another invoice, given back in several parts, can put more than
		# this on the invoice; read the earlier entries when that turns up.
		owed_again = min(owed_again, applied)
	party = {"account": si.debit_to, "party_type": "Customer", "party": si.customer}
	debits = [{**party, "debit_in_account_currency": owed_again, "reference_type": "Sales Invoice",
		"reference_name": si.name}, {**party, "debit_in_account_currency": flt(amount - owed_again, 2)}]
	je = frappe.get_doc({
		"doctype": "Journal Entry", "voucher_type": "Journal Entry", "company": si.company,
		"posting_date": nowdate(), "cheque_no": reference or si.name, "cheque_date": nowdate(),
		"user_remark": remark[:1000],
		"accounts": [d for d in debits if d["debit_in_account_currency"] > _EPS]
			+ [{"account": _clearing_account(row, si), "credit_in_account_currency": amount}],
	})
	je.flags.ignore_permissions = True
	je.insert()
	je.submit()
	if credit > _EPS:
		_match_credit(row.payment_entry, si, je.name, credit)
	return je.name


def _applied(row, si) -> float:
	return flt(sum(flt(a) for a in frappe.get_all("Payment Entry Reference", filters={"parent": row.payment_entry,
		"docstatus": 1, "reference_doctype": "Sales Invoice", "reference_name": si.name}, pluck="allocated_amount")), 2)


def _match_credit(payment_entry: str, si, gave_back: str, amount: float, doctype: str = "Journal Entry") -> None:
	"""Apply the Payment Entry's credit to the entry that gave it back (what Payment Reconciliation
	does), so the Payment Entry no longer shows it as available."""
	from erpnext.accounts.utils import reconcile_against_document

	unallocated = flt(frappe.db.get_value("Payment Entry", payment_entry, "unallocated_amount"))
	try:
		reconcile_against_document([frappe._dict(voucher_type="Payment Entry", voucher_no=payment_entry,
			voucher_detail_no=None, against_voucher_type=doctype, against_voucher=gave_back,
			account=si.debit_to, party_type="Customer", party=si.customer, is_advance="Yes",
			dr_or_cr="credit_in_account_currency", unadjusted_amount=unallocated, unreconciled_amount=unallocated,
			allocated_amount=amount, exchange_rate=1, difference_amount=0, grand_total=amount,
			outstanding_amount=amount)])
	finally:
		frappe.flags.ignore_party_validation = False   # left set when it throws


def _cancellable_payment(row) -> bool:
	"""cpa C1: the charge's Payment Entry was posted today, settles exactly this charge on this invoice,
	and no bank reconciliation cleared it."""
	if not row.payment_entry:
		return False
	pe = frappe.db.get_value("Payment Entry", row.payment_entry,
		["docstatus", "posting_date", "paid_amount", "unallocated_amount", "clearance_date"], as_dict=True)
	if not pe or pe.docstatus != 1 or pe.clearance_date or getdate(pe.posting_date) != getdate(nowdate()):
		return False
	if abs(flt(pe.paid_amount) - flt(row.amount)) > _EPS:
		return False
	refs = frappe.get_all("Payment Entry Reference", filters={"parent": row.payment_entry},
		fields=["reference_doctype", "reference_name", "allocated_amount"])
	invoice = ("Sales Invoice", frappe.db.get_value(api.TERMINAL_PAYMENT, row.name, "sales_invoice"))
	return all((r.reference_doctype, r.reference_name) == invoice for r in refs) and abs(
		sum(flt(r.allocated_amount) for r in refs) + flt(pe.unallocated_amount) - flt(row.amount)) <= _EPS


def _book_void(row, si, reference: str, reason: str) -> dict:
	entry_type = entry = None
	if not _booked(row):
		pass                                 # nothing to take back: the invoice still owes it
	elif _cancellable_payment(row):
		pe = frappe.get_doc("Payment Entry", row.payment_entry)
		pe.flags.ignore_permissions = True
		pe.cancel()
		entry_type, entry = "Payment Entry", pe.name
	else:
		entry_type, entry = "Journal Entry", _back_on_invoice(row, si, flt(row.amount), reference,
			_("Void of card charge {0} on {1}: {2}").format(row.unique_reference, si.name, reason))
	frappe.db.set_value(api.TERMINAL_PAYMENT, row.name, {"status": VOIDED, "refunded_amount": flt(row.amount),
		"reversal_entry_type": entry_type, "reversal_entry": entry, "reversal_lock": None}, update_modified=False)
	_note(si, _("{0} Voided card charge {1} ({2}, {3}): {4}. Booked: {5}.").format(MARKER,
		row.unique_reference, row.card_summary or _("card"), _money(row.amount), reason, _named(entry_type, entry)))
	return {"entry_type": entry_type, "entry": entry}


def _open_credit_note(si):
	"""The credit note against membership invoice *si* that still owes the customer the most ({name,
	owes}), or None. None for any other invoice: its open credit note may be store credit they keep."""
	if not _deferred(si):
		return None
	rows = frappe.get_all("Sales Invoice", filters={"return_against": si.name, "is_return": 1, "docstatus": 1,
		"outstanding_amount": ("<", -_EPS)}, fields=["name", "outstanding_amount"], order_by="outstanding_amount asc", limit=1)
	return frappe._dict(name=rows[0].name, owes=-flt(rows[0].outstanding_amount)) if rows else None


def _refund_payment(si, cn_name: str, amount: float, account: str, reference: str, reason: str) -> str:
	"""Pay Payment Entry out of the clearing account, settling the credit note (a return's outstanding
	is negative: ERPNext allocates a refund to it as a negative amount)."""
	cn_total, cn_owes = map(flt, frappe.db.get_value("Sales Invoice", cn_name, ["grand_total", "outstanding_amount"]))
	pe = frappe.get_doc({
		"doctype": "Payment Entry", "payment_type": "Pay", "company": si.company, "posting_date": nowdate(),
		"mode_of_payment": MODE_OF_PAYMENT_NAME, "party_type": "Customer", "party": si.customer,
		"paid_from": account, "paid_to": si.debit_to, "paid_amount": amount, "received_amount": amount,
		"source_exchange_rate": 1, "target_exchange_rate": 1, "reference_no": reference or cn_name,
		"reference_date": nowdate(), "custom_remarks": 1,
		"remarks": _("Card refund {0} on {1}: {2}").format(reference, si.name, reason)[:1000],
		"references": [{"reference_doctype": "Sales Invoice", "reference_name": cn_name,
			"total_amount": cn_total, "outstanding_amount": cn_owes, "allocated_amount": -amount}],
	})
	pe.flags.ignore_permissions = True
	pe.insert()
	pe.submit()
	return pe.name


def _book_refund(row, si, amount: float, refund_type: str, reference: str, reason: str) -> dict:
	cn_name = entry_type = entry = None
	credit_notes = row.get("credit_notes")
	if refund_type == RETURN:
		# The refund already left: a credit note for exactly what went back, the open one if it covers it.
		note = _open_credit_note(si)
		if note and note.owes + _EPS >= amount:
			cn_name = note.name
		else:
			cn = _credit_note(si, amount, reason)
			_quietly(lambda: _muted(cn.submit))
			cn_name = cn.name
			credit_notes = "\n".join(filter(None, [credit_notes, cn_name]))
		entry_type, entry = "Payment Entry", _refund_payment(si, cn_name, amount, _clearing_account(row, si),
			reference, reason)
	elif _booked(row):
		entry_type, entry = "Journal Entry", _back_on_invoice(row, si, amount, reference,
			_("Card refund {0} on {1} (collect again): {2}").format(reference, si.name, reason))
	refunded = flt(flt(row.refunded_amount) + amount, 2)
	frappe.db.set_value(api.TERMINAL_PAYMENT, row.name, {"refunded_amount": refunded,
		**({"credit_notes": credit_notes} if "credit_notes" in row else {}),
		"status": REFUNDED if refunded + _EPS >= flt(row.amount) else CHARGED, "reversal_lock": None},
		update_modified=False)
	_note(si, _("{0} Refunded {1} of card charge {2} ({3}). {4}: {5}. Refund reference: {6}. Booked: "
		"{7}{8}.").format(
		MARKER, _money(amount), row.unique_reference, row.card_summary or _("card"), _(refund_type), reason,
		reference or "—", f"{_('Credit Note')} {cn_name}, " if cn_name else "", _named(entry_type, entry)))
	return {"entry_type": entry_type, "entry": entry, "credit_note": cn_name}


def _named(entry_type: str | None, entry: str | None) -> str:
	return f"{entry_type} {entry}" if entry else _("nothing, because this charge was not in the books")


def _credit_note(si, amount: float, reason: str):
	"""Credit note (inserted, not submitted) taking *amount* (gross) back from *si*.

	The whole invoice, never returned before → ERPNext's own return against it. Anything else (part
	of the sale, or a sale already partly returned) → a credit note of the same lines and taxes, each
	line one unit at its share of the amount, not linked by return_against: ERPNext counts returned
	quantities, and a price cut returns none. Its remarks name the invoice. Deferred lines book
	straight to revenue (a refund is not spread over months)."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
	from ffl_core.price_approval import mark_system_priced

	total = flt(si.rounded_total or si.grand_total)
	ratio = min(1.0, amount / total) if total else 0
	whole = ratio >= 1 - 1e-9 and not frappe.db.exists("Sales Invoice",
		{"return_against": si.name, "docstatus": ("<", 2)})
	cn = make_sales_return(si.name)
	cn.update({"set_posting_time": 1, "posting_date": nowdate(), "ignore_pricing_rule": 1,
		"disable_rounded_total": 1, "remarks": _("Card refund on {0}: {1}").format(si.name, reason)[:1000]})
	if not whole:
		cn.return_against = None
		cn.set("items", [])
		for line in si.items:
			cn.append("items", {"item_code": line.item_code, "item_name": line.item_name,
				"description": line.description, "uom": line.uom, "conversion_factor": 1, "qty": -1,
				"rate": flt(flt(line.net_amount) * ratio, 2), "income_account": line.income_account,
				"cost_center": line.cost_center, "item_tax_template": line.item_tax_template,
				"item_tax_rate": line.item_tax_rate, "enable_deferred_revenue": 0})
		for tax in cn.taxes:
			if tax.charge_type == "Actual":
				tax.tax_amount = flt(flt(tax.tax_amount) * ratio, 2)
		cn.discount_amount = cn.additional_discount_percentage = 0
		cn.calculate_taxes_and_totals()
		# Cent rounding per line: put the residual on the largest line (net of its tax share);
		# its qty is -1, so raising the rate lowers grand_total.
		gap = flt(-amount - flt(cn.grand_total), 2)
		if abs(gap) >= 0.01 and cn.items:
			big = max(cn.items, key=lambda i: flt(i.rate))
			gross = flt(cn.grand_total) / flt(cn.net_total) if flt(cn.net_total) else 1
			big.rate = flt(flt(big.rate) - gap / gross, 2)   # qty is -1
			cn.calculate_taxes_and_totals()
	mark_system_priced(cn)
	cn.flags.ignore_permissions = True
	_muted(cn.insert)
	return cn


def _credit_note_total(si, amount: float, reason: str) -> float:
	"""What the credit note for *amount* comes to, checked by ERPNext — built and thrown away, so no
	draft sits in the books while the processor is asked."""
	frappe.db.savepoint("card_refund_cn")
	try:
		return flt(-flt(_credit_note(si, amount, reason).grand_total), 2)
	finally:
		frappe.db.rollback(save_point="card_refund_cn")


# ------------------------------------------------------------------ the gateway step

def _lock(row, action: str, **facts) -> None:
	"""Committed before the processor is asked: a lost answer (or a dead request) leaves the charge
	locked for a manager, never open to a second void or refund."""
	frappe.db.set_value(api.TERMINAL_PAYMENT, row.name, "reversal_lock", _json.dumps({"action": action,
		**facts, "by": frappe.session.user, "at": str(now_datetime())}, default=str), update_modified=False)
	_commit()


def _unlock(row) -> None:
	frappe.db.set_value(api.TERMINAL_PAYMENT, row.name, "reversal_lock", None, update_modified=False)
	_commit()


def _ask(p, row, call, refused: str, whole: bool = True):
	"""Run the processor *call*. Approved → its result. A definite no → unlock and throw *refused*.
	An unknown outcome → leave the lock and throw the check-the-portal message. When it was to give the
	*whole* charge back and the processor no longer holds it, the money went back already: approved."""
	res = error = None
	try:
		res = call()
	except Exception as e:  # noqa: BLE001 — sorted by what the processor knows
		error = e
	if res and res.status == APPROVED:
		return res
	if whole and api._given_back(p, row.unique_reference):
		return CardResult(status=APPROVED, unique_reference=row.unique_reference)
	if error and not api._outcome_known(error):
		frappe.throw(_("The card processor did not confirm it, so the money may or may not have moved. Do not "
			"try again: check the processor's portal for {0}, then use Resolve card reversal on {1}.").format(
			row.unique_reference, row.sales_invoice), title=_("Not confirmed"))
	_unlock(row)
	frappe.throw(refused.format(escape_html(str(error)[-300:] if error else res.message or _("declined"))))


# ------------------------------------------------------------------ endpoints

@frappe.whitelist(methods=["POST"])
def void_sales_invoice_charge(terminal_payment: str, reason: str) -> dict:
	"""Void a card charge on a counter Sales Invoice: the processor reverses the whole capture
	(before it settles) and the invoice owes the amount again.

	The charge's Payment Entry is cancelled when it was posted today, settles only this charge and
	is not bank-cleared; otherwise a Journal Entry today books the reversal. Membership invoices
	are refunded instead (type Return).

	Args:
	    terminal_payment: The Card Terminal Payment row of the charge.
	    reason: Why (kept on the invoice timeline and the booking).

	Returns:
	    {ok, status, entry_type, entry, outstanding}. entry_type and entry are None when the
	    charge was never booked: the invoice still owed it.
	"""
	api._check_refund_perm()
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why the charge is voided."))
	row, si = _row(terminal_payment)
	_check_live(row, si)
	if _left(row, si) + _EPS < flt(row.amount):
		frappe.throw(_("Part of this charge was already refunded, so it cannot be voided. Refund the rest "
			"instead."))
	if _deferred(si):
		frappe.throw(_("{0} is a membership invoice. End the membership, then refund the charge as a "
			"Return.").format(si.name))
	p = _ready_processor(row)
	_lock(row, VOID, amount=flt(row.amount))
	res = _ask(p, row, lambda: p.void(row.unique_reference, reason=reason[:100]),
		_("{0} did not void the charge. It may already be settled: refund it instead. {{0}}").format(p.label))
	return _finish(VOID, row, si, p, res.unique_reference or row.unique_reference, reason)


@frappe.whitelist(methods=["POST"])
def refund_sales_invoice_charge(terminal_payment: str, amount, refund_type: str, reason: str,
		portal_reference: str | None = None) -> dict:
	"""Refund part or all of a card charge on a counter Sales Invoice to the card it came from.

	Return: a credit note takes the amount back from the sale, pro rata over its lines and tax, and
	a Pay Payment Entry settles it (only for invoices that never touched stock or the bound book;
	membership lines once the membership has ended, paying out the credit note its ending made).
	Collect again: a Journal Entry puts the amount back on the invoice to be collected another way.

	Args:
	    terminal_payment: The Card Terminal Payment row of the charge.
	    amount: How much to give back, at most what is left on the charge. A Return refunds the credit
	        note's total, which can differ from this by a cent of rounding.
	    refund_type: "Return" or "Collect again".
	    reason: Why (kept on the invoice timeline and the bookings).
	    portal_reference: The reference of a refund already made in the processor's portal. It is
	        recorded the same way, and nothing is sent to the card.

	Returns:
	    {ok, amount, gateway_reference, entry_type, entry, credit_note, outstanding}. entry_type and
	    entry are None for a Collect again of a charge that was never booked.
	"""
	api._check_refund_perm()
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why the money is given back."))
	if refund_type not in REFUND_TYPES:
		frappe.throw(_("Pick the refund type: Return or Collect again."))
	amt = flt(amount, 2)
	if amt <= 0:
		frappe.throw(_("Amount must be more than zero."))
	portal_reference = (portal_reference or "").strip()
	row, si = _row(terminal_payment)
	_check_live(row, si)
	if refund_type == RETURN and not _booked(row):
		# The credit note is paid out of the charge's entry. Booking commits, so lock and check again.
		api._book_or_adopt(row)
		row, si = _row(terminal_payment)
		_check_live(row, si)
	left = _left(row, si)
	if amt > left + _EPS:
		frappe.throw(_("Only {0} is left to refund on this charge.").format(_money(left)))
	if refund_type == RETURN and si.docstatus == 2:
		frappe.throw(_("{0} is cancelled, so there is no sale to take this off. Pick Collect again.").format(si.name))
	if refund_type == RETURN:
		why = _stock_or_book(si)
		if why:
			frappe.throw(_("{0} cannot be refunded as a return from here because {1}. Use Cancel Order or a sales "
				"return for it.").format(si.name, why))
		if any(not i.service_stop_date for i in _deferred(si)):
			frappe.throw(_("{0} is a membership invoice. End the membership first (Cancel → End it today), "
				"then refund.").format(si.name))
		note = _open_credit_note(si)
		if not note:
			cn_amt = _credit_note_total(si, amt, reason)
			# Never refund a different amount than the credit note takes back.
			if cn_amt <= 0 or abs(cn_amt - amt) > 0.01 or cn_amt > left + _EPS:
				frappe.throw(_("A credit note for {0} on {1} comes to {2}. Enter a different amount, or use Collect "
					"again.").format(_money(amt), si.name, _money(cn_amt)))
			amt = cn_amt
		elif abs(flt(note.owes - amt, 2)) <= 0.01 and note.owes <= left + _EPS:
			amt = note.owes                          # a cent of tax rounding on the credit note
		elif amt > note.owes + _EPS:
			frappe.throw(_("Credit note {0} already gives this customer {1}. Refund {1} or less first, then any "
				"more on its own.").format(note.name, _money(note.owes)))
	elif _deferred(si) and amt > _overpaid(row) + _EPS:
		frappe.throw(_("{0} is a membership invoice. Refund it as a Return.").format(si.name))
	if portal_reference:
		_check_portal_reference(portal_reference)
		return _finish(REFUND, row, si, api._processor(row.processor), portal_reference,
			_("{0} (already refunded in the portal, recorded by {1})").format(reason, frappe.session.user),
			amount=amt, refund_type=refund_type)
	p = _ready_processor(row)
	_lock(row, REFUND, amount=amt, refund_type=refund_type)
	res = _ask(p, row, lambda: p.refund(row.unique_reference, amount=amt, reason=reason[:100],
		operator=frappe.session.user),
		_("{0} refused the refund, so nothing was refunded. {{0}}").format(
			p.label), whole=amt + _EPS >= flt(row.amount))
	return _finish(REFUND, row, si, p, res.unique_reference, reason, amount=amt, refund_type=refund_type)


def _check_portal_reference(reference: str) -> None:
	"""A refund made in the portal is recorded once, under its own reference."""
	if api.looks_like_pan(reference):
		frappe.throw(_("That looks like a full card number. Enter the refund's reference from the portal."))
	booked = frappe.db.get_value("Payment Entry", {"reference_no": reference, "docstatus": 1}, "name") \
		or frappe.db.get_value("Journal Entry", {"cheque_no": reference, "docstatus": 1}, "name")
	if booked:
		frappe.throw(_("{0} is already recorded on {1}. Enter the refund's own reference from the portal.").format(
			reference, booked))


def _finish(action: str, row, si, p, reference: str, reason: str, *, amount=None, refund_type=None) -> dict:
	"""Book an approved void/refund under the money-fact guard (the money already moved)."""
	out: dict = {}

	def write():
		# Column-guarded: the app code is live before `bench migrate` adds it, and its patch fills it in then.
		notes = ["credit_notes"] if frappe.db.has_column(api.TERMINAL_PAYMENT, "credit_notes") else []
		fresh = frappe.db.get_value(api.TERMINAL_PAYMENT, row.name,
			["name", "amount", "unique_reference", "card_summary", "payment_entry", "refunded_amount", "status",
				*notes], as_dict=True)
		out.update(_book_void(fresh, si, reference, reason) if action == VOID
			else _book_refund(fresh, si, amount, refund_type, reference, reason))

	api._persist_money_fact(write, action=f"si-{action}", invoice=si.name,
		facts={"unique_reference": reference or row.unique_reference, "charge": row.unique_reference,
			"amount": amount if amount is not None else row.amount, "refund_type": refund_type},
		processor_label=p.label)
	# A payment link's request follows the charge back (the sweep would, within ten minutes).
	request = frappe.db.get_value(api.TERMINAL_PAYMENT, row.name, "payment_request")
	if request:
		from ffl_integrations.payments.pay_link import _sync_request

		_sync_request(request)
	return {"ok": True, "status": VOIDED if action == VOID else frappe.db.get_value(
		api.TERMINAL_PAYMENT, row.name, "status"), "amount": flt(amount if amount is not None else row.amount),
		"gateway_reference": reference, **out,
		"outstanding": flt(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"))}


@frappe.whitelist(methods=["POST"])
def resolve_card_reversal(terminal_payment: str, went_through, note: str, portal_reference: str | None = None) -> dict:
	"""Settle a void or refund the card processor never confirmed, after looking in its portal.

	Args:
	    terminal_payment: The locked Card Terminal Payment row.
	    went_through: 1 when the portal shows the void/refund happened (it is booked now, exactly as an
	        approval would have been); 0 when it did not (the charge is unlocked, nothing is booked).
	    note: What was checked in the portal.
	    portal_reference: The portal's reference for the void/refund (required when it went through).

	Returns:
	    {ok, booked, ...the booking when booked}.
	"""
	api._check_refund_perm()
	note = (note or "").strip()
	if not note:
		frappe.throw(_("Say what you checked in the processor's portal."))
	row, si = _row(terminal_payment)
	if not row.reversal_lock:
		frappe.throw(_("This card charge has no unconfirmed void or refund."))
	lock = _json.loads(row.reversal_lock)
	if not cint(went_through):
		_unlock(row)
		_note(si, _("{0} The {1} of card charge {2} did not happen (checked: {3}).").format(
			MARKER, _(lock.get("action")), row.unique_reference, note))
		return {"ok": True, "booked": False}
	if si.docstatus != 1 and lock.get("refund_type") == RETURN:
		frappe.throw(_("{0} is no longer a submitted invoice, so the POS cannot book the {1}. Have your "
			"bookkeeper record it by hand.").format(si.name, _(lock.get("action"))))
	reference = (portal_reference or "").strip()
	if not reference:
		frappe.throw(_("Enter the portal's reference for the {0}.").format(_(lock.get("action"))))
	p = api._processor(row.processor)
	reason = _("{0} (confirmed in the portal by {1}: {2})").format(lock.get("action"), frappe.session.user, note)
	if lock.get("action") == VOID:
		out = _finish(VOID, row, si, p, reference, reason)
	else:
		out = _finish(REFUND, row, si, p, reference, reason, amount=flt(lock.get("amount")),
			refund_type=lock.get("refund_type"))
	return {**out, "booked": True}


@frappe.whitelist()
def card_charges(sales_invoice: str) -> dict:
	"""The card charges on a Sales Invoice that a manager can void or refund, for the form.

	Args:
	    sales_invoice: The Sales Invoice.

	Returns:
	    {charges: [{name, amount, refunded_amount, left, overpaid, status, unique_reference,
	    card_summary, locked, lock, can_void}], membership, return_blocked}. overpaid: what the
	    charge took beyond the invoice's balance and is still the customer's credit (all that is left
	    of it on a cancelled invoice).
	"""
	api._check_refund_perm()
	si = frappe.get_doc("Sales Invoice", sales_invoice)
	rows = frappe.get_all(api.TERMINAL_PAYMENT, filters={"sales_invoice": si.name,
		"status": ("in", (CHARGED, REFUNDED))}, fields=["name", "amount", "refunded_amount", "status",
		"unique_reference", "card_summary", "reversal_lock", "payment_entry"], order_by="creation asc")
	deferred = bool(_deferred(si))
	charges = []
	for r in rows:
		left = _left(r, si)
		if left <= _EPS and not r.reversal_lock:
			continue
		charges.append({"name": r.name, "amount": flt(r.amount), "refunded_amount": flt(r.refunded_amount),
			"left": left, "overpaid": min(left, _overpaid(r)), "status": r.status, "unique_reference": r.unique_reference,
			"card_summary": r.card_summary, "locked": bool(r.reversal_lock),
			"lock": _json.loads(r.reversal_lock) if r.reversal_lock else None,
			"can_void": not deferred and left + _EPS >= flt(r.amount)})
	return {"charges": charges, "membership": deferred, "return_blocked": _stock_or_book(si)}


# ------------------------------------------------------------------ small things

def _money(v) -> str:
	return frappe.format_value(flt(v), {"fieldtype": "Currency"})


def _note(si, text: str) -> None:
	si.add_comment("Comment", text)


def _ready_processor(row):
	"""The processor that took the charge, prepared — or a plain refusal before anything is locked."""
	p = api._processor(row.processor)
	if not row.unique_reference:
		frappe.throw(_("The processor gave no reference for this charge, so the POS cannot send this. Refund it in "
			"the portal, then record that with Refund."))
	if not api._integration_ready(processor=p.code):
		frappe.throw(_("{0} is switched off or not set up, so the POS cannot send this. Refund it in the portal, then "
			"record that with Refund.").format(p.label))
	try:
		p.prepare()
	except Exception as e:  # noqa: BLE001 — a setup problem, nothing was sent
		frappe.throw(_("{0} is not ready: {1}").format(p.label, escape_html(str(e)[-300:])))
	return p


def _muted(fn) -> None:
	"""ERPNext's informational pop-ups about the credit note (e.g. "Update Outstanding for Self") are
	not for the person refunding: the timeline note says what was booked. Dropped only on success, so
	a refusal still shows its reason."""
	before = len(frappe.local.message_log or [])
	fn()
	del frappe.local.message_log[before:]


def _quietly(fn) -> None:
	"""No Sale Receipt email for a credit note (receipts.py)."""
	suppressed = frappe.flags.get("ffl_suppress_sale_receipt")
	frappe.flags.ffl_suppress_sale_receipt = True
	try:
		fn()
	finally:
		frappe.flags.ffl_suppress_sale_receipt = suppressed
