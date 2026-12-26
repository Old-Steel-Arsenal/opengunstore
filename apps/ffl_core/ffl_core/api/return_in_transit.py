"""Return in transit: a shipped firearm the carrier brought back.

The gun never reached the receiving dealer, so the bound book must read as if it
never left: the FFL Disposition is cancelled, and its own on_cancel hook in
ffl_integrations deletes the FastBound disposition and undisposes the item.

The stock side does NOT cancel the disposition's Material Issue (what a plain
Desk cancel does, disposition_stock.restore_stock_on_cancel). Cancelling it would
rewrite the shipping month after its books may have been closed and handed over,
and ERPNext refuses it outright once that period is frozen. Instead the gun comes
back on a Material Receipt dated today that mirrors the issue: the same item,
serial and warehouse, the same value, the same offset (difference) account and
cost center, and remarks that name the disposition and the issue. The month-end
COGS figure nets the Stock Adjustment lines whose remarks carry "FFL Disposition",
so the receipt cancels the issue's cost in the month the gun came back. The
receipt is stamped on the disposition (return_stock_entry), which is how
restore_stock_on_cancel knows the stock is already back.

The sale side, per what the disposition shipped:

* nothing (a Desk transfer, a return to a supplier): the gun is free stock again;
* a counter order (Sales Invoice, update_stock=0): the invoice is untouched, its
  line still names the gun, so the order is back on the Pending Order queue with
  the gun held for it; staff Dispose again to re-ship, or Cancel Order to refund.
  Its shipping stamp is cleared (shipstation_order_id / shipstation_status back to
  not requested) so Ship or Mark Shipped works again; a ShipStation order it was
  linked to is only unlinked, named in a comment on the invoice, and a new push
  creates a new one;
* a sale that moved the stock itself (Sales Invoice with Update Stock, Delivery
  Note): refused; bringing that gun back is a return of the sale (credit note);
* a web or GunBroker order: keep the revenue booked and hold just the returned
  serial for its order. A manager can re-ship that unit or reconcile its refund.
"""
from __future__ import annotations

from typing import NamedTuple

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from ffl_core.firearm import NOT_IN_BOOK_PREFIX, serialized_receipt_row
from ffl_core.reservations import channel_reservations, lock_item_reservations
from ffl_core.roles import RETURN_IN_TRANSIT_ROLES
from ffl_core.serials import ledger_serial, serials_for_line

# What a carrier can bring back: a gun shipped to another licensee. Destruction and
# 4473 sales never travel.
SHIPPED_TYPES = frozenset({"FFL Transfer", "Dealer Transfer", "Return"})

class ManualCreditRequired(frappe.ValidationError):
	"""The channel's refund cannot be split onto this unit: the manager makes the
	credit note by hand and resolves the return with it."""


class ChannelOrder(NamedTuple):
	doctype: str
	reserved_field: str
	order_field: str
	adapter: str


_CHANNELS = {
	"woo_online_order": ChannelOrder("Woo Online Order", "woo_reserved", "woo_order",
		"ffl_woo_sync.woocommerce.return_in_transit"),
	"gunbroker_order": ChannelOrder("GunBroker Order", "gb_reserved", "gb_order",
		"ffl_integrations.gunbroker.return_in_transit"),
}


def _refuse_consignment(invoice: str, serial: str) -> None:
	"""A consigned gun's sale already posted the consignor's payable; the refund path here
	books a credit note, which consignment.block_consignment_returns forbids, and a re-ship
	would leave the payable on a sale whose revenue is still open. The pre-feature manual
	process applies instead: receive the gun back by hand and, if the buyer is refunded,
	cancel the original invoice (that reverses the payable)."""
	from ffl_core.compliance.consignment import _sold_lines
	from ffl_core.consignment import sold_on_consignment

	sold = _sold_lines("Sales Invoice", invoice)
	stamped = frappe.db.get_value("Serial No", serial, "is_consignment")
	pct = sold["pct"].get((serial or "").upper())
	consigned = sold_on_consignment(pct, sold["date"], stamped) if pct is not None else stamped
	if consigned:
		frappe.throw(_("{0} was sold on consignment on {1}. Return in Transit does not handle "
			"consignment sales: receive it back manually and, if the buyer is refunded, cancel "
			"the original invoice.").format(serial, invoice), title=_("Consignment Sale"))


