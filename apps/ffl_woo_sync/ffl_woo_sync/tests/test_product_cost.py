"""Product costs → WooCommerce's Cost of Goods Sold field (woocommerce/cost.py): real
receipts and Serial Nos against a fake store that has the feature on."""
from __future__ import annotations

from unittest.mock import patch

import frappe
import requests

from ffl_woo_sync.tests.fake_store import StoreCase
from ffl_woo_sync.woocommerce import cost, sync

WAREHOUSE = "Stores - FT"


class CostCase(StoreCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("WooCommerce Settings", cost.FIELD, 1)
		self.house = {}
		get_hooks = frappe.get_hooks
		self._start(patch("frappe.get_hooks", side_effect=lambda *a, **kw: ["house"]
			if a and a[0] == cost.HOUSE_COST_HOOK else get_hooks(*a, **kw)))
		get_attr = frappe.get_attr
		self._start(patch("frappe.get_attr", side_effect=lambda path: (lambda codes: {
			c: v for c, v in self.house.items() if c in codes}) if path == "house" else get_attr(path)))

	def receive(self, item, rate, qty=1, serial=None, **serial_fields):
		from ffl_core.firearm import serialized_receipt_row

		row = serialized_receipt_row(item_code=item, qty=qty, warehouse=WAREHOUSE, basic_rate=rate,
			serial=serial) if serial else {"item_code": item, "qty": qty, "t_warehouse": WAREHOUSE, "basic_rate": rate}
		if not rate:
			row["allow_zero_valuation_rate"] = 1
		entry = frappe.get_doc({"doctype": "Stock Entry", "stock_entry_type": "Material Receipt",
			"company": frappe.db.get_value("Warehouse", WAREHOUSE, "company"), "items": [row]})
		entry.flags.ignore_permissions = True
		entry.insert()
		entry.submit()
		if serial:
			frappe.db.set_value("Serial No", serial, {"purchase_rate": rate, "sell_price": 900, **serial_fields})
		return serial

	def gun(self, item, rate, name="G", **fields):
		return self.receive(item, rate, serial=f"{name}{self.token}", **fields)

	def on_store(self, pid):
		row = self.store.products[pid].get("cost_of_goods_sold") or {}
		return (row.get("values") or [{}])[0].get("defined_value")

	def feature_on(self):
		"""The store answers ``cost_of_goods_sold`` with its total, as WooCommerce does."""
		handle = self.store._handle

		def answer(method, path, params, body):
			status, rows = handle(method, path, params, body)
			for row in rows if isinstance(rows, list) else []:
				values = (row.get("cost_of_goods_sold") or {}).get("values") or []
				row["cost_of_goods_sold"] = {"values": values, "total_value": sum(v["defined_value"] for v in values)}
			return status, rows
		self._start(patch.object(self.store, "_handle", side_effect=answer))

	def sync(self):
		self.store.writes.clear()
		return cost.sync_costs()


class WhatAProductCost(CostCase):
	def test_a_gun_costs_its_ledger_value_not_its_purchase_rate(self):
		item = self.make_item("RIFLE", "Rifle")
		gun = self.gun(item, 425.64)
		frappe.db.set_value("Serial No", gun, "purchase_rate", 446.80)
		self.assertEqual(cost.serial_costs([gun]), {gun: 425.64})

	def test_placeholders_are_unknown_and_consigned_or_free_guns_carry_none(self):
		item = self.make_item("RIFLE", "Rifle")
		guns = {
			self.gun(item, 0, "ZERO"): None,
			self.gun(item, 0.01, "CENT"): None,
			# "confirmed free" was ticked to get past the question; its price came later
			self.gun(item, 0, "LATER", zero_cost_confirmed=1, purchase_rate=300): None,
			self.gun(item, 0, "FREE", zero_cost_confirmed=1): 0.0,
			self.gun(item, 500, "CONS", is_consignment=1): 0.0,
			self.gun(item, 500, "XFER", is_transfer_gun=1): None,
		}
		self.assertEqual(cost.serial_costs(list(guns)), guns)

	def test_a_uniform_price_gun_costs_the_average_of_its_own_guns(self):
		item = self.make_item("UNI", "Rifle", uniform_sell_price=1)
		self.gun(item, 400, "A")
		self.gun(item, 450, "B")
		self.gun(item, 9000, "C", is_consignment=1)
		self.assertEqual(cost.item_costs([item]), {item: 425.0})
		self.gun(item, 0, "D")
		self.assertEqual(cost.item_costs([item]), {item: None}, "one unknown gun makes the average unknown")

	def test_other_stock_costs_its_book_value_per_unit(self):
		item, empty, free = self.make_item("ACC"), self.make_item("EMPTY"), self.make_item("ZERO")
		self.receive(item, 10, qty=3)
		self.receive(item, 20, qty=1)
		self.receive(free, 0, qty=1)
		self.assertEqual(cost.item_costs([item, empty, free]), {item: 12.5, empty: None, free: None})

	def test_a_drop_ship_product_costs_what_its_house_charges(self):
		item, unpriced = self.make_item("DS"), self.make_item("DS2")
		self.receive(item, 10)
		self.receive(unpriced, 10)
		self.house = {item: 71.25, unpriced: None}
		self.assertEqual(cost.item_costs([item, unpriced]), {item: 71.25, unpriced: None})


class WritingItToTheStore(CostCase):
	def setUp(self):
		super().setUp()
		self.feature_on()
		self.item = self.make_item("ACC")
		self.receive(self.item, 12.5, qty=2)
		self.pid = self.list_item(self.item, stock_quantity=2, name="Written by hand")

	def test_it_writes_the_cost_alone_and_only_when_it_differs(self):
		self.assertEqual(self.sync(), {"written": 1, "errors": []})
		body = {"id": self.pid, "cost_of_goods_sold": {"values": [{"defined_value": 12.5}]}}
		self.assertIn(("POST", "products/batch", {"update": [body]}), self.store.writes)
		self.assertEqual(self.sync()["written"], 0)
		self.assertEqual(self.store.writes, [])
		self.receive(self.item, 22.5, qty=2)
		self.assertEqual(self.sync()["written"], 1)
		self.assertEqual(self.on_store(self.pid), 17.5)

	def test_a_sold_out_product_and_a_sold_gun_keep_their_last_cost(self):
		item = self.make_item("RIFLE", "Rifle")
		gun = self.gun(item, 600)
		gun_pid = self.list_gun(gun)
		self.sync()
		frappe.db.set_value("Serial No", gun, "status", "Delivered")
		frappe.db.set_value("Bin", {"item_code": self.item}, {"actual_qty": 0, "stock_value": 0})
		self.assertEqual(self.sync()["written"], 0)
		self.assertEqual((self.on_store(gun_pid), self.on_store(self.pid)), (600.0, 12.5))

	def test_a_gun_that_turns_out_consigned_loses_its_cost(self):
		gun = self.gun(self.make_item("RIFLE", "Rifle"), 600)
		pid = self.list_gun(gun)
		self.sync()
		frappe.db.set_value("Serial No", gun, "is_consignment", 1)
		self.sync()
		self.assertEqual(self.on_store(pid), 0.0)

	def test_off_in_settings_nothing_is_sent(self):
		frappe.db.set_single_value("WooCommerce Settings", cost.FIELD, 0)
		self.assertEqual(self.sync()["written"], 0)
		self.assertEqual(cost.for_new_product("Item", self.item), {})
		self.assertEqual(self.store.writes, [])

	def test_the_preview_reads_and_writes_nothing_on_the_store(self):
		self.store.on_request = lambda *a: self.fail("the preview asked the website")
		row = next(r for r in cost.preview_product_costs()["products"] if r["name"] == self.item)
		self.assertEqual((row["product_id"], row["cost"]), (str(self.pid), 12.5))

	def test_one_refused_product_is_reported_and_the_rest_land(self):
		other = self.make_item("ACC2")
		self.receive(other, 5)
		other_pid = self.list_item(other)
		handle = self.store._handle

		def refuse_one(method, path, params, body):
			if path == "products/batch":
				rows = handle(method, path, params, {"update": [u for u in body["update"] if u["id"] != self.pid]})[1]["update"]
				return 200, {"update": [*rows, {"id": self.pid, "error": {"code": "x", "message": "boom"}}]}
		self.store.on_request = refuse_one
		result = self.sync()
		self.assertEqual(result["errors"], [f"{self.pid}: boom"])
		self.assertEqual(self.on_store(other_pid), 5.0)

	def test_an_unanswered_batch_is_reported(self):
		def drop(method, path, params, body):
			if path == "products/batch":
				raise requests.Timeout("no answer")
		self.store.on_request = drop
		self.assertEqual(self.sync(), {"written": 0, "errors": ["no answer"]})


class TheStoreHasTheFeatureOff(CostCase):
	def test_it_says_so_and_writes_nothing(self):
		item = self.make_item("ACC")
		self.receive(item, 12.5)
		self.list_item(item)
		self.assertRaisesRegex(frappe.ValidationError, "Cost of Goods Sold is off", self.sync)
		self.assertEqual(self.store.writes, [])


class ANewListing(CostCase):
	def test_it_goes_up_with_its_cost(self):
		item = self.make_item("ACC")
		self.receive(item, 12.5)
		sync.push_item(item)
		gun = self.gun(self.make_item("RIFLE", "Rifle"), 600)
		sync.push_serial(gun)
		self.assertEqual(self.on_store(int(frappe.db.get_value("Item", item, "woo_product_id"))), 12.5)
		self.assertEqual(self.on_store(int(frappe.db.get_value("Serial No", gun, "woo_product_id"))), 600.0)

	def test_a_cost_that_cannot_be_read_does_not_hold_the_listing_back(self):
		item = self.make_item("ACC")
		self.receive(item, 12.5)
		with patch.object(cost, "item_costs", side_effect=RuntimeError("catalog down")):
			sync.push_item(item)
		self.assertIsNone(self.on_store(int(frappe.db.get_value("Item", item, "woo_product_id"))))

	def test_a_later_push_never_sends_a_cost(self):
		item = self.make_item("ACC")
		self.receive(item, 12.5)
		self.list_item(item)
		sync.push_item(item)
		self.assertFalse([w for w in self.store.writes if "cost_of_goods_sold" in (w[2] or {})])


class Variations(CostCase):
	def setUp(self):
		super().setUp()
		self.feature_on()
		self.template = self.make_item("TPL")
		self.parent = self.list_item(self.template, type="variable")
		frappe.db.set_value("Item", self.template, "has_variants", 1)

	def variant(self, code, rate):
		item = self.make_item(code)
		self.receive(item, rate)
		pid = self.store.add(item, self.parent)
		frappe.db.set_value("Item", item, {"variant_of": self.template, "woo_product_id": str(pid), "woo_listed": 1})
		return pid

	def test_one_refused_variation_does_not_stop_the_others(self):
		refused, other = self.variant("A", 8), self.variant("B", 9)
		self.store.on_request = lambda method, path, *a: (400, {"code": "x", "message": "boom"}) \
			if method == "PUT" and path.endswith(f"/{refused}") else None
		result = self.sync()
		self.assertEqual((result["written"], len(result["errors"])), (1, 1))
		self.assertIn(str(refused), result["errors"][0])
		self.assertEqual(self.on_store(other), 9.0)

	def test_a_variation_is_written_under_its_parent(self):
		pid, parent = self.variant("VAR", 8), self.parent
		self.assertEqual(self.sync()["written"], 1)
		self.assertEqual([(m, p) for m, p, _ in self.store.writes], [("PUT", f"products/{parent}/variations/{pid}")])
		self.assertEqual(self.on_store(pid), 8.0)
		self.assertIs(self.store.products[pid]["cost_of_goods_sold"]["defined_value_is_additive"], False)
		self.assertEqual(self.sync()["written"], 0)
