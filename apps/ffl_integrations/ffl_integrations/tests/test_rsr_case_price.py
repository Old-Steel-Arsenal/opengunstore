"""RSR full-case pricing for lines shipped to the store.

RSR's Direct Connect get-items carries a per-UNIT price for a full case
(``DealerCasePrice``) and the case size (``UnitsPerCase``). A ship-to-store line
(stocking / procure-to-store) of qty Q buys its full cases at that price and the
rest at the unit cost; a drop-ship line always pays the unit cost. The figure is an
estimate: the Cost RSR acknowledges on placement replaces it.

Covered: the shared helper's math and hint, the catalog row contract (keys may be
absent), the Create Order planner and the Draft Distributor Order using it for the
store lanes only, and the acknowledged Cost still winning. How a local catalog reads
the price from RSR is tested in the osa_local_catalog extension.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations.distributor import api as dist_api
from ffl_integrations.distributor import tasks
from ffl_integrations.distributor.remote_catalog_mixin import remote_normalised
from ffl_integrations.distributor.util import case_note, case_pricing
from ffl_integrations.tests import catalog_stub


def upc_a(body11: str) -> str:
	"""A UPC-A with its check digit (ERPNext validates barcodes)."""
	digits = [int(c) for c in body11]
	check = (10 - (sum(digits[0::2]) * 3 + sum(digits[1::2])) % 10) % 10
	return body11 + str(check)


# ---------------------------------------------------------------- the helper

class TestCasePricingMath(unittest.TestCase):
	U, C, N = 7.99, 7.83, 50

	def price(self, q, u=U, c=C, n=N):
		return case_pricing(q, u, c, n)

	def test_short_of_a_case_pays_the_unit_cost_and_says_how_many_fill_one(self):
		p = self.price(30)
		self.assertEqual((p["cases"], p["to_fill"], p["line_cost"], p["unit_cost"]),
			(0, 20, 239.70, 7.99))
		self.assertEqual(case_note(p), "Case of 50 at $7.83 each, 20 more fill a case")

	def test_exactly_one_case(self):
		p = self.price(50)
		self.assertEqual((p["cases"], p["to_fill"], p["line_cost"], p["unit_cost"]),
			(1, 0, 391.50, 7.83))
		self.assertEqual(case_note(p), "1 case at $7.83 each")

	def test_two_cases_and_a_remainder(self):
		p = self.price(120)   # 100 at 7.83 + 20 at 7.99
		self.assertEqual((p["cases"], p["to_fill"], p["line_cost"]), (2, 30, 942.80))
		self.assertEqual(p["unit_cost"], 7.86)   # 942.80 / 120 = 7.8567, to the cent
		self.assertEqual(case_note(p), "2 cases at $7.83 each, 30 more fill another")
		self.assertEqual(case_note(self.price(100)), "2 cases at $7.83 each")

	def test_a_case_price_not_below_the_unit_cost_is_ignored(self):
		self.assertIsNone(self.price(100, c=7.99))
		self.assertIsNone(self.price(100, c=8.50))

	def test_missing_or_empty_case_data_is_no_case_price(self):
		for c, n in ((0, 50), (None, 50), (7.83, 0), (7.83, None), (None, None), (-1, 50)):
			self.assertIsNone(self.price(100, c=c, n=n), (c, n))
		self.assertIsNone(self.price(0))
		self.assertIsNone(self.price(10, u=0))
		self.assertEqual(case_note(None), "")

	def test_catalog_strings_are_read(self):
		self.assertEqual(case_pricing("50", "7.99", "7.83", "50")["unit_cost"], 7.83)


class TestCatalogRowContract(unittest.TestCase):
	BASE = {"sku": "S1", "upc": None, "manufacturer": "", "model": "", "department": "18",
		"cost": 7.99, "map": 0, "msrp": 0, "qty": 3, "ffl_required": False,
		"dropship_blocked": False, "vendor_approval_required": False, "image_url": "",
		"discontinued": False, "status_flag": ""}

	def test_a_service_without_the_keys_reads_as_no_case_price(self):
		row = remote_normalised(dict(self.BASE))
		self.assertEqual((row["case_cost"], row["units_per_case"]), (0.0, 0))

	def test_null_and_present_values(self):
		row = remote_normalised(dict(self.BASE, case_cost=None, units_per_case=None))
		self.assertEqual((row["case_cost"], row["units_per_case"]), (0.0, 0))
		row = remote_normalised(dict(self.BASE, case_cost="7.83", units_per_case="50"))
		self.assertEqual((row["case_cost"], row["units_per_case"]), (7.83, 50))


class TestPreselectUsesTheModesCost(unittest.TestCase):
	def test_a_house_that_ships_to_the_store_is_ranked_by_its_case_priced_cost(self):
		row = {"local": {"feasible": False}, "channels": [
			{"distributor": "A", "feasible": True, "mode": "direct", "cost": 7.90,
				"store_cost": 7.90},
			{"distributor": "B", "feasible": True, "mode": "to_store", "cost": 7.99,
				"store_cost": 7.83},
		]}
		self.assertEqual(dist_api._matrix_preselect(row), "B")
		row["channels"][1]["mode"] = "direct"   # drop-ship pays the unit cost
		self.assertEqual(dist_api._matrix_preselect(row), "A")


# ---------------------------------------------------------------- planner + Draft DO

DIST = "CASE-DC"
CASE_SKU = "CASE-AMMO-1"
PLAIN_SKU = "CASE-PLAIN-1"
CASE_UPC = upc_a("09999100001")


class TestStoreLinesUseTheCasePrice(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import test_bootstrap

		test_bootstrap.run()
		if not frappe.db.exists("Distributor", DIST):
			frappe.get_doc({"doctype": "Distributor", "code": DIST,
				"distributor_name": "Case Price DC", "provider": "rsr", "enabled": 1,
				"dropship_enabled": 1, "stocking_enabled": 1, "poll_enabled": 0,
				"override_dropship_defaults": 1}).insert(ignore_permissions=True)
		group = "Ammunition" if frappe.db.exists("Item Group", "Ammunition") else "All Item Groups"
		for code in (CASE_SKU, PLAIN_SKU):
			if not frappe.db.exists("Item", code):
				frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code,
					"item_group": group, "stock_uom": "Nos", "is_stock_item": 1}).insert(
					ignore_permissions=True)

	def setUp(self):
		catalog_stub.install()
		self.addCleanup(catalog_stub.uninstall)
		catalog_stub.seed_catalog([
			{"rsr_stock_number": CASE_SKU, "upc": CASE_UPC, "dealer_price": 7.99,
				"quantity": 500, "department_number": "18", "short_description": "CASE AMMO",
				"case_cost": 7.83, "units_per_case": 50},
			{"rsr_stock_number": PLAIN_SKU, "dealer_price": 12.0, "quantity": 500,
				"department_number": "18", "short_description": "PLAIN AMMO"},
		])

	def _cell(self, sku_, qty):
		m = dist_api.fulfillment_matrix([{"sku": sku_, "qty": qty}])
		return next(c for c in m["rows"][0]["channels"] if c["distributor"] == DIST)

	def test_planner_cell_carries_the_store_cost_and_the_hint(self):
		cell = self._cell(CASE_SKU, 120)
		self.assertEqual(cell["cost"], 7.99)          # drop-ship pays the unit cost
		self.assertEqual(cell["store_cost"], 7.86)
		self.assertEqual(cell["case_note"], "2 cases at $7.83 each, 30 more fill another")
		cell = self._cell(CASE_SKU, 30)
		self.assertEqual(cell["store_cost"], 7.99)
		self.assertEqual(cell["case_note"], "Case of 50 at $7.83 each, 20 more fill a case")
		plain = self._cell(PLAIN_SKU, 120)
		self.assertEqual((plain["store_cost"], plain.get("case_note")), (12.0, None))

	def _order(self, mode, qty=120):
		created = dist_api.create_orders(DIST, json.dumps([
			{"sku": CASE_SKU, "item_code": CASE_SKU, "qty": qty},
			{"sku": PLAIN_SKU, "item_code": PLAIN_SKU, "qty": qty}]), json.dumps({"mode": mode}))
		self.assertEqual(len(created), 1)
		return frappe.get_doc("Distributor Order", created[0]["name"])

	def test_stocking_and_procure_to_store_drafts_use_the_case_price(self):
		for mode, order_type in (("stocking", "Stocking"), ("to_store", "Procure To Store")):
			do = self._order(mode)
			self.assertEqual(do.order_type, order_type)
			lines = {ln.sku: ln for ln in do.lines}
			self.assertEqual(lines[CASE_SKU].unit_cost, 7.86, mode)
			self.assertEqual(lines[CASE_SKU].case_note,
				"2 cases at $7.83 each, 30 more fill another")
			self.assertEqual((lines[PLAIN_SKU].unit_cost, lines[PLAIN_SKU].case_note or ""),
				(12.0, ""))
			self.assertAlmostEqual(do.total_cost, 7.86 * 120 + 12.0 * 120, places=2)

	def test_a_drop_ship_draft_pays_the_unit_cost(self):
		dist = frappe.get_doc("Distributor", DIST)
		provider = dist_api.get_provider(dist.provider)
		enriched = dist_api.enrich_line(provider, {"sku": CASE_SKU, "item_code": CASE_SKU,
			"qty": 120})
		self.assertEqual((enriched["case_cost"], enriched["units_per_case"]), (7.83, 50))
		plan = {"account": "fulfillment", "order_type": "Dropship Accessory",
			"fill_or_kill": False, "ship_to": {"line1": "1 Test St", "city": "Testville",
				"state": "TX", "zip": "75001"},
			"lines": [{"sku": CASE_SKU, "item_code": CASE_SKU, "qty": 120, "ship_method": ""}]}
		do = dist_api.create_do_from_plan(dist, plan, {CASE_SKU: enriched})
		self.assertEqual((do.lines[0].unit_cost, do.lines[0].case_note or ""), (7.99, ""))

	def test_the_acknowledged_cost_replaces_the_estimate(self):
		do = self._order("stocking")
		frappe.db.set_value("Distributor Order", do.name, "status", "Queued",
			update_modified=False)

		class Acked:
			def place_order(self, name):
				return {"web_ref": "W-CASE", "hold_status": "", "raw": {}, "ack_lines": [
					{"sku": CASE_SKU, "ack_qty": 120, "unit_cost": 7.95, "item_status": "OK"},
					# no Cost in the ack: the estimate stands
					{"sku": PLAIN_SKU, "ack_qty": 120, "unit_cost": 0, "item_status": "OK"}]}

		with mock.patch.object(tasks, "_provider_for", return_value=Acked()):
			tasks.place_order_job(do.name)
		do.reload()
		lines = {ln.sku: ln for ln in do.lines}
		self.assertEqual(do.status, "Placed")
		self.assertEqual(lines[CASE_SKU].unit_cost, 7.95)
		self.assertEqual(lines[PLAIN_SKU].unit_cost, 12.0)
