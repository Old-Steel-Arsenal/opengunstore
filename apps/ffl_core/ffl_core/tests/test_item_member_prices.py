"""Member prices on the Item and Item Group forms (ffl_core/item_member_prices.py).

Site tests on the member-benefit fixtures (test_member_benefits): the form reads and writes the
plans' own benefit rows, so every write is checked by the plan's save. Other plans may exist on the
site; each assertion looks only at the plans the test made.
"""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core import item_member_prices as imp
from ffl_core import membership_benefits as mb
from ffl_core.tests import test_member_benefits as tmb
from ffl_core.tests.test_customer_profile import _uniq, _user


def _mine(out: dict, *plans) -> list:
	names = {p.name for p in plans}
	return [r for r in out["rows"] if r.plan in names]


class Wiring(FrappeTestCase):

	def test_both_forms_load_the_section(self):
		import ast
		import os

		with open(os.path.join(frappe.get_app_path("ffl_core"), "hooks.py")) as f:
			tree = ast.parse(f.read())
		js = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
			and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "doctype_js")
		self.assertIn("public/js/item_member_prices.js", js["Item"])
		self.assertEqual(js["Item Group"], "public/js/item_member_prices.js")


class ItemForm(tmb._Base):

	def setUp(self):
		super().setUp()
		self.item = tmb._item("FORM", 20, group=tmb.SUB_GROUP, exempt=self.exempt)
		tmb._price(self.item, 17, tmb.MEMBER_LIST)
		self.basic = tmb._plan(tmb._benefit(mb.ON_ITEM, self.item, mb.PERCENT, 10, days="Sat"))
		self.premium = tmb._plan(tmb._benefit(mb.ON_GROUP, tmb.GROUP, mb.AMOUNT, 1.5, uses=2),
			tmb._benefit(mb.ON_PRICE_LIST, tmb.MEMBER_LIST, mb.LIST_PRICE))

	def test_lists_every_row_that_reaches_the_item_with_its_price_today(self):
		out = imp.get_member_prices("Item", self.item)
		self.assertEqual(out["list_rate"], 20)
		got = {(r.plan, r.source, r.via): (r.member_price, r.editable) for r in _mine(out, self.basic, self.premium)}
		self.assertEqual(got, {
			(self.basic.name, "Direct", None): (18, 1),                        # its day rule aside
			(self.premium.name, "Item Group", tmb.GROUP): (18.5, 0),            # a parent group
			(self.premium.name, "Price List", tmb.MEMBER_LIST): (17, 0),
		})
		self.assertTrue(out["can_edit"])
		self.assertIn(self.basic.name, [p.name for p in out["plans"]])

	def test_an_item_outside_the_group_and_price_list_sees_only_its_own_rows(self):
		other = tmb._item("ELSE", 20)
		self.assertEqual(_mine(imp.get_member_prices("Item", other), self.basic, self.premium), [])

	def test_a_membership_fee_item_shows_nothing_and_takes_nothing(self):
		out = imp.get_member_prices("Item", self.basic.item)
		self.assertTrue(out["never"])
		self.assertEqual(out["rows"], [])
		with self.assertRaisesRegex(frappe.ValidationError, "never takes a member price"):
			imp.save_member_price("Item", self.basic.item, self.premium.name, mb.PERCENT, 10)

	def test_add_change_remove_write_the_plans_own_rows(self):
		imp.save_member_price("Item", self.item, self.premium.name, mb.FIXED, 15, uses_per_day=1, days="sun",
			label="Club price")
		plan = frappe.get_doc("Membership Plan", self.premium.name)
		row = plan.benefits[-1]
		self.assertEqual((row.applies_to, row.item, row.benefit_type, row.value, row.uses_per_day, row.days, row.label),
			(mb.ON_ITEM, self.item, mb.FIXED, 15, 1, "Sun", "Club price"))   # the plan's save tidied the days
		out = imp.save_member_price("Item", self.item, self.premium.name, mb.PERCENT, 25, benefit=row.name)
		changed = next(r for r in out["rows"] if r.name == row.name)
		self.assertEqual((changed.benefit_type, changed.value, changed.uses_per_day, changed.days, changed.label),
			(mb.PERCENT, 25, 0, None, None))
		self.assertEqual(changed.member_price, 15)
		out = imp.delete_member_price("Item", self.item, self.premium.name, row.name)
		self.assertNotIn(row.name, [r.name for r in out["rows"]])
		self.assertEqual(len(frappe.get_doc("Membership Plan", self.premium.name).benefits), 2)

	def test_a_monthly_guest_pass_is_saved_and_priced(self):
		out = imp.save_member_price("Item", self.item, self.premium.name, mb.PERCENT, 50, uses_per_day=2,
			uses_period=mb.MONTH, for_guests=1)
		row = frappe.get_doc("Membership Plan", self.premium.name).benefits[-1]
		self.assertEqual((row.uses_per_day, row.uses_period, row.for_guests), (2, mb.MONTH, 1))
		shown = next(r for r in out["rows"] if r.name == row.name)
		self.assertEqual((shown.uses_period, shown.for_guests, shown.member_price), (mb.MONTH, 1, 10))

	def test_a_row_from_the_group_is_changed_on_its_plan(self):
		group_row = self.premium.benefits[0].name
		with self.assertRaisesRegex(frappe.ValidationError, "Change it there"):
			imp.save_member_price("Item", self.item, self.premium.name, mb.PERCENT, 50, benefit=group_row)
		with self.assertRaisesRegex(frappe.ValidationError, "Change it there"):
			imp.delete_member_price("Item", self.item, self.premium.name, group_row)
		with self.assertRaisesRegex(frappe.ValidationError, "no longer on plan"):
			imp.delete_member_price("Item", self.item, self.basic.name, group_row)

	def test_the_plans_checks_run(self):
		taxed = tmb._item("TAXED", 30)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be given for free"):
			imp.save_member_price("Item", taxed, self.basic.name, mb.FIXED, 0)
		with self.assertRaisesRegex(frappe.ValidationError, "at most 100"):
			imp.save_member_price("Item", self.item, self.basic.name, mb.PERCENT, 150)
		with self.assertRaisesRegex(frappe.ValidationError, "Pick Percent off"):
			imp.save_member_price("Item", self.item, self.basic.name, mb.LIST_PRICE, 0)
		self.assertEqual(len(frappe.get_doc("Membership Plan", self.basic.name).benefits), 1)

	def test_the_counter_reads_a_manager_writes(self):
		clerk = _user(f"imp-clerk-{frappe.generate_hash(length=6)}@example.com", "Sales User")
		frappe.set_user(clerk)
		try:
			out = imp.get_member_prices("Item", self.item)
			self.assertFalse(out["can_edit"])
			self.assertEqual(out["plans"], [])
			self.assertFalse(any(r.editable for r in out["rows"]))
			with self.assertRaises(frappe.PermissionError):
				imp.save_member_price("Item", self.item, self.basic.name, mb.PERCENT, 20)
			with self.assertRaises(frappe.PermissionError):
				imp.delete_member_price("Item", self.item, self.basic.name, self.basic.benefits[0].name)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.get_doc("Membership Plan", self.basic.name).benefits[0].value, 10)

	def test_only_items_and_item_groups(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Item or an Item Group"):
			imp.get_member_prices("Customer", "anyone")


class ItemGroupForm(tmb._Base):

	def test_own_rows_edit_parent_rows_link(self):
		plan = tmb._plan(tmb._benefit(mb.ON_GROUP, tmb.GROUP, mb.PERCENT, 10),
			tmb._benefit(mb.ON_GROUP, tmb.SUB_GROUP, mb.AMOUNT, 2))
		out = imp.get_member_prices("Item Group", tmb.SUB_GROUP)
		got = {(r.item_group, r.source, r.editable) for r in _mine(out, plan)}
		self.assertEqual(got, {(tmb.SUB_GROUP, "Direct", 1), (tmb.GROUP, "Item Group", 0)})
		self.assertNotIn("list_rate", out)
		out = imp.save_member_price("Item Group", tmb.SUB_GROUP, plan.name, mb.PERCENT, 5)
		added = frappe.get_doc("Membership Plan", plan.name).benefits[-1]
		self.assertEqual((added.applies_to, added.item_group, added.value), (mb.ON_GROUP, tmb.SUB_GROUP, 5))
		with self.assertRaisesRegex(frappe.ValidationError, "Change it there"):
			imp.delete_member_price("Item Group", tmb.SUB_GROUP, plan.name, plan.benefits[0].name)