@frappe.whitelist(methods=["POST"])
def return_in_transit(disposition: str) -> dict:
	"""Undo a shipped transfer the carrier returned: cancel the disposition, receive the gun back.

	The FFL Disposition is cancelled (its on_cancel deletes the FastBound record and
	undisposes the item) and a Material Receipt dated today brings the gun back into
	the warehouse it left, at the value and offset account of the disposition's
	Material Issue, with remarks naming both. The issue itself stays submitted.

	Args:
	    disposition: Submitted FFL Disposition (FFL Transfer, Dealer Transfer or
	        Return) whose own Material Issue took the gun out of stock.

	Returns:
	    {"ok": True, "disposition", "serial", "stock_entry" (the receipt),
	    "issue" (the original Material Issue), "fastbound": "undispose_queued" |
	    "not_pushed" | "disabled", "sale": {"doctype", "name"} | None,
	    "sales_invoice": str | None, "next_step": str | None}.
	    next_step says what the linked sale still needs. sales_invoice names the
	    submitted channel revenue invoice when the caller can read it.

	Raises:
	    frappe.ValidationError: Not a submitted shipped transfer; the gun left on the
	        sale's own invoice or delivery note (book a credit note instead); the gun
	        is already back in stock or has a conflicting hold; or the bound book has
	        a later entry for the serial. Channel orders also need submitted
	        revenue and a reversible FastBound disposition, and may not be a
	        consignment sale.

	Permissions:
	    Managers only.
	"""
	frappe.only_for(RETURN_IN_TRANSIT_ROLES)
	doc, link, order = _lock_return(disposition)
	issue = _check_returnable(doc)
	invoice = None
	if order:
		if order.order_status not in ("Transferred", "Cancelled"):
			frappe.throw(_("Order {0} is not a transferred or cancelled channel order.").format(order.name))
		_check_channel_hold(doc, link, order)
		if doc.fastbound_id and _fastbound_outcome(doc) == "disabled":
			frappe.throw(_("Enable FastBound before returning this unit so its disposition can be reversed."))
		if not doc.fastbound_id and _fastbound_error_needs_review(doc):
			frappe.throw(_("Resolve the original disposition's FastBound sync error before returning this unit."))
		invoice = _require_revenue_invoice(link, order.name)
		_refuse_consignment(invoice, doc.serial)

	receipt = _receive_back(doc, issue)
	frappe.db.set_value("FFL Disposition", doc.name, "return_stock_entry", receipt,
		update_modified=False)
	doc.reload()
	doc.flags.ignore_permissions = True
	doc.cancel()
	esc = frappe.utils.escape_html
	doc.add_comment("Comment", _("Returned in transit by {0}: disposition cancelled, {1} "
		"received back on {2} (reverses {3}).").format(
		esc(frappe.session.user), esc(doc.serial), esc(receipt), esc(issue.name)))

	if order:
		_channel_call(link, "hold", doc.serial, order)
		_require_returned_hold(doc, link, order)
		sale = {"doctype": order.doctype, "name": order.name}
		next_step = _("Serial {0} is back on hold for {1}. Open this disposition to re-ship "
			"the returned unit or resolve its refund.").format(doc.serial, order.name)
		order.add_comment("Comment", _("Serial {0} returned in transit and is held for this order. "
			"Open FFL Disposition {1} to re-ship it or resolve the refund.").format(
			esc(doc.serial), esc(doc.name)))
	else:
		sale, next_step = _sale_side(doc)
	return {
		"ok": True,
		"disposition": doc.name,
		"serial": doc.serial,
		"stock_entry": receipt,
		"issue": issue.name,
		"fastbound": _fastbound_outcome(doc),
		"sale": sale,
		"sales_invoice": invoice if invoice and frappe.has_permission("Sales Invoice", "read", doc=invoice) else None,
		"next_step": next_step,
	}


@frappe.whitelist(methods=["POST"])
def reship_returned_unit(disposition: str, tracking_number: str, carrier: str = "") -> dict:
	"""Book a replacement disposition for one returned marketplace serial.

	Args:
	    disposition: Cancelled FFL Disposition that received the returned serial.
	    tracking_number: Tracking number for the replacement shipment.
	    carrier: Optional carrier name.

	Returns:
	    The replacement disposition name. The channel order and invoice remain
	    booked. Staff enter the new tracking on the marketplace separately.

	Permissions:
	    Managers only.
	"""
	frappe.only_for(RETURN_IN_TRANSIT_ROLES)
	doc, link, order = _lock_return(disposition)
	_require_channel_return(doc, order)
	if doc.return_reship_disposition:
		return {"ok": True, "disposition": doc.return_reship_disposition}
	_require_unresolved_return(doc, link, order)
	tracking_number, carrier = (tracking_number or "").strip(), (carrier or "").strip()
	if not tracking_number or len(tracking_number) > 140 or len(carrier) > 140:
		frappe.throw(_("Enter a tracking number and optional carrier of at most 140 characters each."))

	invoice = _require_revenue_invoice(link, order.name)
	if _serial_credit_exists(invoice, doc):
		frappe.throw(_("Serial {0} may already have been credited. Review the credit note before re-shipping.").format(
			doc.serial))
	_channel_call(link, "validate_reship", doc.serial, order)
	destination = _channel_call(link, "destination", order)
	if destination != doc.destination_ffl:
		frappe.throw(_("The receiving FFL changed since the original shipment. Review the order before re-shipping."))

	from ffl_core.compliance.dealer_transfer import book_disposition

	replacement = book_disposition(serial=doc.serial, item=doc.item, link_field=link,
		link_name=order.name, destination=destination, disposition_type=doc.disposition_type,
		company=doc.company, notes=_("Replacement shipment for returned disposition {0}.").format(doc.name))
	if not replacement or not frappe.db.get_value("FFL Disposition", replacement, "stock_entry"):
		frappe.throw(_("A replacement stock issue could not be booked for serial {0}.").format(doc.serial))
	tracking = {
		"reship_tracking_number": tracking_number, "reship_carrier": carrier,
	}
	# The original disposition may have been explicitly marked outside the bound book.
	if (doc.fastbound_sync_error or "").startswith(NOT_IN_BOOK_PREFIX):
		tracking["fastbound_sync_error"] = doc.fastbound_sync_error
	frappe.db.set_value("FFL Disposition", replacement, tracking, update_modified=False)
	frappe.db.set_value("FFL Disposition", doc.name, "return_reship_disposition", replacement,
		update_modified=False)
	channel = _CHANNELS[link]
	frappe.db.set_value("Serial No", doc.serial, {
		channel.reserved_field: 0, channel.order_field: "",
	}, update_modified=False)
	esc = frappe.utils.escape_html
	order.add_comment("Comment", _("Returned serial {0} re-shipped on disposition {1}.").format(
		esc(doc.serial), esc(replacement)))
	return {"ok": True, "disposition": replacement, "next_step": _(
		"Replacement disposition {0} booked. Update the tracking number on the sales channel.").format(replacement)}


