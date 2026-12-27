"""Name the gun for a web order's unit on the POS, and keep WooCommerce in step.

A uniform-price web order owes a UNIT: which rifle fills it is named later, when
staff pull one off the rack. That used to happen only on WooCommerce's Edit Order
screen, which sends the serial here on the order-updated webhook. The Pending
Order card now offers the same pick a GunBroker model-level order has (suggested
gun, scan, pick list), and either side may name or change the gun.

Two rules keep the two sides from fighting:

* **A pick goes through the webhook's own gate.** ``_apply_dealer_serial`` is the
  one place that decides whether a serial may fill a web unit (right model, store
  stock, not held by another channel, a placeholder evicted, a sister pool
  re-filed). The POS calls it exactly as a WooCommerce save does; a refusal
  changes nothing and says why.
* **The last edit wins, on either side.** A POS pick is written back to the order
  (the storefront plugin's ``ffl-core/v1/orders/<id>/serials``, which changes the
  item meta only — wc/v3's PUT with line items would recalculate the order's
  taxes). A WooCommerce value is applied only when it differs from the last one
  read for that unit (``woo_serial_seen``), so an older value still on the order
  never undoes a newer POS pick. A write that fails is retried by the hourly
  sweep; until then the card says the order does not have it yet.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from ffl_core.api.counter_pickup import refuse_gun_on_ticket
from ffl_core.api.manual_order import _ROLES
from ffl_core.reservations import SuggestionPool
from ffl_core.utils import commit as safe_commit

ORDER_DOCTYPE = "Woo Online Order"
SERIAL_DOCTYPE = "Woo Online Order Serial"
WOO_ROUTE_NAMESPACE = "ffl-core/v1"

# The storefront plugin's write-back route answers 404 until it is updated.
_ROUTE_MISSING = 404

# lazy: 20 orders per sweep; each is one REST call. A backlog clears over a few
# ticks, and a larger shop would raise this or batch per site.
_SWEEP_LIMIT = 20


def unit_key(row) -> str:
	"""A unit's identity on the card: ``<woo line id>:<unit index>``. The child
	row's name is not used: a card stays on screen while the order is saved."""
	return f"{(row.get('woo_line_id') or '').strip()}:{cint(row.get('unit_index'))}"


def is_assignable(row) -> bool:
	"""A unit staff may name on the POS: one our shelf fills (a distributor or
	pre-order unit gets its gun from the receive), of a uniform-price Item (a
	per-gun listing's serial is the product the customer bought)."""
	from ffl_woo_sync.woocommerce.webhook import _is_uniform_price_item

	return ((row.get("fulfillment") or "local") == "local"
		and bool(row.get("item_code"))
		and _is_uniform_price_item(row.get("item_code")))


def assign_units(order, pool: SuggestionPool, refunded=()) -> tuple[list[dict], dict]:
	"""(the card's unit rows, the pick list per Item) — the shape the GunBroker
	card already renders. A *refunded* unit needs no gun and is left out."""
	rows = [r for r in (order.serials or []) if is_assignable(r) and r not in refunded]
	if not rows:
		return [], {}
	rows.sort(key=lambda r: ((r.woo_line_id or ""), cint(r.unit_index)))
	of_line: dict[str, int] = {}
	for r in order.serials or []:
		of_line[r.woo_line_id or ""] = of_line.get(r.woo_line_id or "", 0) + 1
	names: dict[str, str] = {}
	units: list[dict] = []
	for r in rows:
		item_code = r.item_code
		if item_code not in names:
			names[item_code] = frappe.db.get_value("Item", item_code, "item_name") or item_code
		serial = (r.confirmed_serial or "").strip()
		# The last free gun is already held for this unit as a placeholder, so the
		# pool (free guns only) cannot offer it: it is this unit's suggestion.
		hold = "" if serial else (r.stock_hold_serial or "").strip()
		suggested = hold or ("" if serial else pool.take(item_code))
		units.append({
			"row": unit_key(r),
			"item_code": item_code,
			"unit_label": _("{0} · unit {1} of {2}").format(
				names[item_code], cint(r.unit_index) + 1, of_line[r.woo_line_id or ""])
				if of_line[r.woo_line_id or ""] > 1 else names[item_code],
			"serial": serial,
			"suggested": suggested,
			"suggested_label": pool.label(item_code, suggested) if suggested else "",
			"refunded": False,
			# A serial typed on WooCommerce and refused: the unit still needs a gun.
			"error": "" if serial else (r.reservation_error or "").strip(),
			"unsynced": bool(cint(r.get("woo_serial_unsynced"))),
		})
	candidates = {code: pool.candidates(code)
		for code in dict.fromkeys(u["item_code"] for u in units)}
	return units, candidates


