"""The drop-ship cost branch in Sales Report.

`_line_cost` can only derive a cost two ways today, and a drop-ship line defeats
both:

* the firearm branch sums ``Serial No.purchase_rate`` — an FDS gun has no local
  Serial No at all, so the lookup finds nothing;
* the fallback uses the Item's Bin moving average — a SKU that has never been in
  our warehouse has none.

Either way the line reports **cost 0 → a phantom 100 % margin**, and the FDS gun
additionally raises a false "missing cost" flag. Worse, a SKU we ALSO stock
locally would price a drop-shipped unit at our own moving average — a cost that
belongs to different goods.

The real cost is the distributor order line's ``unit_cost`` (RSR's acknowledged
cost), which is also exactly what the cost Purchase Invoice books — so the
report's margin and the GL's COGS come from one number.

Branch placement matters as much as the arithmetic: it must sit BEFORE the
firearm branch, for the same reason the consignment branch does — otherwise the
firearm branch wins first with cost 0.
"""
from __future__ import annotations

import unittest

import frappe
from frappe.utils import add_days, nowdate

from ffl_core.ffl_core.report.sales_report import sales_report as sr
from ffl_core.ffl_core.report.sales_report.sales_report import _build_rows, _line_cost
from ffl_core.tests import test_counter_dropship_integration as dropship
from ffl_core.tests import test_counter_to_store as to_store
from ffl_core.tests.test_build_order import DEST_FFL


def _line(item="RSR-GLK19", qty=1, net=699.0, serial=None, dropship="RSR", to_store=None):
	return frappe._dict({
		"item_code": item, "qty": qty, "base_net_amount": net, "serial_no": serial,
		"consignment_commission_pct": None, "dropship_distributor": dropship,
		"ffl_to_store_distributor": to_store,
		"parent": "SI-1",
	})


def _hdr(name="SI-1", net=699.0, total=699.0):
	return {"name": name, "voucher_type": "Sales Invoice", "channel": "Web",
		"posting_date": "2026-07-23", "customer": "C1", "base_net_total": net,
		"grand_total": total, "is_return": 0, "woo_online_order": "WOO-ORD-1"}


FIREARM_META = {"RSR-GLK19": {"is_firearm": 1, "valuation_rate": 0.0, "item_group": "Pistol"}}
ACC_META = {"RSR-HOLO": {"is_firearm": 0, "valuation_rate": 0.0, "item_group": "Optics"}}


# ================================================================ the branch

