"""Family and group memberships (ffl_core/membership.py "Family and group members"): a plan's People
per Membership, the members table, and member benefits reaching every member.

Site tests on the bootstrap company, the register fixtures of test_member_benefits; nothing is
stubbed. The two-session case commits on purpose and deletes what it made.
"""
from __future__ import annotations

import threading
import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, formatdate, getdate, nowdate

from ffl_core import membership as ms
from ffl_core import membership_benefits as mb
from ffl_core.setup.member_benefits import BENEFICIARY_FIELD, MEMBERSHIP_FIELD
from ffl_core.tests import test_gunsmith_work_order as gw
from ffl_core.tests import test_member_benefits as tmb
from ffl_core.tests.test_customer_profile import _uniq, _user


def _plan(people: int, *benefits) -> frappe._dict:
	from ffl_core.tests.test_membership import _item as dues_item

	return frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Family"), "active": 1, "billing_period": "Yearly",
		"price": 650, "item": dues_item("DUES"), "auto_renew_default": 0,
		"max_members": people, "benefits": [dict(b) for b in benefits]}).insert(ignore_permissions=True)


class _Base(tmb._Base):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.lane = tmb._item("LANE", 40, group=tmb.SUB_GROUP, exempt=self.exempt)
		self.plan = _plan(3, tmb._benefit(mb.ON_GROUP, tmb.GROUP, mb.PERCENT, 50, uses=1, label="Range"))
		self.benefit = self.plan.benefits[0].name
		self.holder = gw._customer().name
		self.membership = tmb._member(self.holder, self.plan)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()