@frappe.whitelist(methods=["POST"])
def resolve_returned_unit_refund(disposition: str, credit_note: str = "", goods=None, shipping=None,
		tax=None, fee=None, refund_reference: str = "") -> dict:
	"""Book the refund for a returned marketplace serial and release it.

	Without credit_note the credit note is built and submitted here, from the
	channel's refund (preview_returned_unit_refund shows the same figures), and the
	refund payment is booked against it: a web order's from Woo Clearing on the
	refund date; a GunBroker order's from the check deposit account when
	refund_reference (the refund check number) is given. With credit_note, a
	credit note already submitted by hand is checked and used instead.

	Args:
	    disposition: Cancelled FFL Disposition that received the returned serial.
	    credit_note: Optional submitted return against the order revenue invoice,
	        naming the serial on a credited line, with Update Stock turned off.
	    goods: GunBroker only: goods refunded for this unit (default: its line).
	    shipping: GunBroker only: shipping refunded (default: all not yet credited).
	    tax: GunBroker only: marketplace sales tax GunBroker refunded to the buyer.
	    fee: GunBroker only: marketplace service fee GunBroker refunded to the buyer.
	    refund_reference: GunBroker only: refund check number; books the payment.

	Returns:
	    {"ok", "credit_note", "payment_entry" (or None), "next_step"}.

	Raises:
	    frappe.ValidationError: The unit is already resolved or not a channel
	        return; a web order's refund is not recorded or its breakdown not read
	        yet; or the credit would take back more than the invoice booked or
	        than the channel refunded.

	Permissions:
	    Managers only.
	"""
	frappe.only_for(RETURN_IN_TRANSIT_ROLES)
	doc, link, order = _lock_return(disposition)
	_require_channel_return(doc, order)
	if credit_note and doc.return_credit_note == credit_note:
		return {"ok": True, "credit_note": credit_note, "payment_entry": None}
	if not credit_note and doc.return_credit_note:
		return {"ok": True, "credit_note": doc.return_credit_note, "payment_entry": None}
	_require_unresolved_return(doc, link, order)
	invoice = _require_revenue_invoice(link, order.name)
	frappe.has_permission("Sales Invoice", "read", doc=invoice, throw=True)
	original = frappe.get_doc("Sales Invoice", invoice)
	if not _has_serial_line(original, doc, 1):
		frappe.throw(_("Invoice {0} does not name serial {1} on the matching item line.").format(
			invoice, doc.serial))

	payment = None
	if credit_note:
		credit = frappe.get_doc("Sales Invoice", credit_note, for_update=True)
		credit.check_permission("read")
		if credit.docstatus != 1 or not credit.is_return or credit.return_against != invoice or credit.update_stock:
			frappe.throw(_("Select a submitted credit note against {0} with Update Stock turned off.").format(invoice))
		if not _has_serial_line(credit, doc, -1):
			frappe.throw(_("The invoice and credit note must both name serial {0} on the matching item line.").format(
				doc.serial))
		_check_credits(link, order, original, _credits_against(original, credit))
	else:
		plan = _refund_plan(doc, link, order, original, goods=goods, shipping=shipping, tax=tax, fee=fee,
			refund_reference=refund_reference)
		credit = _build_credit(original, doc, plan)
		_check_credits(link, order, original, _credits_against(original, credit))
		credit.insert()
		credit.submit()
		if plan.get("payment"):
			payment = _book_refund_payment(credit, plan["payment"])
		_channel_call(link, "after_refund", order, credit, payment)

	frappe.db.set_value("FFL Disposition", doc.name, "return_credit_note", credit.name, update_modified=False)
	_channel_call(link, "release", doc.serial, order)
	if channel_reservations(doc.serial, row=_locked_serial(doc)):
		frappe.throw(_("The channel hold on {0} could not be released.").format(doc.serial))
	esc = frappe.utils.escape_html
	order.add_comment("Comment", _("Released returned serial {0} after credit note {1}{2}.").format(
		esc(doc.serial), esc(credit.name), _(" and refund payment {0}").format(esc(payment)) if payment else ""))
	next_step = _("Returned serial {0} released.").format(doc.serial)
	if not credit_note and not payment:
		next_step += " " + _("Record the refund payment against {0} when the refund is paid.").format(credit.name)
	return {"ok": True, "credit_note": credit.name, "payment_entry": payment, "next_step": next_step}