def _locked_order_and_unit(woo_online_order: str, row_name: str):
	"""The order (row-locked, re-read) and the unit ``row_name`` names on it."""
	status = frappe.db.get_value(ORDER_DOCTYPE, woo_online_order, "order_status",
		for_update=True)
	if status is None:
		frappe.throw(_("No such web order: {0}.").format(woo_online_order))
	if status != "Pending Fulfillment":
		frappe.throw(_("{0} is not pending fulfillment (status: {1}).").format(
			woo_online_order, status or "—"))
	order = frappe.get_doc(ORDER_DOCTYPE, woo_online_order)
	key = (row_name or "").strip()
	unit = next((r for r in (order.serials or []) if unit_key(r) == key), None)
	if not unit:
		frappe.throw(_("{0} has changed. Reload the page.").format(order.name))
	if not is_assignable(unit):
		frappe.throw(_("This unit's gun is not picked on the POS."))
	return order, unit


def _refuse_if_already_booked(order, serial: str) -> None:
	if serial and frappe.db.exists("FFL Disposition", {
			"serial": serial, "woo_online_order": order.name, "docstatus": ("<", 2)}):
		frappe.throw(_("{0} is already on the bound book for {1}; it cannot be changed "
			"here.").format(serial, order.name))
	refuse_gun_on_ticket("woo_online_order", order.name, serial)


@frappe.whitelist()
def assign_web_unit_serial(woo_online_order: str, row_name: str, serial_no: str = "") -> dict:
	"""Name the gun that fills one unit of a uniform-price web order.

	Runs the same checks as a serial saved on WooCommerce's Edit Order screen and
	reserves the gun for the order. Naming a different gun swaps them: the new one
	is held before the old one is let go. An empty ``serial_no`` unassigns the
	unit, which makes it an open claim again. The pick is then written to the
	WooCommerce order, with a private note; the customer is not told.

	Refused, with nothing changed: a gun of another model (one filed under a
	sister pool must be filed under this listing first), a customer's gun, a gun
	held by a counter order, GunBroker or another web order's confirmed sale, and
	a gun already on the bound book for this order.

	Args:
	    woo_online_order: Woo Online Order name (must be Pending Fulfillment).
	    row_name: The unit, as the card gives it: ``<woo line id>:<unit index>``.
	    serial_no: The gun's Serial No. Empty unassigns the unit.

	Returns:
	    {ok, serial}.

	Permissions:
	    Counter roles.
	"""
	frappe.only_for(_ROLES)
	from ffl_woo_sync.woocommerce import webhook

	serial = (serial_no or "").strip()
	order, unit = _locked_order_and_unit(woo_online_order, row_name)
	current = (unit.confirmed_serial or "").strip()
	site = order.site or "retail"

	with webhook.woo_site(site):
		if not serial:
			if not current:
				return {"ok": True, "serial": ""}
			_refuse_if_already_booked(order, current)
			webhook._lock_item_reservations(unit.item_code)
			if not webhook._named_by_sibling_row(order, unit, current):
				webhook._release_serial(current, site=site)
			unit.confirmed_serial = ""
			unit.reservation_error = ""
		else:
			if serial == current and not (unit.reservation_error or "").strip():
				return {"ok": True, "serial": serial}
			_refuse_if_already_booked(order, current)
			for other in order.serials or []:
				if other.name != unit.name and serial in {(other.confirmed_serial or "").strip(),
						(other.stock_hold_serial or "").strip()}:
					frappe.throw(_("{0} is already assigned to another unit of {1}.").format(
						serial, order.name), title=_("Already Assigned"))
			# A gun filed under a sister pool is re-filed by a background job that
			# then re-reads the serial from WooCommerce, which would not have this
			# pick yet. GunBroker's card asks for the same step first.
			filed_under = frappe.db.get_value("Serial No", serial, "item_code") or ""
			if filed_under and filed_under != unit.item_code \
					and webhook._sells_through(filed_under) == unit.item_code:
				frappe.throw(_("{0} is filed under {1}, not {2}. File it under {2} first.")
					.format(serial, filed_under, unit.item_code), title=_("Wrong Model"))
			unit.reservation_error = ""
			webhook._apply_dealer_serial(order, unit, serial, exact=True)
			error = (unit.reservation_error or "").strip()
			if error and (unit.confirmed_serial or "").strip() != serial:
				# A refusal recorded on the row (and a note queued for WooCommerce):
				# the throw rolls both back, so nothing changes but the message.
				frappe.throw(_for_the_card(error), title=_("Cannot Assign"))
		unit.woo_serial_unsynced = 1
		order.flags.ignore_permissions = True
		order.save()

	frappe.enqueue(
		"ffl_woo_sync.woocommerce.unit_assign.push_unit_serials",
		queue="short", enqueue_after_commit=True,
		woo_online_order=order.name, by=_user_name())
	return {"ok": True, "serial": (unit.confirmed_serial or "").strip()}