class MemberBenefits(_Base):

	def test_a_member_gets_the_member_price_and_their_own_uses(self):
		kid = gw._customer().name
		self.assertFalse(ms.is_member(kid))
		self.assertEqual(mb.member_price(kid, self.lane)["rate"], 40)
		row = ms.add_member(self.membership, kid, "Child")
		self.assertEqual([(m["customer"], m["relationship"]) for m in row["members"]], [(kid, "Child")])
		self.assertTrue(ms.is_member(kid))
		self.assertTrue(ms.is_member(kid, self.plan.name))
		self.assertEqual(ms.memberships_of(kid), [self.membership])
		out = mb.member_price(kid, self.lane)
		self.assertEqual((out["rate"], out["membership"], out["benefit"]), (20, self.membership, self.benefit))
		# One use a day each: the holder's use does not take the member's.
		inv = tmb._ticket(self.holder, (self.lane, 1))
		self.assertEqual(flt(inv.items[0].rate), 20)
		inv = tmb._ticket(kid, (self.lane, 1))
		line = inv.items[0]
		self.assertEqual((flt(line.rate), line.get(BENEFICIARY_FIELD), line.get(MEMBERSHIP_FIELD)),
			(20, kid, self.membership))
		usage = mb.benefit_usage(kid, self.benefit)
		self.assertEqual((usage["limit"], usage["used"], usage["left"]), (1, 1, 0))
		self.assertEqual(mb.benefit_usage(self.holder, self.benefit)["used"], 1)
		self.assertEqual(flt(tmb._ticket(kid, (self.lane, 1)).items[0].rate), 40, "the member's own use is spent")

	def test_the_badge_names_the_holder(self):
		kid = gw._customer().name
		ms.add_member(self.membership, kid)
		holder_name = frappe.db.get_value("Customer", self.holder, "customer_name")
		badge = mb.membership_badge(kid)
		until = formatdate(add_days(getdate(nowdate()), 334))
		self.assertEqual(badge["text"], f"{self.plan.plan_name} · via {holder_name} · to {until} · Range 0/1 today")
		self.assertEqual(badge["memberships"][0]["holder"], self.holder)
		self.assertNotIn("via", mb.membership_badge(self.holder)["text"])

	def test_removed_member_loses_the_benefits_the_same_day(self):
		kid = gw._customer().name
		ms.add_member(self.membership, kid)
		draft = tmb._ticket(kid, (self.lane, 1))
		self.assertEqual(flt(draft.items[0].rate), 20)
		row = ms.remove_member(self.membership, kid)
		self.assertEqual(row["members"], [])
		self.assertEqual(row["places_left"], 2)
		self.assertFalse(ms.is_member(kid))
		self.assertIsNone(mb.membership_badge(kid))
		self.assertEqual(mb.member_price(kid, self.lane)["rate"], 40)
		draft.reload()
		draft.save()
		self.assertEqual(flt(draft.items[0].rate), 40, "a draft priced for the member goes back to the list price")
		with self.assertRaises(frappe.ValidationError):
			ms.remove_member(self.membership, kid)

	def test_a_banned_customer_has_no_benefits_and_the_others_keep_theirs(self):
		kid = gw._customer().name
		ms.add_member(self.membership, kid)
		for banned, other in ((self.holder, kid), (kid, self.holder)):
			with self.subTest(banned="holder" if banned == self.holder else "member"):
				frappe.db.set_value("Customer", banned, "customer_status", "Banned")
				self.assertFalse(ms.is_member(banned))
				self.assertIsNone(mb.membership_badge(banned))
				self.assertEqual(mb.member_price(banned, self.lane)["rate"], 40)
				self.assertEqual(mb.member_price(other, self.lane)["rate"], 20)
				# A manager may still let them buy for half an hour: at the regular price.
				frappe.db.set_value("Customer", banned, "ban_override_until", add_days(nowdate(), 1))
				self.assertEqual(flt(tmb._ticket(banned, (self.lane, 1)).items[0].rate), 40)
				frappe.db.set_value("Customer", banned, "customer_status", "Active")
				self.assertEqual(mb.member_price(banned, self.lane)["rate"], 20)

	def test_members_stop_when_the_membership_stops(self):
		kid = gw._customer().name
		ms.add_member(self.membership, kid)
		frappe.db.set_value(ms.DOCTYPE, self.membership, {"status": ms.PAST_DUE, "grace_until": nowdate()})
		self.assertTrue(ms.is_member(kid), "within the holder's grace")
		frappe.db.set_value(ms.DOCTYPE, self.membership, "grace_until", add_days(nowdate(), -1))
		self.assertFalse(ms.is_member(kid))
		frappe.db.set_value(ms.DOCTYPE, self.membership, "status", ms.SUSPENDED)
		self.assertFalse(ms.is_member(kid))
		self.assertEqual(mb.member_price(kid, self.lane)["rate"], 40)
		self.assertIsNone(mb.membership_badge(kid))


