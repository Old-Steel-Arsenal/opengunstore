"""Member benefits counted per week, month or membership period, and guest passes
(ffl_core/membership_benefits.py: ``uses_period``, ``for_guests``).

Site tests on the same fixtures as test_member_benefits. A period's uses are read on other days with
``member_price(on_date=...)`` / ``used_on(day)`` instead of backdating tickets, so every case runs
the same on any day of the month.
"""
from __future__ import annotations

from datetime import date

import frappe
from frappe.utils import add_days, add_months, flt, get_first_day, get_last_day, getdate, nowdate

from ffl_core import membership_benefits as mb
from ffl_core.api import pos_ticket
from ffl_core.setup.member_benefits import BENEFICIARY_FIELD, BENEFIT_FIELD, GUEST_FIELD
from ffl_core.tests import test_gunsmith_work_order as gw
from ffl_core.tests import test_member_benefits as tmb
from ffl_core.tests.test_member_benefits import (COMPANY, GROUP, SUB_GROUP, _Base, _benefit, _item, _line, _member,
	_plan, _ticket)


def tearDownModule():
	frappe.clear_messages()


class Windows(_Base):
	"""usage_window: the days a use on *day* is counted with."""

	def test_day_week_month(self):
		sunday, monday = date(2026, 12, 20), date(2026, 12, 14)
		self.assertEqual(mb.usage_window(mb.DAY, sunday), (sunday, sunday))
		self.assertEqual(mb.usage_window(None, sunday), (sunday, sunday), "blank is Day (rows saved before periods)")
		self.assertEqual(mb.usage_window(mb.WEEK, sunday), (monday, sunday))
		self.assertEqual(mb.usage_window(mb.WEEK, monday), (monday, sunday))
		self.assertEqual(mb.usage_window(mb.WEEK, date(2027, 1, 1)), (date(2026, 12, 28), date(2027, 1, 3)),
			"a week across the new year")
		self.assertEqual(mb.usage_window(mb.MONTH, date(2028, 2, 29)), (date(2028, 2, 1), date(2028, 2, 29)))
		self.assertEqual(mb.usage_window(mb.MONTH, date(2027, 1, 31)), (date(2027, 1, 1), date(2027, 1, 31)))

	def test_membership_period(self):
		m = frappe._dict(start_date=date(2026, 1, 10), current_period_start=date(2026, 12, 10),
			current_period_end=date(2027, 1, 9))
		self.assertEqual(mb.usage_window(mb.TERM, date(2026, 12, 31), m), (date(2026, 12, 10), date(2027, 1, 9)))
		self.assertEqual(mb.usage_window(mb.TERM, date(2027, 1, 15), m), (date(2026, 12, 10), date(2027, 1, 15)),
			"in its grace, Past Due still counts the period it has not renewed")
		self.assertEqual(mb.usage_window(mb.TERM, date(2026, 12, 31)), (date(2026, 12, 31), date(2026, 12, 31)),
			"no membership: the day only")