@frappe.whitelist(methods=["GET"])
def preview_returned_unit_refund(disposition: str, goods=None, shipping=None, tax=None, fee=None,
		refund_reference: str = "") -> dict:
	"""Show the credit note and refund payment Resolve Refund would book, without booking.

	Args:
	    disposition: Cancelled FFL Disposition that received the returned serial.
	    goods: GunBroker only: goods refunded for this unit.
	    shipping: GunBroker only: shipping refunded.
	    tax: GunBroker only: marketplace sales tax refunded to the buyer.
	    fee: GunBroker only: marketplace service fee refunded to the buyer.
	    refund_reference: GunBroker only: refund check number.

	Returns:
	    {"sales_invoice", "channel" ("woo" | "gunbroker"), "manual" (true when the
	    refund cannot be split onto this unit: make the credit note by hand and pass
	    it as credit_note; the reason is in notes), "editable" (whether
	    goods / shipping / tax / fee may be entered), "posting_date", "lines":
	    [{"label", "account", "amount"}] (goods first), "total", "payment":
	    {"account", "amount", "posting_date", "reference"} or None, "notes": [str]}.

	Permissions:
	    Managers only.
	"""
	frappe.only_for(RETURN_IN_TRANSIT_ROLES)
	doc = frappe.get_doc("FFL Disposition", disposition)
	doc.check_permission("read")
	link = _channel_link(doc)
	order_name = doc.get(link) if link else None
	_require_channel_return(doc, order_name)
	if doc.return_credit_note or doc.return_reship_disposition:
		frappe.throw(_("Disposition {0} has already been resolved.").format(doc.name))
	order = frappe.get_doc(_CHANNELS[link].doctype, order_name)
	invoice = _require_revenue_invoice(link, order.name)
	frappe.has_permission("Sales Invoice", "read", doc=invoice, throw=True)
	original = frappe.get_doc("Sales Invoice", invoice)
	if not _has_serial_line(original, doc, 1):
		frappe.throw(_("Invoice {0} does not name serial {1} on the matching item line.").format(
			invoice, doc.serial))
	try:
		plan = _refund_plan(doc, link, order, original, goods=goods, shipping=shipping, tax=tax, fee=fee,
			refund_reference=refund_reference)
	except ManualCreditRequired as e:
		frappe.clear_messages()
		return {"sales_invoice": invoice, "channel": "woo" if link == "woo_online_order" else "gunbroker",
			"manual": True, "editable": False, "posting_date": None, "lines": [], "total": None,
			"payment": None, "notes": [str(e)]}
	credit = _build_credit(original, doc, plan)
	_check_credits(link, order, original, _credits_against(original, credit))
	lines = [{"label": _("Goods"), "account": None, "amount": plan["goods"]}] + [
		{"label": plan["labels"].get(a, a), "account": a, "amount": amt} for a, amt in plan["charges"].items()]
	payment = plan.get("payment")
	return {
		"sales_invoice": invoice, "channel": "woo" if link == "woo_online_order" else "gunbroker",
		"editable": bool(plan.get("editable")), "posting_date": str(plan["posting_date"]),
		"lines": lines, "total": _plan_total(plan),
		"payment": {"account": _payment_account(payment, original.company), "amount": _plan_total(plan),
			"posting_date": str(payment.get("posting_date") or plan["posting_date"]),
			"reference": payment.get("reference")} if payment else None,
		"notes": plan.get("notes") or [],
	}


def _channel_link(doc) -> str | None:
	links = [field for field in _CHANNELS if doc.get(field)]
	if len(links) > 1:
		frappe.throw(_("Disposition {0} links to more than one channel order.").format(doc.name))
	return links[0] if links else None


def _lock_return(disposition: str):
	"""Lock in reservation order: Item, channel order, disposition, then serial."""
	if not frappe.db.exists("FFL Disposition", disposition):
		frappe.throw(_("FFL Disposition {0} not found.").format(disposition))
	hint = frappe.get_doc("FFL Disposition", disposition)
	link = _channel_link(hint)
	order = None
	if link:
		lock_item_reservations(hint.item)
		order = frappe.get_doc(_CHANNELS[link].doctype, hint.get(link), for_update=True)
	doc = frappe.get_doc("FFL Disposition", disposition, for_update=True)
	if (_channel_link(doc), doc.item, doc.serial) != (link, hint.item, hint.serial) or (
			order and doc.get(link) != order.name):
		frappe.throw(_("The disposition changed while the return was being opened. Reload it and try again."))
	if order:
		doc.check_permission("read")
		_locked_serial(doc)
	return doc, link, order