class Places(_Base):

	def test_the_holder_takes_a_place(self):
		a, b, c = (gw._customer().name for _ in range(3))
		ms.add_member(self.membership, a)
		row = ms.add_member(self.membership, b)
		self.assertEqual((row["places_left"], row["can_add_member"]), (0, False))
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.add_member(self.membership, c)
		self.assertIn("is for 3 people", str(ctx.exception))
		ms.remove_member(self.membership, a)
		self.assertEqual(ms.add_member(self.membership, c)["places_left"], 0, "a removed member's place is free")

	def test_a_company_holder_takes_no_place(self):
		company = gw._customer(customer_type="Company").name
		group = tmb._member(company, self.plan)
		for _ in range(3):
			row = ms.add_member(group, gw._customer().name)
		self.assertEqual(row["places_left"], 0)
		with self.assertRaises(frappe.ValidationError):
			ms.add_member(group, gw._customer().name)

	def test_a_one_person_plan_has_no_members(self):
		single = _plan(1)
		self.assertEqual(single.max_members, 1)
		m = tmb._member(gw._customer().name, single)
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.add_member(m, gw._customer().name)
		self.assertIn("one person", str(ctx.exception))
		self.assertFalse(ms.get_memberships(frappe.db.get_value(ms.DOCTYPE, m, "customer"))["memberships"][0]
			["can_add_member"])

	def test_fewer_places_than_members_is_refused(self):
		ms.add_member(self.membership, gw._customer().name)
		ms.add_member(self.membership, gw._customer().name)
		plan = frappe.get_doc(ms.PLAN, self.plan.name)
		plan.max_members = 2
		with self.assertRaises(frappe.ValidationError) as ctx:
			plan.save(ignore_permissions=True)
		self.assertIn(f"{self.membership} has 3 people", str(ctx.exception))
		plan.reload()
		plan.max_members = 5
		plan.save(ignore_permissions=True)
		self.assertEqual(ms.get_memberships(self.holder)["memberships"][0]["places_left"], 2)

	def test_who_cannot_be_added(self):
		kid = gw._customer().name
		ms.add_member(self.membership, kid)
		self.assertEqual(len(ms.add_member(self.membership, kid)["members"]), 1, "adding again changes nothing")
		with self.assertRaises(frappe.ValidationError):
			ms.add_member(self.membership, self.holder)
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.add_member(self.membership, gw._customer(customer_type="Company").name)
		self.assertIn("company", str(ctx.exception))
		# One live membership of a plan per person, held or shared.
		other = tmb._member(gw._customer().name, self.plan)
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.add_member(other, kid)
		self.assertIn("already a member", str(ctx.exception))
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.start_membership(kid, self.plan.name)
		self.assertIn("Remove them from it first", str(ctx.exception))
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.add_member(self.membership, frappe.db.get_value(ms.DOCTYPE, other, "customer"))
		self.assertIn("their own", str(ctx.exception))
		# Another plan is another membership.
		self.assertTrue(ms.add_member(tmb._member(gw._customer().name, _plan(2)), kid))
		frappe.db.set_value(ms.DOCTYPE, self.membership, "status", ms.CANCELLED)
		with self.assertRaises(frappe.ValidationError):
			ms.add_member(self.membership, gw._customer().name)

	def test_members_change_only_from_the_panel(self):
		doc = frappe.get_doc(ms.DOCTYPE, self.membership)
		doc.append("members", {"customer": gw._customer().name})
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)

	def test_the_counter_adds_and_removes(self):
		kid = gw._customer().name
		clerk = _user("family-clerk@example.com", "Sales User")
		books = _user("family-books@example.com", "Accounts User")
		frappe.set_user(clerk)
		self.assertEqual(ms.add_member(self.membership, kid)["members"][0]["customer"], kid)
		ms.remove_member(self.membership, kid)
		frappe.set_user(books)
		with self.assertRaises(frappe.PermissionError):
			ms.add_member(self.membership, kid)


class Panel(_Base):

	def test_panel_page_and_family(self):
		spouse = gw._customer(primary_customer=self.holder, relationship="Spouse").name
		kid = gw._customer().name
		out = ms.get_memberships(self.holder)
		self.assertEqual([f["name"] for f in out["family"]], [spouse])
		ms.add_member(self.membership, kid, "Child")
		row = ms.get_memberships(self.holder)["memberships"][0]
		self.assertEqual((row["max_members"], row["people"], row["places_left"], row["members"][0]["relationship"]),
			(3, 2, 1, "Child"))
		with self.assertRaises(frappe.ValidationError):
			ms.add_member(self.membership, gw._customer().name, "Cousin")
		shared = ms.get_memberships(kid)
		self.assertEqual(shared["memberships"], [])
		self.assertEqual([(s["name"], s["holder"], s["gives_benefits"]) for s in shared["shared"]],
			[(self.membership, self.holder, True)])
		kid_name = frappe.db.get_value("Customer", kid, "customer_name")
		page = ms.page_members(plan=self.plan.name, search=kid_name)
		self.assertEqual([(r["name"], r["members"]) for r in page["rows"]], [(self.membership, 1)])
		plan = next(p for p in ms.page_overview()["plans"] if p.name == self.plan.name)
		self.assertEqual(plan.max_members, 3)


