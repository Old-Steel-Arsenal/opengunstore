"""Register quick access (ffl_core/api/quick_access.py): who may change a store's tabs, what a tile
may be, and the register's item list without membership plan items.

Site tests on the bootstrap company's POS Profile, as a clerk (Sales User) or a manager (Sales Manager).
"""
from __future__ import annotations

import json

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.api import quick_access as qa
from ffl_core.setup import quick_access as setup
from ffl_core.tests.pos_opening import ensure_pos_profile
from ffl_core.tests.test_customer_profile import _hooks
from ffl_core.tests.test_membership import _plan
from ffl_core.tests.test_price_approval import CLERK, MANAGER, OTHER_CLERK, PIN, _priced_item, _staff

COMPANY = "FFL Test"
AMMO = "_Test QA Ammo"
LANE = "_Test QA Lane"
OLD = "_Test QA Disabled"


class QuickAccess(FrappeTestCase):

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		setup.ensure()
		_staff()
		self.profile = ensure_pos_profile(COMPANY)
		frappe.db.set_value("POS Profile", self.profile, qa.FIELD, None)
		_priced_item(AMMO, 19.99)
		_priced_item(LANE, 25)
		_priced_item(OLD, 5)
		frappe.db.set_value("Item", OLD, "disabled", 1)
		self.plan = _plan()

	def _tabs(self, *items):
		return [{"name": "Counter", "items": list(items)}]

	def test_wired_on_install_migrate_and_over_erpnext_get_items(self):
		hooks = _hooks()
		for key in ("after_install", "after_migrate"):
			self.assertIn("ffl_core.setup.quick_access.ensure", hooks[key])
		self.assertEqual(frappe.get_hooks("override_whitelisted_methods")
			["erpnext.selling.page.point_of_sale.point_of_sale.get_items"][-1], "ffl_core.api.quick_access.get_items")
		self.assertTrue(frappe.get_meta("POS Profile").has_field(qa.FIELD))

	def test_a_clerk_reads_but_cannot_save_without_a_manager(self):
		frappe.set_user(CLERK)
		got = qa.get(self.profile)
		self.assertFalse(got["can_edit"])
		self.assertIn(MANAGER, [a["user"] for a in got["approvers"]])
		with self.assertRaises(frappe.PermissionError):
			qa.save(self.profile, self._tabs(AMMO))

	def test_a_manager_signed_in_saves_and_every_register_reads_it(self):
		frappe.set_user(MANAGER)
		out = qa.save(self.profile, self._tabs(LANE, AMMO))
		self.assertEqual([t["item_code"] for t in out["tabs"][0]["items"]], [LANE, AMMO])
		frappe.set_user(CLERK)
		tile = qa.get(self.profile)["tabs"][0]["items"][1]
		self.assertEqual((tile["item_code"], tile["rate"], tile["actual_qty"]), (AMMO, 19.99, None))
		self.assertIn(tile["color"], qa.GROUP_COLORS)

	def test_a_managers_pin_unlocks_this_clerk_on_this_profile_only(self):
		frappe.set_user(CLERK)
		with self.assertRaises(frappe.ValidationError):
			qa.unlock(self.profile, MANAGER, pin="0000")
		token = qa.unlock(self.profile, MANAGER, pin=PIN)["token"]
		self.assertTrue(qa.get(self.profile, token)["can_edit"])
		qa.save(self.profile, self._tabs(AMMO), token)
		self.assertEqual(json.loads(frappe.db.get_value("POS Profile", self.profile, qa.FIELD)),
			[{"name": "Counter", "items": [AMMO]}])
		self.assertFalse(qa.can_edit(self.profile + "-other", token))
		frappe.set_user(OTHER_CLERK)
		with self.assertRaises(frappe.PermissionError):
			qa.save(self.profile, self._tabs(LANE), token)

	def test_a_clerk_cannot_unlock_with_a_clerks_pin(self):
		frappe.set_user(OTHER_CLERK)
		with self.assertRaises(frappe.ValidationError):
			qa.unlock(self.profile, CLERK, pin=PIN)

	def test_plan_fee_and_disabled_items_never_stay_on_a_tab(self):
		fee = self.plan.fees[0].item
		cleaned = qa.clean_tabs(self._tabs(AMMO, self.plan.item, fee, OLD, AMMO))
		self.assertEqual(cleaned, [{"name": "Counter", "items": [AMMO]}])
		# One stored before it became a plan item drops out of what the register shows.
		frappe.db.set_value("POS Profile", self.profile, qa.FIELD, json.dumps(self._tabs(self.plan.item, LANE)))
		self.assertEqual([t["item_code"] for t in qa.get(self.profile)["tabs"][0]["items"]], [LANE])

	def test_tab_names_are_needed_unique_and_tabs_limited(self):
		with self.assertRaises(frappe.ValidationError):
			qa.clean_tabs([{"name": "  ", "items": []}])
		with self.assertRaises(frappe.ValidationError):
			qa.clean_tabs([{"name": "Ammo", "items": []}, {"name": "ammo ", "items": []}])
		with self.assertRaises(frappe.ValidationError):
			qa.clean_tabs([{"name": f"T{i}", "items": []} for i in range(qa.MAX_TABS + 1)])
		with self.assertRaises(frappe.ValidationError):
			qa.clean_tabs([{"name": "Big", "items": [f"X{i}" for i in range(qa.MAX_TILES + 1)]}])
		self.assertEqual(qa.clean_tabs([{"name": " Range   day ", "items": []}])[0]["name"], "Range day")

	def test_search_marks_plan_items_and_the_register_list_leaves_them_out(self):
		frappe.set_user(CLERK)
		found = {r["item_code"]: r for r in qa.search(self.profile, self.plan.item)}
		self.assertTrue(found[self.plan.item]["blocked"])
		self.assertFalse(qa.search(self.profile, AMMO)[0]["blocked"])
		frappe.set_user("Administrator")
		listed = qa.get_items(0, 500, "Standard Selling", "All Item Groups", self.profile)
		codes = {i["item_code"] for i in listed["items"]}
		self.assertIn(AMMO, codes)
		self.assertNotIn(self.plan.item, codes)
		self.assertNotIn(self.plan.fees[0].item, codes)
		searched = qa.get_items(0, 40, "Standard Selling", "All Item Groups", self.profile, self.plan.item)
		self.assertNotIn(self.plan.item, {i["item_code"] for i in searched["items"]})

	def test_top_sellers_reads_this_profiles_sales(self):
		frappe.set_user(CLERK)
		self.assertIsInstance(qa.top_sellers(self.profile), list)
		self.assertEqual([t["item_code"] for t in qa.get_tiles(self.profile, [LANE, OLD, AMMO])], [LANE, AMMO])

	def test_stock_is_read_once_however_many_tiles(self):
		codes = [_priced_item(f"_Test QA Stock {i}", 10) for i in range(8)]
		frappe.db.set_value("Item", {"name": ("in", codes)}, "is_stock_item", 1)
		profile = qa._profile(self.profile)
		qa.tiles(profile, codes)   # warms the caches
		with self.assertQueryCount(12):
			self.assertEqual([t["actual_qty"] for t in qa.tiles(profile, codes)], [0] * 8)

	def test_stock_is_the_warehouse_less_open_tickets(self):
		code = _priced_item(f"_Test QA Sold {frappe.generate_hash(length=6)}", 10)
		frappe.db.set_value("Item", code, "is_stock_item", 1)
		profile = qa._profile(self.profile)
		for doc in ({"doctype": "Bin", "item_code": code, "warehouse": profile.warehouse, "actual_qty": 10, "reserved_stock": 1},
				{"doctype": "POS Invoice", "name": f"_T-{code}", "docstatus": 1},
				{"doctype": "POS Invoice Item", "parent": f"_T-{code}", "parenttype": "POS Invoice", "parentfield": "items",
					"docstatus": 1, "item_code": code, "warehouse": profile.warehouse, "qty": 2, "stock_qty": 2}):
			row = frappe.get_doc(doc)
			row.name = row.name or frappe.generate_hash(length=10)
			row.db_insert()
		self.assertEqual([(t["item_code"], t["actual_qty"]) for t in qa.tiles(profile, [code, AMMO])], [(code, 7), (AMMO, None)])

	def test_tints_follow_the_group_and_a_firearm_is_purple(self):
		self.assertEqual(qa.color_of("Ammunition", 0), qa.color_of("Ammunition", 0))
		self.assertEqual(qa.color_of("Ammunition", 1), qa.FIREARM_COLOR)

	def test_a_tile_keeps_to_the_profiles_item_groups(self):
		for group, item in (("_Test QA Allowed Group", AMMO), ("_Test QA Other Group", LANE)):
			if not frappe.db.exists("Item Group", group):
				frappe.get_doc({"doctype": "Item Group", "item_group_name": group,
					"parent_item_group": "All Item Groups"}).insert()
			frappe.db.set_value("Item", item, "item_group", group)
		groups = [g.item_group for g in frappe.get_doc("POS Profile", self.profile).item_groups]
		self.addCleanup(lambda: self._set_groups(groups))
		self._set_groups(["_Test QA Allowed Group"])
		frappe.set_user(MANAGER)
		saved = qa.save(self.profile, self._tabs(LANE, AMMO))
		self.assertEqual([t["item_code"] for t in saved["tabs"][0]["items"]], [AMMO])
		self.assertNotIn(LANE, [r["item_code"] for r in qa.search(self.profile, "_Test QA")])

	def _set_groups(self, groups):
		frappe.set_user("Administrator")
		doc = frappe.get_doc("POS Profile", self.profile)
		doc.set("item_groups", [{"item_group": g} for g in groups])
		doc.save()

	def test_a_tile_priced_only_in_another_uom_sells_in_that_uom(self):
		box = "_Test QA Box"
		if not frappe.db.exists("UOM", box):
			frappe.get_doc({"doctype": "UOM", "uom_name": box}).insert()
		item = frappe.get_doc("Item", AMMO)
		if not any(u.uom == box for u in item.uoms):
			item.append("uoms", {"uom": box, "conversion_factor": 20})
			item.save()
		price_list = frappe.db.get_value("POS Profile", self.profile, "selling_price_list")
		frappe.db.delete("Item Price", {"item_code": AMMO, "price_list": price_list})
		frappe.get_doc({"doctype": "Item Price", "item_code": AMMO, "price_list": price_list,
			"uom": box, "price_list_rate": 350}).insert()
		tile = qa.get_tiles(self.profile, [AMMO])[0]
		self.assertEqual((tile["uom"], tile["rate"]), (box, 350))