def unresolved_return_serials(link_field: str, order_name: str) -> set[str]:
	"""Current read under the channel order lock, for cancellation and refund writers."""
	if link_field not in _CHANNELS or not frappe.db.has_column("FFL Disposition", "return_credit_note"):
		return set()
	disp = frappe.qb.DocType("FFL Disposition")
	rows = (frappe.qb.from_(disp).select(disp.serial)
		.where((disp[link_field] == order_name) & (disp.docstatus == 2)
			& (disp.return_stock_entry != "")
			& ((disp.return_reship_disposition == "") | disp.return_reship_disposition.isnull())
			& ((disp.return_credit_note == "") | disp.return_credit_note.isnull()))
		.for_update().run())
	return {serial for serial, in rows}


def _locked_serial(doc):
	from ffl_core.reservations import channel_reserve_columns

	row = frappe.db.get_value("Serial No", doc.serial,
		["item_code", "status", "warehouse", *channel_reserve_columns()], as_dict=True, for_update=True)
	if not row or row.item_code != doc.item:
		frappe.throw(_("Serial {0} no longer belongs to item {1}.").format(doc.serial, doc.item))
	return row


def _check_channel_hold(doc, link: str, order):
	row = _locked_serial(doc)
	channel = _CHANNELS[link]
	if any(hold["field"] != channel.reserved_field or hold["ref"] != order.name
			for hold in channel_reservations(doc.serial, row=row)):
		frappe.throw(_("Serial {0} is already held for another sale.").format(doc.serial))
	return row


def _require_returned_hold(doc, link: str, order) -> None:
	row = _check_channel_hold(doc, link, order)
	channel = _CHANNELS[link]
	if (row.status != "Active" or not row.warehouse or not cint(row.get(channel.reserved_field))
			or row.get(channel.order_field) != order.name):
		frappe.throw(_("Serial {0} is not in stock and held for {1}.").format(doc.serial, order.name))


def _require_channel_return(doc, order) -> None:
	if not order or doc.docstatus != 2 or not doc.return_stock_entry:
		frappe.throw(_("This disposition does not have a marketplace return in transit."))


def _require_unresolved_return(doc, link: str, order) -> None:
	if doc.return_reship_disposition or doc.return_credit_note:
		frappe.throw(_("This return has already been resolved."))
	if frappe.db.get_value("Stock Entry", doc.return_stock_entry, "docstatus", for_update=True) != 1:
		frappe.throw(_("The return receipt is no longer submitted."))
	if doc.fastbound_id or _fastbound_error_needs_review(doc):
		frappe.throw(_("The original disposition has not finished reversing in FastBound. Check its sync status."))
	if _later_book_entry(doc):
		frappe.throw(_("The bound book already has a later entry for serial {0}.").format(doc.serial))
	_require_returned_hold(doc, link, order)


def _fastbound_error_needs_review(doc) -> bool:
	error = doc.fastbound_sync_error or ""
	return bool(error and not error.startswith(NOT_IN_BOOK_PREFIX))


def _channel_call(link: str, method: str, *args):
	return frappe.get_attr(f"{_CHANNELS[link].adapter}.{method}")(*args)


def _revenue_invoice(link: str, order: str, *, lock: bool = False) -> str | None:
	return frappe.db.get_value("Sales Invoice",
		{link: order, "docstatus": 1, "is_return": 0}, "name", for_update=lock)


def _require_revenue_invoice(link: str, order: str) -> str:
	invoice = _revenue_invoice(link, order, lock=True)
	if not invoice:
		frappe.throw(_("There is no submitted revenue invoice for {0}. Ask accounting to review this order.").format(
			order))
	return invoice


def _has_serial_line(invoice, doc, direction: int) -> bool:
	for row in invoice.items:
		if row.item_code != doc.item or direction * flt(row.qty) < 1:
			continue
		serials = serials_for_line(row)
		if doc.serial in serials and direction * flt(row.qty) == len(set(serials)):
			return True
	return False


def _check_credits(link, order, original, credits) -> None:
	_check_credit_charges(original, credits)
	_channel_call(link, "validate_credit", order, credits)


def _money(value, label: str):
	"""A manager-entered amount: None stays None (use the default), else >= 0."""
	if value in (None, ""):
		return None
	try:
		amount = flt(float(str(value).replace(",", "").replace("$", "").strip()), 2)
	except ValueError:
		frappe.throw(_("{0} must be an amount.").format(label))
	if amount < 0:
		frappe.throw(_("{0} cannot be negative.").format(label))
	return amount


def _serial_line(invoice, doc):
	for row in invoice.items:
		if row.item_code == doc.item and flt(row.qty) > 0 and doc.serial in serials_for_line(row):
			return row
	return None


def unit_net(invoice, doc) -> float:
	"""The returned unit's share of its line's net amount (after any invoice discount)."""
	row = _serial_line(invoice, doc)
	return flt(flt(row.base_net_amount) / flt(row.qty), 2) if row and flt(row.qty) else 0.0


def remaining_charges(original, credits) -> dict[str, float]:
	"""{account: what the invoice books there and no credit note has taken back yet}."""
	left = _charges_by_account(original, 1)
	for credit in credits:
		for account, amount in _charges_by_account(credit, -1).items():
			left[account] = left.get(account, 0.0) - amount
	return {a: flt(v, 2) for a, v in left.items()}