class PeriodUses(_Base):

	def setUp(self):
		super().setUp()
		self.cust = gw._customer().name
		self.item = _item("PER", 30)
		self.today = getdate(nowdate())

	def _plan_with(self, period, uses=1):
		plan = _plan(_benefit(mb.ON_ITEM, self.item, mb.PERCENT, 50, uses=uses, period=period, label="Half"))
		membership = _member(self.cust, plan)
		return plan, plan.benefits[0].name, membership

	def test_a_month(self):
		_plan_, benefit, _m = self._plan_with(mb.MONTH)
		self.assertEqual(flt(_ticket(self.cust, (self.item, 1)).items[0].rate), 15)
		frappe.clear_messages()
		self.assertEqual(_line(_ticket(self.cust, (self.item, 1)).items[0]), (30, 30, 0, 0, None))
		self.assertTrue(any("no uses left this month" in str(m) for m in frappe.message_log), frappe.message_log)
		last, first_next = getdate(get_last_day(self.today)), getdate(get_first_day(add_months(self.today, 1)))
		self.assertEqual(mb.member_price(self.cust, self.item, on_date=last)["rate"], 30, "the month's last day")
		self.assertEqual(mb.member_price(self.cust, self.item, on_date=first_next)["rate"], 15, "a new month")
		usage = mb.benefit_usage(self.cust, benefit)
		self.assertEqual((usage["period"], usage["from"], usage["to"], usage["used"], usage["left"]),
			(mb.MONTH, str(getdate(get_first_day(self.today))), str(last), 1, 0))

	def test_a_week(self):
		_plan_, benefit, _m = self._plan_with(mb.WEEK)
		_ticket(self.cust, (self.item, 1))
		sunday = add_days(self.today, 6 - self.today.weekday())
		self.assertEqual(mb.used_on(benefit, self.cust, sunday), 1)
		self.assertEqual(mb.used_on(benefit, self.cust, add_days(sunday, 1)), 0, "next Monday")
		self.assertIn("no uses left this week", mb.member_price(self.cust, self.item)["notice"])

	def test_a_day_is_still_the_default(self):
		_plan_, benefit, _m = self._plan_with(None)
		self.assertEqual(frappe.db.get_value(mb.BENEFIT, benefit, "uses_period"), mb.DAY)
		_ticket(self.cust, (self.item, 1))
		self.assertEqual(mb.used_on(benefit, self.cust, add_days(self.today, 1)), 0)
		self.assertIn("no uses left today", mb.member_price(self.cust, self.item)["notice"])

	def test_the_membership_period(self):
		_plan_, benefit, membership = self._plan_with(mb.TERM)
		_ticket(self.cust, (self.item, 1))
		later = add_days(self.today, 300)
		self.assertEqual(mb.member_price(self.cust, self.item, on_date=later)["rate"], 30, "same paid period")
		self.assertIn("no uses left this membership period", mb.member_price(self.cust, self.item)["notice"])
		# Renewed: the next period starts tomorrow and counts from nothing.
		frappe.db.set_value("Membership", membership, {"current_period_start": add_days(self.today, 1),
			"current_period_end": add_days(self.today, 366)})
		self.assertEqual(mb.member_price(self.cust, self.item, on_date=add_days(self.today, 2))["rate"], 15)

	def test_a_full_return_gives_the_months_use_back(self):
		from erpnext.accounts.doctype.pos_invoice.pos_invoice import make_sales_return

		_plan_, benefit, _m = self._plan_with(mb.MONTH)
		sale = _ticket(self.cust, (self.item, 1), submit=True)
		self.assertEqual(mb.used_on(benefit, self.cust, getdate(get_last_day(self.today))), 1)
		# The module, not the class: a TestCase imported here would run its tests a second time.
		tmb.DailyUses._return(make_sales_return(sale.name))
		self.assertEqual(mb.used_on(benefit, self.cust, getdate(get_last_day(self.today))), 0)

	def test_plan_card_badge_and_bad_period(self):
		plan, _benefit_, _m = self._plan_with(mb.MONTH, uses=2)
		self.assertEqual(mb.summarize_benefits(plan.name), [f"{self.item}: 50% off · 2 a month"])
		_ticket(self.cust, (self.item, 1))
		badge = mb.membership_badge(self.cust)
		self.assertIn("Half 1/2 this month", badge["text"])
		self.assertEqual(badge["memberships"][0]["uses"][0]["period"], mb.MONTH)
		with self.assertRaisesRegex(frappe.ValidationError, "Day, Week, Month or Membership period"):
			_plan(_benefit(mb.ON_ITEM, self.item, mb.PERCENT, 10, uses=1, period="Fortnight"))


