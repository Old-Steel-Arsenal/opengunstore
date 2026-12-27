"""Units a web order is waiting on are not the counter's to sell.

A web sale takes its unit off the shelf at checkout, but its stock exit posts only
when the order ships; a ship-to-store line's unit is the customer's the moment it
arrives. Guns are held by their serial (``woo_reserved``); an accessory has no
serial, so until now the register could ring up the very unit a web customer paid
for. The storefront already counts these units as spoken for
(``store_stock_for_item`` — the Bin less custody and the web lines the store fills);
this refuses a counter sale that would dip into them.

The other way round, an accessory on a counter order that ships later stays in the Bin
until its Delivery Note, so it comes off every channel's count, this gate's included,
from the day of the order (:func:`counter_committed_units`).

A manager (Sales Manager / System Manager) is allowed through — they are standing at
the register and decide — and the invoice notes it.
"""
from __future__ import annotations

import frappe
from frappe.utils import add_days, flt, nowdate

from ffl_core.compliance.channel_invoice import (
	is_channel_mirrored_invoice,
	is_fulfilled_elsewhere,
	pending_queue_exclusions,
)
from ffl_core.firearm import _is_firearm_row, is_firearm_item
from ffl_core.reservations import (channel_claim_block_reason, committed_units, is_uniform_firearm_item,
	notify_channel_commitments_changed)
from ffl_core.serials import serials_for_line
from ffl_core.setup.preorder import LINK_FIELD as PREORDER_LINK

MANAGER_ROLES = ("Sales Manager", "System Manager")
STORE_STOCK_HOOK = "store_stock_for_item"
# The label counter orders carry among the channels' committed units (reservations.committed_units).
COUNTER = "counter"
# An order open longer than this is for staff to close: it no longer keeps a restocked item off sale.
COUNTER_ORDER_DAYS = 90


def _free_on_shelf(item_code) -> int | None:
	"""The shelf as the storefront counts it (ffl_woo_sync's local rules), or None
	on a site without a webshop — nothing is held there.

	Less today's register sales not merged yet: an accessory ticket leaves the Bin
	only at the nightly close (ERPNext's own ``get_pos_reserved_qty`` counts them the
	same way; a return's negative qty puts its unit back), a bundle's components
	included (Packed Item, as inventory_count._open_register_sales reads them). A
	web pickup ticket is left out — its order's lines already count as held. The
	ticket being submitted is still a draft in the database, so it is not counted
	against itself."""
	for path in frappe.get_hooks(STORE_STOCK_HOOK) or []:
		stock = frappe.get_attr(path)(item_code)
		if stock is None:
			return None
		return int(stock.get("qty") or 0) - int(unmerged_register_qty(item_code))
	return None


def unmerged_register_qty(item_code) -> float:
	"""Units of *item_code* on submitted register sales not merged yet (see :func:`_free_on_shelf`):
	still in the Bin, no longer on the shelf. Web pickup tickets are left out."""
	unmerged = 0.0
	for table, qty_col in (("POS Invoice Item", "stock_qty"), ("Packed Item", "qty")):
		unmerged += flt(frappe.db.sql(
			f"""SELECT COALESCE(SUM(c.`{qty_col}`), 0) FROM `tab{table}` c
			INNER JOIN `tabPOS Invoice` pi ON pi.name = c.parent
			WHERE c.item_code = %s AND c.docstatus = 1 AND c.parenttype = 'POS Invoice'
			  AND COALESCE(pi.consolidated_invoice, '') = ''
			  AND COALESCE(pi.woo_online_order, '') = ''""", item_code)[0][0])
	return unmerged