def _refund_plan(doc, link, order, original, **entered) -> dict:
	"""The channel's figures for this unit's credit note, checked for shape here.

	A plan is {"goods", "charges": {account: amount}, "labels": {account: label},
	"posting_date", "payment": {"mode", "reference", "remarks", "posting_date"} | None,
	"editable", "notes"}. Amounts are positive: what the buyer got back."""
	prior = [frappe.get_doc("Sales Invoice", n) for n in frappe.get_all("Sales Invoice", filters={
		"return_against": original.name, "docstatus": 1, "is_return": 1}, pluck="name", order_by="name")]
	values = {k: _money(entered.get(k), k.capitalize()) for k in ("goods", "shipping", "tax", "fee")}
	plan = _channel_call(link, "refund_plan", order, doc, original, prior, values,
		(entered.get("refund_reference") or "").strip())
	plan["goods"] = flt(plan["goods"], 2)
	plan["charges"] = {a: flt(v, 2) for a, v in plan["charges"].items() if flt(v, 2) > 0.005}
	if plan["goods"] < -0.005:
		frappe.throw(_("The refund leaves a negative goods amount for serial {0}. Review the order.").format(doc.serial))
	if _plan_total(plan) <= 0.005:
		frappe.throw(_("No refund is recorded for serial {0} that is not already on a credit note.").format(doc.serial),
			title=_("No Refund Recorded"))
	cap = unit_net(original, doc)
	if plan["goods"] > cap + 0.005:
		frappe.throw(_("Goods of {0} exceed what serial {1} sold for ({2}).").format(
			flt(plan["goods"], 2), doc.serial, cap), title=_("Credit Note Charges"))
	return plan


def books_closed(company: str, day) -> bool:
	"""Are the books closed for ``day``, in any of the three ways ERPNext closes them?

	An Accounting Period closes one document type at a time. A sale posts all three
	below, so one of them closed is enough to date the whole sale today.
	"""
	day = getdate(day)
	frozen = frappe.db.get_value("Company", company, "accounts_frozen_till_date")
	if frozen and day <= getdate(frozen):
		return True
	if frappe.db.exists("Period Closing Voucher",
			{"company": company, "docstatus": 1, "period_end_date": (">=", day)}):
		return True
	return bool(frappe.get_all("Accounting Period", limit=1, filters=[
		["company", "=", company], ["disabled", "=", 0],
		["start_date", "<=", day], ["end_date", ">=", day],
		["Closed Document", "closed", "=", 1],
		["Closed Document", "document_type", "in",
			["Sales Invoice", "Payment Entry", "Journal Entry"]]]))


def open_posting_date(company: str, date):
	"""*date*, or today when the books are closed for *date*."""
	from frappe.utils import today

	day = getdate(date or today())
	return getdate(today()) if books_closed(company, day) else day


def _plan_total(plan) -> float:
	return flt(plan["goods"] + sum(plan["charges"].values()), 2)


def _build_credit(original, doc, plan):
	"""A non-stock credit note for the one returned unit, carrying exactly the plan."""
	from erpnext.controllers.sales_and_purchase_return import make_return_doc

	credit = make_return_doc("Sales Invoice", original.name)
	source = _serial_line(original, doc)
	keep = next((r for r in credit.items if r.get("sales_invoice_item") == source.name), None) \
		or next((r for r in credit.items if r.item_code == doc.item), None)
	credit.set("items", [keep])
	keep.idx = 1
	keep.qty = keep.stock_qty = -1
	keep.serial_no = doc.serial
	keep.serial_and_batch_bundle = None
	keep.use_serial_batch_fields = 1
	keep.price_list_rate = keep.rate = plan["goods"]
	keep.discount_percentage = keep.discount_amount = keep.margin_rate_or_amount = 0
	credit.update_stock = 0
	credit.discount_amount = credit.additional_discount_percentage = 0
	credit.disable_rounded_total = 1
	credit.is_pos = 0
	credit.set("payments", [])
	taxes = []
	for row in credit.taxes:
		amount = plan["charges"].get(row.account_head)
		if amount and row.account_head not in {t.account_head for t in taxes}:
			row.charge_type, row.tax_amount = "Actual", -amount
			row.included_in_print_rate = 0
			taxes.append(row)
	missing = set(plan["charges"]) - {t.account_head for t in taxes}
	if missing:
		frappe.throw(_("Invoice {0} has no {1} row to credit.").format(original.name, ", ".join(sorted(missing))))
	for idx, row in enumerate(taxes, start=1):
		row.idx = idx
	credit.set("taxes", taxes)
	credit.taxes_and_charges = None
	credit.posting_date = plan["posting_date"]
	credit.set_posting_time = 1
	credit.remarks = _("Refund for serial {0}, returned in transit on {1}.").format(ledger_serial(doc.serial), doc.name)
	credit.flags.ignore_permissions = True
	credit.run_method("calculate_taxes_and_totals")
	return credit