def _for_the_card(reason: str) -> str:
	"""A webhook refusal without what would follow on WooCommerce's side."""
	from ffl_woo_sync.woocommerce.webhook import WOO_CORRECT_TAIL, WOO_REAPPLY_TAIL

	return reason.replace(WOO_REAPPLY_TAIL, "").replace(WOO_CORRECT_TAIL, "")


def _user_name() -> str:
	user = frappe.session.user
	return frappe.db.get_value("User", user, "full_name") or user


# What push_unit_serials did, for the sweep.
WRITTEN, NOTHING, NO_ROUTE, FAILED = "written", "nothing", "no_route", "failed"

# A disposed order still gets its serial from the job queued with the pick:
# staff often press Dispose seconds after it. The sweep retries pending orders
# only, so a disposed order whose write failed is not retried forever.
_PUSHABLE_STATUSES = ("Pending Fulfillment", "Transferred")


def push_unit_serials(woo_online_order: str, by: str = "") -> str:
	"""Write every unit of the order picked on the POS and not yet on WooCommerce
	to the order.

	Each unit goes by its line and index, so a unit typed on WooCommerce in the
	meantime is left alone. A unit is marked written only if it still holds the
	serial that was sent: a pick made while the request was out stays marked and
	goes with the next job. A refusal or an outage leaves the mark for the hourly
	sweep; a store whose plugin has no write-back route yet (404) is not logged,
	the card's "Not on WooCommerce yet" says it.

	Returns:
	    One of WRITTEN, NOTHING, NO_ROUTE, FAILED.
	"""
	from ffl_woo_sync.woocommerce.client import WooCommerceClient, WooCommerceError

	order = frappe.get_doc(ORDER_DOCTYPE, woo_online_order)
	if (order.order_status or "") not in _PUSHABLE_STATUSES:
		return NOTHING
	rows = [r for r in (order.serials or []) if cint(r.get("woo_serial_unsynced"))]
	if not rows:
		return NOTHING
	sent = {r.name: (r.confirmed_serial or "").strip() for r in rows}
	units = [{"item_id": cint(r.woo_line_id), "index": cint(r.unit_index),
		"serial": sent[r.name]} for r in rows]
	try:
		WooCommerceClient.from_settings(order.site or "retail")._request(
			"PUT", f"orders/{order.woo_order_id}/serials", namespace=WOO_ROUTE_NAMESPACE,
			json={"units": units, "by": by})
	except WooCommerceError as exc:
		# WordPress's own "no such route" — not the route's 404 for an order that
		# is gone, which is this order's failure alone.
		if getattr(exc, "status_code", None) == _ROUTE_MISSING and "rest_no_route" in str(exc):
			return NO_ROUTE
		frappe.log_error(title=f"Web order serial write-back failed: {order.name}",
			message=str(exc))
		return FAILED
	for name, serial in sent.items():
		frappe.db.sql(
			"""UPDATE `tabWoo Online Order Serial`
			SET woo_serial_unsynced = 0, woo_serial_seen = %(serial)s
			WHERE name = %(name)s AND IFNULL(confirmed_serial, '') = %(serial)s""",
			{"name": name, "serial": serial})
	return WRITTEN


def push_unsynced_unit_serials() -> dict:
	"""Retry the write-backs that did not land (an outage, or the storefront
	plugin not yet updated) for orders still pending. Oldest first, bounded per
	run (lazy: the first 200 candidates are read; a larger backlog clears over
	later runs); a store that
	is switched off is skipped, and a store without the route is asked once per
	run, so its backlog does not hold up another store's."""
	from ffl_woo_sync.woocommerce.tasks import _site_sync_enabled

	rows = frappe.db.sql(
		"""SELECT DISTINCT o.name, o.site, o.creation FROM `tabWoo Online Order` o
		JOIN `tabWoo Online Order Serial` s ON s.parent = o.name AND s.parenttype = %s
		WHERE o.order_status = 'Pending Fulfillment' AND s.woo_serial_unsynced = 1
		ORDER BY o.creation ASC LIMIT 200""",
		(ORDER_DOCTYPE,), as_dict=True)
	out = {WRITTEN: 0, NOTHING: 0, NO_ROUTE: 0, FAILED: 0, "skipped": 0}
	usable: dict[str, bool] = {}
	tried = 0
	for row in rows:
		site = row.site or "retail"
		if site not in usable:
			usable[site] = _site_sync_enabled(site)
		if not usable[site] or tried >= _SWEEP_LIMIT:
			out["skipped"] += 1
			continue
		tried += 1
		try:
			result = push_unit_serials(row.name)
		except Exception:  # noqa: BLE001 — one order must not strand the rest
			frappe.db.rollback()
			frappe.log_error(title=f"Web order serial write-back failed: {row.name}",
				message=frappe.get_traceback())
			result = FAILED
		safe_commit()  # one order per transaction
		out[result] += 1
		if result == NO_ROUTE:
			usable[site] = False
	return out