def _owed_to_counter_orders(item_code) -> dict[str, float]:
	"""``{Sales Invoice: units}`` of a non-firearm sold on counter orders that ship later and still in the
	Bin: the lines ``manual_order.deliver_pending_stock_lines`` will deliver. A ship-to-store line owes only
	what has arrived; what is on its way is in no Bin. A gun is held by its serial (``counter_holds``)."""
	item = frappe.db.get_value("Item", item_code, ["is_stock_item", "is_firearm", "item_group"],
		as_dict=True, cache=True)
	if not item or not item.get("is_stock_item") or _is_firearm_row(item):
		return {}
	elsewhere = "".join(f" AND COALESCE(si.`{f}`, '') = ''" for f in pending_queue_exclusions())
	rows = frappe.db.sql(f"""
		SELECT r.parent AS sales_invoice, COALESCE(r.ffl_to_store_distributor, '') AS house,
			SUM(LEAST(r.qty, s.qty - s.delivered_qty)) AS units
		FROM `tabSales Invoice Item` r
		INNER JOIN `tabSales Invoice` si ON si.name = r.parent
		INNER JOIN `tabSales Order Item` s ON s.name = r.so_detail
		WHERE r.item_code = %(item_code)s AND r.delivered_by_supplier = 0
			AND si.docstatus = 1 AND si.update_stock = 0 AND si.is_return = 0
			AND si.posting_date >= %(floor)s
			AND (COALESCE(si.pos_profile, '') != '' OR COALESCE(si.ffl_destination_ffl, '') != '')
			AND s.docstatus = 1 AND s.delivered_qty < s.qty{elsewhere}
		GROUP BY r.parent, house""",
		{"item_code": item_code, "floor": add_days(nowdate(), -COUNTER_ORDER_DAYS)}, as_dict=True)
	owed: dict[str, float] = {}
	for row in rows:
		units = flt(row.units)
		if row.house:
			from ffl_core.api.manual_order import _to_store_line_rows

			units -= sum(line["uncovered"] for line in _to_store_line_rows(row.sales_invoice).get(
				(row.house, item_code), []))
		if units > 0:
			owed[row.sales_invoice] = owed.get(row.sales_invoice, 0) + units
	return owed


def counter_committed_units(item_code) -> int:
	"""``channel_committed_units`` hook: units sold on counter orders that ship later, which no channel
	may sell again (:func:`_owed_to_counter_orders`)."""
	return int(sum(_owed_to_counter_orders(item_code).values()))


counter_committed_units.channel = COUNTER


def free_units(item_code, own_order=None) -> float:
	"""Units of a non-firearm in stock that nobody owns yet: the Bin less what every channel and counter
	order has sold and not shipped (``reservations.committed_units``) and today's register sales.
	*own_order*: the counter order being edited, whose units stay its own. A channel that cannot answer
	is logged and left out: the counter does not wait for a marketplace."""
	from ffl_core.api.item_admin import _get_item_stock

	try:
		sold = sum(committed_units(item_code).values())
	except Exception:  # noqa: BLE001 — see above
		frappe.log_error(title=f"free_units: committed units of {item_code} unknown")
		sold = 0
	own = _owed_to_counter_orders(item_code).get(own_order, 0) if own_order else 0
	on_hand = flt(_get_item_stock([item_code]).get(item_code))
	return max(0.0, on_hand - sold - unmerged_register_qty(item_code) + own)


def counter_order_changed(doc, method=None) -> None:
	"""Sales Invoice ``on_submit`` / ``on_cancel``: a counter order that ships later took accessories off
	the shelf, or gave them back. No stock ledger entry says so, so the channels are told here."""
	if doc.get("update_stock") or doc.get("is_return") or is_fulfilled_elsewhere(doc):
		return
	for item_code in sorted({r.item_code for r in doc.get("items") or [] if r.get("so_detail")}):
		if not is_firearm_item(item_code):
			notify_channel_commitments_changed(item_code, source=COUNTER)


def _held_by(item_code) -> list:
	"""The open web orders holding units of this item (for the message); none without the web store app."""
	if not frappe.db.table_exists("Woo Online Order Line"):
		return []
	return frappe.db.sql_list(
		"""SELECT DISTINCT o.woo_order_id FROM `tabWoo Online Order Line` l
		INNER JOIN `tabWoo Online Order` o ON o.name = l.parent
		WHERE l.item_code = %s AND o.order_status = 'Pending Fulfillment'
		  AND COALESCE(l.lane, '') NOT IN ('direct', 'fds')""", item_code)