class MergedCustomers(_Base):
	"""Two customer records on live memberships of one plan are not merged: the membership could not be saved again."""

	def _refused(self, source: str, target: str, *named: str):
		from frappe.model.rename_doc import rename_doc

		from ffl_core.customer_profile import merge_customer

		for merge in (merge_customer, lambda a, b: rename_doc("Customer", a, b, merge=True, show_alert=False)):
			with self.assertRaises(frappe.ValidationError) as ctx:
				merge(source, target)
			for text in (self.plan.name, *named):
				self.assertIn(text, str(ctx.exception))
			self.assertTrue(frappe.db.exists("Customer", source))

	def test_both_hold_the_plan(self):
		twin = gw._customer().name
		other = tmb._member(twin, self.plan)
		self._refused(twin, self.holder, self.membership, other)

	def test_the_holder_and_their_own_member(self):
		twin = gw._customer().name
		ms.add_member(self.membership, twin)
		self._refused(twin, self.holder, self.membership)
		self._refused(self.holder, twin, self.membership)

	def test_two_members_of_one_membership(self):
		a, b = gw._customer().name, gw._customer().name
		ms.add_member(self.membership, a)
		ms.add_member(self.membership, b)
		self._refused(a, b, self.membership)

	def test_one_holds_the_plan_the_other_shares_it(self):
		twin = gw._customer().name
		family = tmb._member(gw._customer().name, self.plan)
		ms.add_member(family, twin)
		self._refused(twin, self.holder, self.membership, family)

	def test_other_plans_and_ended_memberships_merge(self):
		from ffl_core.customer_profile import merge_customer

		twin = gw._customer().name
		other = tmb._member(twin, _plan(1))
		tmb._member(twin, self.plan, status=ms.CANCELLED)
		merge_customer(twin, self.holder)
		self.assertEqual(ms.memberships_of(self.holder, ms.LIVE), sorted([self.membership, other]))
		for name in (self.membership, other):
			ms._save(frappe.get_doc(ms.DOCTYPE, name))


class TwoScreensAtOnce(FrappeTestCase):
	"""Two counters add a member to the same membership with one place left: one gets it. Commits on
	purpose (a second connection sees only committed rows) and deletes what it made."""

	def test_the_last_place_goes_to_one(self):
		frappe.set_user("Administrator")
		made = []
		plan = _plan(2)
		made += [("Item", plan.item), ("Membership Plan", plan.name)]
		people = [gw._customer().name for _ in range(3)]
		made += [("Customer", c) for c in people]
		membership = tmb._member(people[0], plan)
		made.insert(0, ("Membership", membership))
		frappe.db.commit()
		site, results = frappe.local.site, []
		barrier = threading.Barrier(2)
		real_rows = ms._member_rows

		def slow_rows(name):
			rows = real_rows(name)
			time.sleep(1.5)   # both sessions inside the count at once, unless the lock serializes them
			return rows

		def add(customer):
			frappe.init(site=site, sites_path=frappe.local.sites_path if hasattr(frappe.local, "sites_path") else ".")
			frappe.connect()
			try:
				frappe.set_user("Administrator")
				barrier.wait(timeout=30)
				ms.add_member(membership, customer)
				frappe.db.commit()
				results.append(("ok", customer))
			except Exception as e:
				results.append(("refused", type(e).__name__))
				frappe.db.rollback()
			finally:
				frappe.destroy()

		try:
			with patch.object(ms, "_member_rows", side_effect=slow_rows):
				threads = [threading.Thread(target=add, args=(c,)) for c in people[1:]]
				for t in threads:
					t.start()
				for t in threads:
					t.join(timeout=120)
			self.assertEqual(len(results), 2, results)
			self.assertEqual([r[0] for r in results].count("ok"), 1, results)
			frappe.db.rollback()
			self.assertEqual(len(frappe.get_doc(ms.DOCTYPE, membership).members), 1)
		finally:
			frappe.db.rollback()
			for doctype, name in made:
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
			frappe.db.commit()