def _payment_account(payment, company):
	from ffl_core.api.manual_order import _mode_of_payment_account
	return _mode_of_payment_account(payment["mode"], company) if payment else None


def _book_refund_payment(credit, payment) -> str:
	"""Pay the buyer back against the credit note, so it is not left outstanding."""
	from ffl_core.api.manual_order import _book_payment_entry

	credit.reload()
	# amount None: get_payment_entry pays the credit note's whole (negative) outstanding as a Pay entry.
	return _book_payment_entry(credit, payment["mode"], None,
		payment.get("reference"), posting_date=payment.get("posting_date") or credit.posting_date,
		remarks=payment.get("remarks"))


def _credits_against(original, credit) -> list:
	"""Every submitted credit note against the revenue invoice, this one included:
	the limits below hold for what has been credited in total, not per note."""
	names = set(frappe.get_all("Sales Invoice", filters={
		"return_against": original.name, "docstatus": 1, "is_return": 1}, pluck="name"))
	names.discard(credit.name)
	return [credit, *(frappe.get_doc("Sales Invoice", n) for n in sorted(names))]


def _charges_by_account(invoice, sign: int) -> dict[str, float]:
	out: dict[str, float] = {}
	for row in invoice.get("taxes") or []:
		out[row.account_head] = out.get(row.account_head, 0.0) + sign * flt(row.tax_amount)
	return out


def _check_credit_charges(original, credits) -> None:
	"""A credit note made with Create > Return negates every Actual tax and freight row
	whole. That is right only for a full refund: a partial one would take back tax the
	store still owes, or freight the buyer did not get back. Refuse a credit that takes
	more off any tax / charge account than the invoice booked there, any account the
	invoice did not carry (on a marketplace order, the store's own sales tax), or more
	than the invoice's total."""
	booked = _charges_by_account(original, 1)
	credited: dict[str, float] = {}
	for credit in credits:
		for account, amount in _charges_by_account(credit, -1).items():
			credited[account] = credited.get(account, 0.0) + amount
	for account, amount in credited.items():
		if account not in booked and abs(amount) > 0.005:
			frappe.throw(_("The credit note books {0}, which invoice {1} does not carry. Remove that row.").format(
				account, original.name), title=_("Credit Note Charges"))
		if amount < -0.005:
			frappe.throw(_("The credit note adds {0} to {1}; a credit note may only take charges back.").format(
				flt(-amount, 2), account), title=_("Credit Note Charges"))
		if amount > booked.get(account, 0.0) + 0.005:
			frappe.throw(_("Credit notes against {0} take {1} off {2}, more than the invoice booked there ({3}). "
				"Enter only what the buyer got back.").format(original.name, flt(amount, 2), account,
				flt(booked.get(account), 2)), title=_("Credit Note Charges"))
	if sum(abs(flt(c.grand_total)) for c in credits) > flt(original.grand_total) + 0.005:
		frappe.throw(_("Credit notes against {0} add up to more than the invoice.").format(original.name),
			title=_("Credit Note Charges"))


def _serial_credit_exists(invoice: str, doc) -> bool:
	si = frappe.qb.DocType("Sales Invoice")
	credits = (frappe.qb.from_(si).select(si.name)
		.where((si.return_against == invoice) & (si.docstatus == 1) & (si.is_return == 1))
		.for_update().run())
	for name, in credits:
		credit = frappe.get_doc("Sales Invoice", name, for_update=True)
		for row in credit.items:
			if row.item_code == doc.item and flt(row.qty) < 0:
				serials = serials_for_line(row)
				if not serials or doc.serial in serials:
					return True
	return False


def _check_returnable(doc):
	"""Every refusal, before anything is written. Returns the Material Issue."""
	if doc.docstatus != 1:
		frappe.throw(_("{0} is not a submitted disposition.").format(doc.name))
	if doc.disposition_type not in SHIPPED_TYPES:
		frappe.throw(_("{0} is a {1} disposition. Return in transit is for a gun shipped "
			"to another licensee (FFL Transfer, Dealer Transfer or Return).").format(
			doc.name, doc.disposition_type), title=_("Not a Shipment"))
	se_name = (doc.get("stock_entry") or "").strip()
	if not se_name:
		frappe.throw(_no_issue_message(doc), title=_("Return the Sale Instead"))
	issue = frappe.get_doc("Stock Entry", se_name)
	if issue.docstatus != 1 or issue.stock_entry_type != "Material Issue":
		frappe.throw(_("{0}'s stock entry {1} is not a submitted Material Issue, so there "
			"is nothing to reverse.").format(doc.name, se_name))

	later = _later_book_entry(doc)
	if later:
		frappe.throw(_("{0} {1} records {2} after this disposition. The bound book has "
			"moved on, so this shipment cannot be undone: a gun the dealer received and "
			"sent back is a new acquisition from that dealer.").format(
			_(later[0]), later[1], doc.serial), title=_("Later Bound-Book Entry"))

	sn = frappe.db.get_value("Serial No", doc.serial, ["status", "warehouse"], as_dict=True, for_update=True)
	if sn and sn.status == "Active" and sn.warehouse:
		frappe.throw(_("{0} is already back in stock ({1}). If a manual receipt brought it "
			"back, cancel that receipt first, then run Return in transit again.").format(
			doc.serial, sn.warehouse), title=_("Already in Stock"))
	return issue