class TestDropshipCostBranch(unittest.TestCase):

	def test_fds_gun_costs_the_acknowledged_distributor_cost(self):
		cost, missing, _ = _line_cost(
			_line(), FIREARM_META, {}, dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, 430.0)
		self.assertFalse(missing)

	def test_cost_is_the_ack_total_not_the_sold_quantity(self):
		"""The map carries the DO's acknowledged total, so the branch returns it
		directly (sign only follows qty) — it does NOT re-multiply by the SI qty."""
		cost, _, _ = _line_cost(
			_line(qty=3, net=897.0, item="RSR-HOLO", dropship="RSR"),
			ACC_META, {}, dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 297.0})
		self.assertEqual(cost, 297.0)

	def test_margin_is_no_longer_a_phantom_hundred_percent(self):
		"""The defect in one assertion."""
		cost, _, _ = _line_cost(
			_line(net=699.0), FIREARM_META, {},
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertGreater(cost, 0)
		self.assertNotEqual(cost, 699.0)

	def test_branch_beats_the_firearm_branch(self):
		"""A drop-ship gun that somehow carries a serial must STILL be costed from
		the distributor order — the same precedence the consignment branch needs."""
		cost, missing, _ = _line_cost(
			_line(serial="RSRSERIAL1"), FIREARM_META, {"RSRSERIAL1": 0.0},
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, 430.0)
		self.assertFalse(missing, "must not inherit the firearm branch's missing flag")

	def test_branch_beats_the_bin_valuation_branch(self):
		"""A SKU we also stock locally: the drop-shipped unit never passed through
		our warehouse, so our moving average is the wrong goods' cost."""
		meta = {"RSR-HOLO": {"is_firearm": 0, "valuation_rate": 250.0, "item_group": "Optics"}}
		cost, _, _ = _line_cost(
			_line(item="RSR-HOLO", net=299.0), meta, {},
			dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 99.0})
		self.assertEqual(cost, 99.0)

	def test_missing_acknowledged_cost_is_a_real_data_gap(self):
		"""Flagged — but as a genuine gap (RSR has not acked yet), not because a
		local serial lookup failed."""
		cost, missing, _ = _line_cost(_line(), FIREARM_META, {}, dropship_cost={})
		self.assertEqual(cost, 0.0)
		self.assertTrue(missing)

	def test_a_return_reverses_the_cost(self):
		cost, _, _ = _line_cost(
			_line(qty=-1, net=-699.0), FIREARM_META, {},
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, -430.0)

	def test_non_dropship_lines_are_untouched(self):
		"""REGRESSION: the branch keys off the LINE's dropship_distributor, so an
		ordinary gun keeps the serial branch even when a map is supplied."""
		line = _line(item="GLOCK-19", serial="SN-1", dropship=None)
		meta = {"GLOCK-19": {"is_firearm": 1, "valuation_rate": 0.0, "item_group": "Pistol"}}
		cost, missing, _ = _line_cost(line, meta, {"SN-1": 400.0},
			dropship_cost={("SI-1", "GLOCK-19", "RSR"): 999.0})
		self.assertEqual(cost, 400.0)
		self.assertFalse(missing)

	def test_c2_to_store_gun_keeps_the_firearm_branch(self):
		"""A procure-to-store gun IS ours, with a
		real Serial No and a real purchase_rate. Its SI line carries no
		dropship_distributor, so the drop-ship branch must not claim it."""
		line = _line(item="RSR-GLK19", serial="OURS-9", dropship=None)
		cost, missing, _ = _line_cost(line, FIREARM_META, {"OURS-9": 415.0},
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, 415.0)
		self.assertFalse(missing)

	# ---------------------------------------------- ship to store

	def test_to_store_accessory_on_the_way_costs_the_order_line(self):
		"""A past invoice: ship-to-store accessories never stocked before
		read a Bin average of 0 and reported a phantom 100 % margin."""
		cost, missing, _ = _line_cost(
			_line(item="RSR-HOLO", net=299.0, dropship=None, to_store="RSR"),
			ACC_META, {}, dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 99.0})
		self.assertEqual(cost, 99.0)
		self.assertFalse(missing)

	def test_to_store_accessory_ignores_the_bin_average_even_once_stocked(self):
		"""The Bin average mixes every other lot of the SKU; the order line is what
		THESE goods cost."""
		meta = {"RSR-HOLO": {"is_firearm": 0, "valuation_rate": 250.0, "item_group": "Optics"}}
		cost, _, _ = _line_cost(
			_line(item="RSR-HOLO", net=299.0, dropship=None, to_store="RSR"),
			meta, {}, dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 99.0})
		self.assertEqual(cost, 99.0)

	def test_to_store_gun_on_the_way_costs_the_order_line(self):
		"""No serial until it arrives — the firearm branch would find nothing."""
		cost, missing, _ = _line_cost(
			_line(dropship=None, to_store="RSR"), FIREARM_META, {},
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, 430.0)
		self.assertFalse(missing)

	def test_to_store_gun_that_arrived_keeps_the_firearm_branch(self):
		"""Once hung, the serial's purchase_rate (the Purchase Receipt's
		figure) is the cost — the order line is not consulted."""
		cost, missing, _ = _line_cost(
			_line(serial="OURS-9", dropship=None, to_store="RSR"), FIREARM_META,
			{"OURS-9": 415.0}, dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(cost, 415.0)
		self.assertFalse(missing)

	def test_to_store_without_an_ack_is_a_real_data_gap(self):
		cost, missing, _ = _line_cost(
			_line(item="RSR-HOLO", dropship=None, to_store="RSR"), ACC_META, {},
			dropship_cost={})
		self.assertEqual(cost, 0.0)
		self.assertTrue(missing)

	def test_same_sku_from_two_houses_is_costed_per_house(self):
		"""One invoice, one SKU, a drop-ship leg at RSR and a ship-to-store leg at
		Sports South: each line reads its own order, never the sum of both."""
		costs = {("SI-1", "RSR-HOLO", "RSR"): 99.0, ("SI-1", "RSR-HOLO", "Sports South"): 90.0}
		self.assertEqual(_line_cost(_line(item="RSR-HOLO", dropship="RSR"),
			ACC_META, {}, dropship_cost=costs)[0], 99.0)
		self.assertEqual(_line_cost(_line(item="RSR-HOLO", dropship=None, to_store="Sports South"),
			ACC_META, {}, dropship_cost=costs)[0], 90.0)

	def test_absent_map_does_not_break_existing_callers(self):
		"""The parameter is keyword-only with a default — every existing call site
		keeps working unchanged."""
		line = _line(item="GLOCK-19", serial="SN-1", dropship=None)
		meta = {"GLOCK-19": {"is_firearm": 1, "valuation_rate": 0.0, "item_group": "Pistol"}}
		self.assertEqual(_line_cost(line, meta, {"SN-1": 400.0})[0], 400.0)


# =========================================== reconciliation with the PI

class TestReportTiesToPurchaseInvoice(unittest.TestCase):
	"""The report's drop-ship cost total must equal the
	PI's COGS leg to the cent, so margin and the GL cannot tell two stories."""

	def test_totals_match_the_pi_cogs_leg_to_the_cent(self):
		from ffl_integrations.distributor import accounting

		do = frappe._dict({
			"name": "DO-2607-00001", "order_type": "Dropship Firearm",
			"freight_cost": 25.0,
			"lines": [
				frappe._dict({"sku": "RSR-GLK19", "item_code": "RSR-GLK19", "ack_qty": 1,
					"unit_cost": 430.07, "fulfillment": "fds", "description": "G19"}),
				frappe._dict({"sku": "RSR-HOLO", "item_code": "RSR-HOLO", "ack_qty": 2,
					"unit_cost": 99.33, "fulfillment": "direct", "description": "Holo"}),
			],
		})
		payload = accounting.build_pi_payload(do, supplier="RSR GROUP INC",
			company="C", abbr="TSA", bill_no=None)
		pi_cogs = round(sum(
			i["qty"] * i["rate"] for i in payload["items"]
			if i["expense_account"] == "Cost of Goods Sold - TSA"), 2)

		# The report map carries the SAME acknowledged totals the PI books
		# (ack_qty × unit_cost): GLK 1×430.07, HOLO 2×99.33 — this is what
		# _fetch_dropship_costs produces.
		dropship_cost = {("SI-1", "RSR-GLK19", "RSR"): 1 * 430.07, ("SI-1", "RSR-HOLO", "RSR"): 2 * 99.33}
		meta = dict(FIREARM_META)
		meta["RSR-HOLO"] = {"is_firearm": 0, "valuation_rate": 0.0, "item_group": "Optics"}
		report_cost = round(sum(
			_line_cost(l, meta, {}, dropship_cost=dropship_cost)[0]
			for l in (_line(item="RSR-GLK19", qty=1),
				_line(item="RSR-HOLO", qty=2, net=298.0))), 2)

		self.assertEqual(report_cost, pi_cogs)
		self.assertEqual(report_cost, 628.73)

	def test_tie_out_holds_on_a_short_ship(self):
		"""The case that exposed it: ack < sold. Both the PI and the report use the
		ack quantity, so they still tie."""
		from ffl_integrations.distributor import accounting

		do = frappe._dict({
			"name": "DO-1", "order_type": "Dropship Accessory", "freight_cost": 0.0,
			"lines": [frappe._dict({"sku": "RSR-HOLO", "item_code": "RSR-HOLO",
				"ack_qty": 2, "unit_cost": 99.0, "fulfillment": "direct",
				"description": "Holo"})]})
		payload = accounting.build_pi_payload(do, supplier="S", company="C",
			abbr="TSA", bill_no=None)
		pi_cogs = round(sum(i["qty"] * i["rate"] for i in payload["items"]
			if i["expense_account"] == "Cost of Goods Sold - TSA"), 2)
		self.assertEqual(pi_cogs, 198.0)

		# The customer's SI line sold 3, but only 2 were acked/shipped.
		report_cost = _line_cost(
			_line(item="RSR-HOLO", qty=3, net=897.0), ACC_META, {},
			dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 198.0})[0]
		self.assertEqual(report_cost, pi_cogs, "report and PI tie on ack, not sold qty")

	def test_freight_is_not_in_the_line_margin(self):
		"""Freight is order-level and cannot be split per SKU, so it stays off the
		product COGS both sides — otherwise the two totals would never tie."""
		from ffl_integrations.distributor import accounting

		do = frappe._dict({"name": "DO-1", "order_type": "Dropship Accessory",
			"freight_cost": 25.0,
			"lines": [frappe._dict({"sku": "A", "item_code": "A", "ack_qty": 1,
				"unit_cost": 100.0, "fulfillment": "direct", "description": "A"})]})
		payload = accounting.build_pi_payload(do, supplier="S", company="C",
			abbr="TSA", bill_no=None)
		cogs = [i for i in payload["items"]
			if i["expense_account"] == "Cost of Goods Sold - TSA"]
		self.assertEqual(sum(i["qty"] * i["rate"] for i in cogs), 100.0)