class GuestPasses(_Base):
	"""A plan with 2 free lane hours a month for the member and 2 guest passes a month (free lane hours
	for the member's guests). The lane is a service the store does not tax."""

	def setUp(self):
		super().setUp()
		self.host = gw._customer().name
		self.guest = gw._customer().name
		self.lane = _item("GLANE", 25, group=SUB_GROUP, exempt=self.exempt)
		self.plan = _plan(_benefit(mb.ON_ITEM, self.lane, mb.FIXED, 0, uses=2, period=mb.MONTH, label="Range"),
			_benefit(mb.ON_ITEM, self.lane, mb.FIXED, 0, uses=2, period=mb.MONTH, label="Guest pass", guests=1))
		self.own, self.passes = (b.name for b in self.plan.benefits)
		self.membership = _member(self.host, self.plan)

	def _guest_line(self, guest=None, **extra):
		return {"item_code": self.lane, "qty": 1, "benefit_customer": self.host, "benefit_guest": guest or self.guest,
			**extra}

	def test_member_price_keeps_the_two_apart(self):
		own = mb.member_price(self.host, self.lane)
		self.assertEqual((own["rate"], own["benefit"], own["reason"]), (0, self.own, "Range"))
		guest = mb.member_price(self.host, self.lane, for_guest=True)
		self.assertEqual((guest["rate"], guest["benefit"], guest["reason"]), (0, self.passes, "Guest pass"))
		self.assertEqual(mb.member_price(self.guest, self.lane)["rate"], 25, "the guest is not a member")

	def test_a_guest_line_uses_the_members_pass_and_the_member_line_their_own(self):
		out = pos_ticket.build_ticket(self.host, [{"item_code": self.lane, "qty": 1}, self._guest_line()],
			company=COMPANY)
		inv = frappe.get_doc("POS Invoice", out["pos_invoice"])
		mine, theirs = inv.items
		self.assertEqual((flt(mine.rate), mine.get(BENEFIT_FIELD), mine.get(GUEST_FIELD)), (0, self.own, None))
		self.assertEqual((flt(theirs.rate), theirs.get(BENEFIT_FIELD), theirs.get(BENEFICIARY_FIELD),
			theirs.get(GUEST_FIELD)), (0, self.passes, self.host, self.guest))
		self.assertEqual(mb.benefit_usage(self.host, self.passes)["used"], 1, "counted for the member")
		self.assertEqual(mb.benefit_usage(self.host, self.own)["used"], 1)
		self.assertEqual(mb.benefit_usage(self.guest, self.passes)["used"], 0)
		inv.save()   # the register's next save keeps the guest
		row = frappe.get_doc("POS Invoice", inv.name).items[1]
		self.assertEqual((row.get(GUEST_FIELD), row.get(BENEFIT_FIELD)), (self.guest, self.passes))

	def test_a_guest_paying_their_own_ticket(self):
		out = pos_ticket.build_ticket(self.guest, [self._guest_line()], company=COMPANY)
		row = frappe.get_doc("POS Invoice", out["pos_invoice"]).items[0]
		self.assertEqual((flt(row.rate), row.get(BENEFICIARY_FIELD), row.get(GUEST_FIELD)), (0, self.host, self.guest))

	def test_the_passes_run_out_for_the_month(self):
		third = gw._customer().name
		pos_ticket.build_ticket(self.host, [self._guest_line(), self._guest_line(third)], company=COMPANY)
		frappe.clear_messages()
		out = pos_ticket.build_ticket(self.host, [self._guest_line(gw._customer().name)], company=COMPANY)
		row = frappe.get_doc("POS Invoice", out["pos_invoice"]).items[0]
		self.assertEqual((flt(row.rate), row.get(BENEFIT_FIELD)), (25, None))
		self.assertTrue(any("Guest pass: no uses left this month" in str(m) for m in frappe.message_log),
			frappe.message_log)
		self.assertEqual(mb.member_price(self.host, self.lane)["rate"], 0, "the member's own hours are untouched")
		self.assertIn("Guest pass 2/2 this month", mb.membership_badge(self.host)["text"])

	def test_only_code_in_this_process_names_a_guest(self):
		out = pos_ticket.open_ticket(self.host, frappe.as_json([{"item_code": self.lane, "qty": 1,
			"benefit_guest": self.guest}]), company=COMPANY)
		row = frappe.get_doc("POS Invoice", out["pos_invoice"]).items[0]
		self.assertEqual((row.get(GUEST_FIELD), row.get(BENEFIT_FIELD)), (None, self.own), "a request's guest is ignored")
		# A screen naming a guest on a register line: dropped, and the line is the member's own.
		inv = frappe.get_doc({"doctype": "POS Invoice", "company": COMPANY, "pos_profile": gw.PROFILE,
			"customer": self.host, "items": [{"item_code": self.lane, "qty": 1, GUEST_FIELD: self.guest}]})
		inv.set_missing_values()
		inv.flags.ignore_permissions = True
		inv.insert()
		row = frappe.get_doc("POS Invoice", inv.name).items[0]
		self.assertEqual((row.get(GUEST_FIELD), row.get(BENEFIT_FIELD)), (None, self.own))

	def test_a_member_is_not_their_own_guest(self):
		with self.assertRaisesRegex(frappe.ValidationError, "not their own guest"):
			pos_ticket.build_ticket(self.host, [self._guest_line(self.host)], company=COMPANY)

	def test_plan_card_and_line_label(self):
		self.assertEqual(mb.summarize_benefits(self.plan.name), [f"{self.lane}: $ 0.00 · 2 a month",
			f"{self.lane}: $ 0.00 · 2 a month · for guests"])
		unlabelled = _plan(_benefit(mb.ON_GROUP, GROUP, mb.PERCENT, 50, guests=1))
		self.assertEqual(mb.benefit_label(frappe._dict(unlabelled.benefits[0].as_dict()), "Gold"),
			"Member 50%, guest (Gold)")