def _no_issue_message(doc) -> str:
	dn = (doc.get("delivery_note") or "").strip()
	if dn:
		return _("{0} left stock on Delivery Note {1}, not on a Material Issue of this "
			"disposition. Book the return on {1} (a Delivery Note return) to bring the gun "
			"back, then cancel this disposition.").format(doc.serial, dn)
	si = (doc.get("sales_invoice") or "").strip()
	if si:
		return _("{0} left stock on Sales Invoice {1}, not on a Material Issue of this "
			"disposition. Bringing it back is a return of that sale: book a credit note "
			"(Update Stock) on {1}, then cancel this disposition.").format(doc.serial, si)
	return _("{0} did not take {1} out of stock itself, so there is no stock issue to "
		"reverse.").format(doc.name, doc.serial)


def _later_book_entry(doc) -> tuple[str, str] | None:
	"""A submitted acquisition or disposition of the same gun booked after this one."""
	for doctype in ("FFL Acquisition", "FFL Disposition"):
		name = frappe.db.get_value(doctype, {
			"serial": doc.serial, "docstatus": 1, "name": ("!=", doc.name),
			"creation": (">", doc.creation),
		}, "name")
		if name:
			return doctype, name
	return None


def _receive_back(doc, issue) -> str:
	"""Material Receipt mirroring the issue's row for this serial; returns its name."""
	rows = [r for r in issue.items if doc.serial in serials_for_line(r)]
	if len(rows) != 1 or not rows[0].s_warehouse:
		frappe.throw(_("{0} has no single row issuing {1} to reverse.").format(
			issue.name, doc.serial))
	row = rows[0]
	value = -flt(frappe.db.get_value("Stock Ledger Entry", {
		"voucher_type": "Stock Entry", "voucher_no": issue.name,
		"voucher_detail_no": row.name, "is_cancelled": 0,
	}, "stock_value_difference"))
	receipt_row = serialized_receipt_row(item_code=doc.item, qty=1,
		warehouse=row.s_warehouse, basic_rate=value, serial=doc.serial)
	receipt_row.update({
		"expense_account": row.expense_account,
		"cost_center": row.cost_center,
		# A custody gun is held at zero cost by design (issue_serial issues it so).
		"allow_zero_valuation_rate": 1 if not value else 0,
	})
	se = frappe.get_doc({
		"doctype": "Stock Entry",
		"stock_entry_type": "Material Receipt",
		"company": issue.company,
		"remarks": _("Return in transit: reverses FFL Disposition {0} ({1}), Material "
			"Issue {2}.").format(doc.name, doc.disposition_type, issue.name),
		"items": [receipt_row],
	})
	se.flags.ignore_permissions = True
	se.insert()
	se.submit()
	return se.name


def _fastbound_outcome(doc) -> str:
	"""What the disposition's on_cancel did on FastBound: the same switch its delete hook
	(ffl_integrations.fastbound.tasks.cancel_disposition_on_cancel) checks."""
	try:
		enabled = frappe.get_attr("ffl_integrations.integration_gate.fastbound_enabled")()
	except (ImportError, AttributeError):
		enabled = False  # ffl_integrations not installed: there is no FastBound
	if not enabled:
		return "disabled"
	return "undispose_queued" if (doc.fastbound_id or "").strip() else "not_pushed"


def _reset_shipping(si: str) -> None:
	"""The gun is back, so the order is not shipped: clear the stamp shipstation_pushed()
	reads, or Mark Shipped answers "already" and the Ship push skips. ShipStation is not
	called; a linked order there is only unlinked and named on the invoice."""
	from ffl_core.api.manual_order import shipstation_pushed

	if not frappe.db.has_column("Sales Invoice", "shipstation_status"):
		return
	cur = frappe.db.get_value("Sales Invoice", si,
		["shipstation_order_id", "shipstation_status"], as_dict=True, for_update=True)
	if not cur or not shipstation_pushed(cur.shipstation_order_id, cur.shipstation_status):
		return
	frappe.db.set_value("Sales Invoice", si,
		{"shipstation_order_id": "", "shipstation_status": "Not Requested"},
		update_modified=False)
	esc = frappe.utils.escape_html
	old = (cur.shipstation_order_id or "").strip()
	frappe.get_doc("Sales Invoice", si).add_comment("Comment", _(
		"Firearm returned in transit: shipping reset (was {0}{1}). Ship again for a new "
		"shipment.").format(esc(cur.shipstation_status or ""),
		_(", ShipStation shipment {0}").format(esc(old)) if old else ""))


def _sale_side(doc) -> tuple[dict | None, str | None]:
	si = (doc.get("sales_invoice") or "").strip()
	if not si:
		return None, None
	_reset_shipping(si)
	return {"doctype": "Sales Invoice", "name": si}, _(
		"{0} is back on the Pending Order queue with {1}: Dispose to ship it again, or "
		"Cancel Order to refund the buyer.").format(si, doc.serial)