# ================================================= wiring through _build_rows

class TestOrderViewWiring(unittest.TestCase):

	def test_invoice_row_cost_uses_the_dropship_map(self):
		rows = _build_rows(
			[_hdr()], {"SI-1": [_line()]}, FIREARM_META, {}, "",
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		body = [r for r in rows if r.get("invoice")]
		self.assertEqual(body[0]["cost"], 430.0)
		self.assertFalse(body[0]["missing_cost"])

	def test_row_shape_is_unchanged(self):
		"""The golden-snapshot contract: costing a line differently must not add
		keys to the Order-view row."""
		plain = _build_rows([_hdr()], {"SI-1": [_line(dropship=None)]}, FIREARM_META, {}, "")
		withmap = _build_rows(
			[_hdr()], {"SI-1": [_line()]}, FIREARM_META, {}, "",
			dropship_cost={("SI-1", "RSR-GLK19", "RSR"): 430.0})
		self.assertEqual(set(plain[0].keys()), set(withmap[0].keys()))


# ============================================================ the prefetch

class TestDropshipCostPrefetch(unittest.TestCase):
	"""`_fetch_dropship_costs` must be ONE bulk pass (the house pattern), keyed so
	a line can find its distributor order through either link:

	* web  — ``SI.woo_online_order`` ↔ ``DO.source_name`` (Woo Online Order);
	* counter — ``DO.source_name`` == the Sales Invoice itself.
	"""

	def test_no_dropship_lines_means_no_queries(self):
		calls = []
		orig = frappe.get_all
		frappe.get_all = lambda *a, **k: (calls.append(a), [])[1]
		try:
			out = sr._fetch_dropship_costs([_hdr()], {"SI-1": [_line(dropship=None)]})
		finally:
			frappe.get_all = orig
		self.assertEqual(out, {})
		self.assertEqual(calls, [], "must not query when nothing is drop-ship")

	def test_prefetch_costs_by_ack_quantity_not_unit_rate(self):
		"""The map value is the DO line's ACKNOWLEDGED total (ack_qty × unit_cost),
		so a short-ship (ack < ordered) ties the report to the PI, which also books
		ack_qty."""
		hdr = _hdr()
		calls = {"n": 0}

		def _fake_get_all(dt, filters=None, fields=None, **k):
			calls["n"] += 1
			if dt == "Distributor Order":
				return [{"name": "DO-1", "source_doctype": "Sales Invoice",
					"source_name": "SI-1", "distributor": "RSR"}]
			if dt == "Distributor Order Line":
				return [{"parent": "DO-1", "item_code": "RSR-HOLO", "sku": "RSR-HOLO",
					"unit_cost": 99.0, "ack_qty": 2}]
			return []

		orig = frappe.get_all
		frappe.get_all = _fake_get_all
		try:
			out = sr._fetch_dropship_costs([hdr],
				{"SI-1": [_line(item="RSR-HOLO", qty=3, net=897.0)]})
		finally:
			frappe.get_all = orig
		self.assertEqual(out[("SI-1", "RSR-HOLO", "RSR")], 198.0, "2 acked × 99, not 3 sold × 99")

	def test_short_ship_line_cost_is_the_ack_total(self):
		"""The SI sold 3 but RSR acked 2 → cost is 2×99, matching the PI."""
		cost, missing, _ = _line_cost(
			_line(item="RSR-HOLO", qty=3, net=897.0), ACC_META, {},
			dropship_cost={("SI-1", "RSR-HOLO", "RSR"): 198.0})
		self.assertEqual(cost, 198.0)
		self.assertFalse(missing)

	def test_a_to_store_only_invoice_is_prefetched_too(self):
		"""The prefetch used to skip an invoice with no drop-ship line — which is
		exactly a counter ship-to-store order."""
		def _fake_get_all(dt, filters=None, fields=None, **k):
			if dt == "Distributor Order":
				return [{"name": "DO-2", "source_doctype": "Sales Invoice",
					"source_name": "SI-1", "distributor": "Sports South"}]
			if dt == "Distributor Order Line":
				return [{"parent": "DO-2", "item_code": "RSR-HOLO", "sku": "HOLO",
					"unit_cost": 13.03, "ack_qty": 5}]
			return []

		orig = frappe.get_all
		frappe.get_all = _fake_get_all
		try:
			out = sr._fetch_dropship_costs([_hdr()],
				{"SI-1": [_line(item="RSR-HOLO", qty=5, dropship=None, to_store="Sports South")]})
		finally:
			frappe.get_all = orig
		self.assertEqual(set(out), {("SI-1", "RSR-HOLO", "Sports South")})
		self.assertAlmostEqual(out[("SI-1", "RSR-HOLO", "Sports South")], 65.15, places=2)

	def test_source_keys_cover_both_links(self):
		"""The mapping production consumes: each Dynamic-Link shape → its invoice."""
		mapping = sr._dropship_source_keys([_hdr()])
		self.assertEqual(mapping[("Sales Invoice", "SI-1")], "SI-1")
		self.assertEqual(mapping[("Woo Online Order", "WOO-ORD-1")], "SI-1")

	def test_counter_invoice_has_only_its_own_key(self):
		h = _hdr()
		h["woo_online_order"] = None
		mapping = sr._dropship_source_keys([h])
		self.assertEqual(set(mapping), {("Sales Invoice", "SI-1")})
		self.assertEqual(mapping[("Sales Invoice", "SI-1")], "SI-1")


# ================================ real orders: two lines of one SKU, and returns

SHIP_TO = {"address_line1": "5 Elm St", "city": "Springfield", "state": "TX", "pincode": "75024"}


class _ReportOnRealOrders:
	def _acknowledge(self, invoice, qty, unit_cost):
		for order in frappe.get_all("Distributor Order", filters={"source_name": invoice}, pluck="name"):
			for line in frappe.get_doc("Distributor Order", order).lines:
				line.db_set({"ack_qty": qty, "unit_cost": unit_cost})

	def _rows(self, *invoices, view="Order", day=None):
		day = day or nowdate()
		rows = sr.execute({"from_date": day, "to_date": day, "view": view})[1]
		return [r for r in rows if r.get("invoice") in invoices
			and (view == "Order" or r.get("row_kind") == "product")]

	def _credit(self, invoice, qty=None):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
		note = make_sales_return(invoice)
		if qty:
			note.items[0].qty = -qty
			note.calculate_taxes_and_totals()
			note.payments[0].amount = note.rounded_total or note.grand_total
		note.flags.ignore_permissions = True
		note.insert()
		note.submit()
		return note


class TestDropshipGunsOfOneModel(_ReportOnRealOrders, dropship.CounterDropshipFixtures):
	def test_two_guns_of_one_model_cost_the_order_once(self):
		"""A gun is one unit per sale line, so two of a model are two lines of one SKU."""
		invoice = self._counter(items=[
			{"item_code": dropship.GUN_ITEM, "qty": 1, "rate": 500, "source": "dropship"}] * 2,
			ffl=DEST_FFL)["sales_invoice"]
		self._acknowledge(invoice, 2, 400)
		order = self._rows(invoice)[0]
		self.assertEqual((order["net_sales"], order["cost"], order["profit"]), (1000, 800, 200))
		self.assertEqual([r["cost"] for r in self._rows(invoice, view="Product")], [400, 400])

	def test_the_report_and_the_cost_invoice_bill_what_shipped(self):
		"""One unit of two shipped, then the rest was killed; the acknowledgement stays 2."""
		from ffl_integrations.distributor import accounting

		invoice = self._counter(items=[
			{"item_code": dropship.ACC_ITEM, "qty": 2, "rate": 100, "source": "dropship"}],
			ship_to=SHIP_TO)["sales_invoice"]
		self._acknowledge(invoice, 2, 60)
		order = frappe.get_doc("Distributor Order", {"source_name": invoice})
		order.lines[0].db_set({"invoiced_qty": 1, "invoiced_unit_cost": 61, "line_status": "Killed"})
		order.db_set("status", "Complete")
		self.assertEqual(self._rows(invoice)[0]["cost"], 61)
		bill = accounting.ensure_cost_invoice(order.name)["purchase_invoice"]
		self.assertEqual(frappe.db.get_value("Purchase Invoice", bill, "net_total"), 61)

	def test_a_returned_drop_ship_line_costs_nothing_and_is_no_gap(self):
		"""The purchase stays booked until the distributor credits it, in the ledger and here."""
		invoice = self._counter(items=[
			{"item_code": dropship.ACC_ITEM, "qty": 1, "rate": 100, "source": "dropship"}],
			ship_to=SHIP_TO)["sales_invoice"]
		self._acknowledge(invoice, 1, 60)
		note = self._credit(invoice)
		sale, credit = (self._rows(n)[0] for n in (invoice, note.name))
		self.assertEqual((sale["cost"], credit["cost"]), (60, 0))
		self.assertFalse(credit["missing_cost"])


class TestShipToStoreOrders(_ReportOnRealOrders, to_store.CounterToStoreFixtures):
	def test_an_arrived_gun_keeps_its_share_of_the_order(self):
		"""One of two is in the shop, costed from its serial: the other one costs one gun, not two."""
		invoice = self._counter([self._line(to_store.GUN), self._line(to_store.GUN)], ffl=DEST_FFL)["sales_invoice"]
		self._acknowledge(invoice, 2, 400)
		self.assertEqual(self._rows(invoice)[0]["cost"], 800)
		order = self._only_do(invoice)
		order.lines[0].db_set({"invoiced_qty": 1, "serials": "TS-SHARE-1", "line_status": "Shipped"})
		order.db_set("status", "Partially Shipped")
		self._receive(order)
		lines = self._rows(invoice, view="Product")
		self.assertEqual(sorted(bool(r["serial_no"]) for r in lines), [False, True])
		self.assertEqual([r["cost"] for r in lines], [400, 400])

	def test_a_gun_that_never_came_costs_nothing(self):
		"""Two ordered, one received, the other killed: the sale costs the one the house billed."""
		invoice = self._counter([self._line(to_store.GUN), self._line(to_store.GUN)], ffl=DEST_FFL)["sales_invoice"]
		self._acknowledge(invoice, 2, 400)
		order = self._only_do(invoice)
		order.lines[0].db_set({"invoiced_qty": 1, "serials": "TS-SHORT-1", "line_status": "Killed"})
		order.db_set("status", "Partially Shipped")
		self._receive(order)
		lines = self._rows(invoice, view="Product")
		self.assertEqual({bool(r["serial_no"]): (r["cost"], bool(r["missing_cost"])) for r in lines},
			{True: (400, False), False: (0, False)})
		self.assertEqual(self._rows(invoice)[0]["cost"], 400)

	def test_a_gun_credited_before_it_came_in_is_reversed_at_its_cost(self):
		invoice = self._counter([self._line(to_store.GUN)], ffl=DEST_FFL)["sales_invoice"]
		self._acknowledge(invoice, 1, 400)
		note = self._credit(invoice)
		self.assertEqual(self._rows(note.name)[0]["cost"], -400)
		order = self._only_do(invoice)
		order.lines[0].db_set({"invoiced_qty": 1, "serials": "TS-LATE-1", "line_status": "Shipped"})
		order.db_set("status", "Complete")
		self._receive(order)
		sale, credit = (self._rows(n)[0] for n in (invoice, note.name))
		self.assertEqual((sale["cost"], credit["cost"], bool(credit["missing_cost"])), (400, -400, False))

	def test_the_units_the_house_credited_come_back_at_nothing(self):
		"""Three at $60, one credited by the house: the customer's refund for that one reverses no cost,
		the refund of a unit that was charged for does."""
		invoice = self._sold(3)
		self._only_do(invoice).lines[0].db_set({"ack_qty": 2, "invoiced_qty": 2, "line_status": "Shipped"})
		self.assertEqual(self._rows(invoice)[0]["cost"], 120)
		first, second = self._credit(invoice, qty=1).name, self._credit(invoice, qty=1).name
		self.assertEqual({r["invoice"]: r["cost"] for r in self._rows(first, second)}, {first: 0, second: -60})

	def _sold(self, qty):
		invoice = self._counter([self._line(to_store.ACC, qty=qty, rate=100)], ship_to=SHIP_TO)["sales_invoice"]
		self._acknowledge(invoice, qty, 60)
		return invoice

	def test_a_full_return_nets_the_sale_to_zero(self):
		invoice = self._sold(1)
		note = self._credit(invoice)
		sale, credit = (self._rows(n)[0] for n in (invoice, note.name))
		self.assertEqual((sale["net_sales"], sale["cost"]), (100, 60))
		self.assertEqual((credit["net_sales"], credit["cost"], credit["profit"]), (-100, -60, -40))
		self.assertFalse(credit["missing_cost"])

	def test_a_partial_return_reverses_what_came_back_though_the_sale_is_in_another_period(self):
		invoice = self._sold(5)
		note = self._credit(invoice, qty=2)
		frappe.db.set_value("Sales Invoice", invoice, "posting_date", add_days(nowdate(), -45))
		self.assertEqual(self._rows(invoice), [])
		self.assertEqual(self._rows(note.name)[0]["cost"], -120)

	def test_a_credit_note_orders_nothing_from_the_distributor(self):
		note = self._credit(self._sold(1))
		self.assertFalse(frappe.db.exists("Distributor Order", {"source_name": note.name}))


if __name__ == "__main__":
	unittest.main()
