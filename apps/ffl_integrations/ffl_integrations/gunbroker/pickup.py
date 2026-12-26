"""In-store pickup of a GunBroker order: the buyer named this store as the receiving dealer.

Nothing ships, and booking a transfer to ourselves would put a disposition that never happened
into the bound book. The gun goes out on a retail 4473, and a retail 4473 hangs off a POS
Invoice, so Pickup opens the $0 ticket a counter order's pickup uses
(ffl_core.api.counter_pickup): it carries the 4473 and the stock, never money.

The money stays on the GunBroker Sales Invoice, which the marketplace tax, the seller fee, the
receipt, the audits and the cash-basis report are all read from. It is raised when the ticket is
submitted, as Dispose raises it for a shipped order: on the day the gun left. A 4473 that is
denied has booked nothing, and the ticket is simply deleted.

An order with no regulated firearm has no 4473 to run and is handed over on the spot.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from ffl_core.api.counter_pickup import open_free_ticket
from ffl_core.firearm import is_own_license
from ffl_core.pos_draft import open_drafts_by, open_shift
from ffl_core.serials import serials_for_line
from ffl_integrations.gunbroker import fulfillment
from ffl_integrations.gunbroker.orders import ORDER_DOCTYPE, UNWOUND_STATUSES

# POS Invoice → the GunBroker Order whose gun it hands over.
LINK_FIELD = "gunbroker_order"


def is_pickup(order) -> bool:
	return is_own_license(order.ffl_number or "")


def open_tickets(names: list[str]) -> dict[str, str]:
	"""``{order: its open ticket}`` in one query, for the Pending Order page."""
	return open_drafts_by(LINK_FIELD, names)


@frappe.whitelist()
def pickup_gb_order(gunbroker_order: str) -> dict:
	"""Hand a GunBroker order whose buyer named this store as the dealer to the counter.

	Opens (or returns) the DRAFT $0 POS Invoice the 4473 runs on. The order stays on Pending
	Order until that ticket is submitted. An order with no regulated firearm needs no 4473 and
	is finished on the spot.

	Args:
	    gunbroker_order: GunBroker Order name (paid, Pending Fulfillment, our own licence).

	Returns:
	    {"ok": True, "pos_invoice": name or None, "already": bool, "order_status": status}.

	Permissions:
	    Counter roles.
	"""
	frappe.only_for(fulfillment._ROLES)
	# Two clicks, one ticket: the second waits here and then reads the first one's ticket.
	frappe.db.get_value(ORDER_DOCTYPE, gunbroker_order, "name", for_update=True)
	existing = frappe.db.get_value("POS Invoice", {LINK_FIELD: gunbroker_order, "docstatus": 0}, "name", for_update=True)
	order = frappe.get_doc(ORDER_DOCTYPE, gunbroker_order)
	if existing:
		return {"ok": True, "pos_invoice": existing, "already": True, "order_status": order.order_status}
	if not is_pickup(order):
		frappe.throw(_("{0} ships to {1}, so it is not an in-store pickup. Use Dispose.").format(
			order.name, order.ffl_number or _("the buyer")), title=_("Not a Pickup"))
	order = fulfillment._with_blocked_lines_retried(order)
	fulfillment._require_ready_to_dispose(order, pickup=True)
	regulated = fulfillment._units_by_kind(order)[0]
	if not regulated:
		_hand_over(order)
		return {"ok": True, "pos_invoice": None, "already": False, "order_status": order.order_status}

	from ffl_integrations.gunbroker import revenue

	company = fulfillment._order_company(order)
	guns = [{"item_code": row.item_code, "serial": row.confirmed_serial.strip()} for row in regulated]
	ticket = open_free_ticket(LINK_FIELD, order.name, company=company,
		customer=revenue.resolve_customer(order), pending=guns, shift=open_shift(company),
		remarks=_("In-store pickup for GunBroker order #{0}. The buyer paid on GunBroker, so do not collect "
			"payment. Run the 4473 here, then Complete Order to hand the firearm over.").format(order.gb_order_id))
	order.add_comment("Comment", _("Pickup ticket {0} opened for serial {1}.").format(
		ticket, ", ".join(g["serial"] for g in guns)))
	return {"ok": True, "pos_invoice": ticket, "already": False, "order_status": order.order_status}


def _order_of(doc):
	"""The order this ticket hands over; None for any other document, a return included."""
	name = (doc.get(LINK_FIELD) or "").strip()
	return frappe.get_doc(ORDER_DOCTYPE, name) if name and not cint(doc.get("is_return")) else None


def check_ticket(doc, method: str | None = None) -> None:
	"""POS Invoice validate: a ticket hands over the guns this order holds, and nothing else. It is
	free (counter_pickup.keep_ticket_free) and passes the gate that keeps a GunBroker order's gun off
	every other ticket, so the link alone must never be enough. The order is asked again at submit:
	GunBroker may have cancelled it while the 4473 ran."""
	order = _order_of(doc)
	if not order:
		return
	if not is_pickup(order) or (order.order_status or "") != "Pending Fulfillment":
		frappe.throw(_("GunBroker order {0} is not waiting for a pickup (status: {1}). Delete this ticket. If its 4473 is "
			"already done, have a manager run Redo 4473 first.").format(
			order.name, order.order_status or "—"), title=_("Not a Pickup"))
	regulated = fulfillment._units_by_kind(order)[0]
	guns, codes = {row.confirmed_serial.strip() for row in regulated}, {row.item_code for row in regulated}
	named = [(row, serials_for_line(row)) for row in doc.items if row.item_code]
	stray = [", ".join(serials) or row.item_code for row, serials in named
		if row.item_code not in codes or set(serials) - guns]
	if stray:
		frappe.throw(_("{0} is not on GunBroker order {1}. Ring other items as a separate sale.").format(
			", ".join(stray), order.name), title=_("Not on the order"))
	if doc.docstatus != 1:
		return
	fulfillment._require_ready_to_dispose(order, pickup=True)
	missing = guns - {s for _row, serials in named for s in serials}
	if missing:
		frappe.throw(_("{0} is on GunBroker order {1} too. Hand over the whole order on this ticket.").format(
			", ".join(sorted(missing)), order.name), title=_("Gun missing"))


def close_order_on_submit(doc, method: str | None = None) -> None:
	"""POS Invoice on_submit: the buyer has the gun. A shortage of the order's loose stock stops the
	submit; the invoice never does (Create Invoice on the card retries it)."""
	order = _order_of(doc)
	if order:
		# The 4473's own bound-book entry is this order's exit, for the invoice's gate and every report.
		frappe.db.set_value("FFL Disposition", {"linked_pos_invoice": doc.name, "docstatus": 1},
			LINK_FIELD, order.name, update_modified=False)
		_hand_over(order)


def _hand_over(order) -> None:
	"""Everything Dispose does after the bound book, for goods that left over the counter."""
	regulated, antiques = fulfillment._units_by_kind(order)
	rung_again = fulfillment.stock_already_issued(order)   # after a cancelled ticket: only the gun came back
	retired = fulfillment._retire_antique_units(order, antiques)
	if not rung_again:
		fulfillment._issue_stock_units(order, fulfillment._stock_lines(order))
	fulfillment.clear_sold_serials(order, [row.confirmed_serial.strip() for row in regulated] + retired)
	values = {"order_status": "Transferred", "ships_direct": 0, "picked_up_at": now_datetime()}
	frappe.db.set_value(ORDER_DOCTYPE, order.name, values, update_modified=False)
	order.update(values)
	fulfillment.raise_invoice(order)
	frappe.enqueue("ffl_integrations.gunbroker.pickup.tell_gunbroker", queue="short",
		enqueue_after_commit=True, gunbroker_order=order.name)


def tell_gunbroker(gunbroker_order: str) -> None:
	"""Background: mark the order shipped on GunBroker, which has no word for a pickup. Best effort:
	the gun is with the buyer whatever GunBroker answers."""
	from ffl_integrations.gunbroker.client import GunBrokerClient, GunBrokerError
	from ffl_integrations.notifications import safe_log_error

	order = frappe.db.get_value(ORDER_DOCTYPE, gunbroker_order,
		["gb_order_id", "picked_up_at", "shipping_flag_pushed_at"], as_dict=True)
	if not order or not order.picked_up_at or order.shipping_flag_pushed_at:
		return
	try:
		GunBrokerClient.from_settings().set_order_flags(order.gb_order_id, OrderShipped=True)
	except GunBrokerError:
		safe_log_error(f"GunBroker shipped flag failed for {order.gb_order_id}", frappe.get_traceback())
		return
	frappe.db.set_value(ORDER_DOCTYPE, gunbroker_order, "shipping_flag_pushed_at", now_datetime(),
		update_modified=False)


def reopen_order_on_cancel(doc, method: str | None = None) -> None:
	"""POS Invoice on_cancel: the gun is back on the shelf and still the buyer's. The order returns to
	Pending Order and holds the gun again, unless GunBroker has undone the sale: then the gun is free.
	The invoice stays either way: the money is not what was undone here."""
	order = _order_of(doc)
	if not order or not order.picked_up_at:
		return
	undone = cint(order.gb_status) in UNWOUND_STATUSES
	for row in [] if undone else fulfillment._units_by_kind(order)[0]:
		frappe.db.set_value("Serial No", row.confirmed_serial.strip(), {"gb_reserved": 1, "gb_order": order.name},
			update_modified=False)
	frappe.db.set_value(ORDER_DOCTYPE, order.name, {"picked_up_at": None,
		"order_status": "Cancelled" if undone else "Pending Fulfillment"}, update_modified=False)
	order.add_comment("Comment", (_("Pickup ticket {0} was cancelled. GunBroker had already undone the sale, so the "
		"firearm is free to sell.") if undone else _("Pickup ticket {0} was cancelled. The order is back on Pending "
		"Order, and its firearm is still to be handed over.")).format(doc.name))