def refuse_held_units(doc, method=None) -> None:
	"""``before_submit`` on a POS Invoice, and a Sales Invoice that moves stock:
	each accessory's quantity may not exceed the free shelf. Returns, consolidated
	copies and web orders' own invoices are not counter sales."""
	if doc.get("is_return") or doc.get("is_consolidated") or is_channel_mirrored_invoice(doc):
		return
	if doc.doctype == "Sales Invoice" and not doc.get("update_stock"):
		_say_whose_units_are_in_stock(doc)
		return
	wanted: dict = {}
	for row in doc.get("items") or []:
		if row.get("item_code") and not row.get("serial_no") and not row.get("serial_and_batch_bundle"):
			wanted[row.item_code] = wanted.get(row.item_code, 0) + flt(row.get("stock_qty") or row.get("qty"))
	short = []
	for item_code, qty in wanted.items():
		if frappe.db.get_value("Item", item_code, "has_serial_no") or not frappe.db.get_value(
				"Item", item_code, "is_stock_item"):
			continue
		free = _free_on_shelf(item_code)
		if free is None:
			continue
		# A pre-order's hand-over ticket sells the units put by for that order: the storefront's
		# count already took them off (they are the pre-orders' committed units), so they go back.
		free += preorder_units_on(doc, item_code)
		if qty <= free:
			continue
		short.append((item_code, qty, free, _held_by(item_code), _owed_to_counter_orders(item_code)))
	if not short:
		return
	lines = []
	for code, qty, free, web, counter in short:
		holders = [f"#{o}" for o in web] + list(counter)
		lines.append(frappe._("{0}: selling {1}, only {2} free. The rest is held for {3}.").format(
			code, frappe.format(qty), max(free, 0), ", ".join(holders) or frappe._("other orders")))
	if set(MANAGER_ROLES) & set(frappe.get_roles()):
		doc.add_comment("Info", frappe._("Manager sold units held for other orders: ") + " ".join(lines))
		return
	frappe.throw("<br>".join(lines) + "<br>" + frappe._(
		"Ship those orders first, or ask a manager to ring this sale."),
		title=frappe._("Held for a web order") if any(web for *_rest, web, _counter in short)
			else frappe._("Held for another order"))


def _say_whose_units_are_in_stock(doc) -> None:
	"""A counter order that ships later may be taken for goods that are not here yet, so it is not
	refused. When units are here but sold already, the clerk is told on which orders."""
	if is_fulfilled_elsewhere(doc):
		return
	wanted: dict = {}
	for row in doc.get("items") or []:
		if row.get("so_detail") and not row.get("delivered_by_supplier") and not row.get("ffl_to_store_distributor") \
				and not is_firearm_item(row.item_code):
			wanted[row.item_code] = wanted.get(row.item_code, 0) + flt(row.get("stock_qty") or row.get("qty"))
	for item_code, qty in wanted.items():
		free = free_units(item_code)
		if qty <= free:
			continue
		holders = [f"#{o}" for o in _held_by(item_code)] + list(_owed_to_counter_orders(item_code))
		if holders:
			frappe.msgprint(frappe._("{0}: {1} needed, {2} free in the store. It is also sold on {3}. Order more, or "
				"this order cannot ship.").format(frappe.utils.escape_html(item_code), f"{qty:g}", f"{free:g}",
					", ".join(holders)), alert=True, indicator="orange")


def refuse_claimed_firearm_units(doc, method=None) -> None:
	"""``before_submit`` on a POS Invoice: a uniform-price gun may not be sold
	when it is the last one a sold online order is already owed.

	The firearm half of :func:`refuse_held_units`, which skips every line that
	carries a serial. A sale on any channel (web, GunBroker) of a uniform-price gun
	owes a UNIT and reserves no `Serial No`, so none of the per-gun holds sees it;
	the counter's scan-to-add asks (`reservations.channel_claim_block_reason`) but
	a ticket built another way — the register's own serial picker, a resumed draft
	— reached submit with nothing asking. This is the same question, asked where
	every ticket passes.

	No manager override, unlike the accessory gate: the scan gate has none either,
	and what is at stake is a paid order that can no longer be filled.

	The ticket is asked by name (``ignore_hold_ref``): its draft already holds the
	gun it is selling, and that hold is not a rival claim on it — nor is its
	pre-order's, on a pre-order's hand-over ticket.
	"""
	if doc.get("is_return") or doc.get("is_consolidated") or is_channel_mirrored_invoice(doc):
		return
	selling: dict = {}
	for row in doc.get("items") or []:
		item_code = row.get("item_code")
		if not item_code or not (row.get("serial_no") or row.get("serial_and_batch_bundle")):
			continue
		if not is_uniform_firearm_item(item_code):
			continue
		selling[item_code] = selling.get(item_code, 0) + len(serials_for_line(row))
	reasons = []
	for item_code, count in selling.items():
		reason = channel_claim_block_reason(
			item_code, selling=max(1, count), ignore_hold_ref=_own_hold_refs(doc))
		if reason:
			reasons.append(reason)
	if reasons:
		frappe.throw("<br>".join(reasons), title=frappe._("Owed to an online order"))


def _own_hold_refs(doc):
	"""The holds a ticket sells from: its own draft's, and its pre-order's on a hand-over ticket."""
	return (doc.name, doc.get(PREORDER_LINK)) if doc.get(PREORDER_LINK) else doc.name


def preorder_units_on(doc, item_code) -> float:
	"""Units of *item_code* put by for the pre-order this ticket hands over (none on any other)."""
	from ffl_core.preorder import handover_reserved

	return handover_reserved(doc, item_code)
