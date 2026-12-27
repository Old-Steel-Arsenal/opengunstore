"""Membership terms kept apart from billing periods (ffl_core/membership.py): period lengths,
terms counted from the start day, a year's commitment billed monthly, a term paid at once, and
how cancelling and renewing behave around the term end.

The term/period arithmetic is checked over random combinations (seeded) for gaps and overlaps;
the ledger test runs ERPNext's own deferred processing. Only the clock (``membership.nowdate``) is
stubbed.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, getdate

from ffl_core import membership as ms
from ffl_core.tests.test_membership import AS, COMPANY, _Base, _pay, _plan, _sell
from ffl_core.tests.test_membership_renewal import _on

# (billing period, term months) a store can set: Monthly any term, Yearly whole years, Whole term.
COMBOS = [(ms.MONTHLY, 0), (ms.MONTHLY, 1), (ms.MONTHLY, 6), (ms.MONTHLY, 12), (ms.MONTHLY, 24),
	(ms.YEARLY, 0), (ms.YEARLY, 12), (ms.YEARLY, 36), (ms.WHOLE_TERM, 12), (ms.WHOLE_TERM, 24), (ms.WHOLE_TERM, 36)]


def _p(period, term=0):
	return frappe._dict(billing_period=period, term_months=term)


class Arithmetic(FrappeTestCase):
	def test_period_months_and_commitment(self):
		self.assertEqual([ms.period_months(_p(*c)) for c in COMBOS], [1, 1, 1, 1, 1, 12, 12, 12, 12, 24, 36])
		self.assertEqual(ms.period_months(ms.YEARLY), 12)           # a bare billing period still works
		with self.assertRaises(ValueError):                          # its length is on the plan, not in the name
			ms.period_months(ms.WHOLE_TERM)
		self.assertEqual([c for c in COMBOS if ms.is_committed(_p(*c))],
			[(ms.MONTHLY, 6), (ms.MONTHLY, 12), (ms.MONTHLY, 24), (ms.YEARLY, 36)])

	def test_whole_term_period_and_term_window(self):
		plan = _p(ms.WHOLE_TERM, 36)
		self.assertEqual(ms.period_end("2026-11-15", plan), date(2029, 11, 14))
		doc = frappe._dict(start_date=date(2027, 1, 31), current_period_start=date(2027, 12, 31))
		self.assertEqual(ms.term_window(doc, _p(ms.MONTHLY, 12)), (date(2027, 1, 31), date(2028, 1, 30)))
		doc.current_period_start = date(2028, 2, 29)
		self.assertEqual(ms.term_window(doc, _p(ms.MONTHLY, 12)), (date(2028, 1, 31), date(2029, 1, 30)))
		self.assertEqual(ms.term_window(doc, _p(ms.MONTHLY, 0)), (None, None))

	def test_periods_tile_terms_without_gaps_or_overlaps(self):
		"""Random starts (month ends and Feb 29 included) over every combination: each period starts the
		day after the last, every period lies inside one term, terms follow each other day by day,
		and a term holds exactly term / period billing periods."""
		rng = random.Random(20261217)
		starts = [date(2028, 2, 29), date(2027, 1, 31), date(2027, 3, 31)] + [
			date(2026, 1, 1) + timedelta(days=rng.randrange(0, 3 * 366)) for _i in range(40)]
		for start in starts:
			for period, term in COMBOS:
				plan = _p(period, term)
				doc = frappe._dict(start_date=start, current_period_start=start,
					current_period_end=ms.period_end(start, plan))
				per_term: dict = {}
				prev_term = None
				for _i in range(30):
					s, e = getdate(doc.current_period_start), getdate(doc.current_period_end)
					self.assertLessEqual(s, e, (start, period, term))
					if term:
						t0, t1 = ms.term_window(doc, plan)
						self.assertTrue(t0 <= s and e <= t1, (start, period, term, s, e, t0, t1))
						if prev_term and prev_term != (t0, t1):
							self.assertEqual(t0, add_days(prev_term[1], 1), (start, period, term))
						prev_term = (t0, t1)
						per_term[t0] = per_term.get(t0, 0) + 1
					nxt = ms.renewal_period(doc, plan)
					self.assertEqual(nxt[0], add_days(e, 1), (start, period, term))
					doc.current_period_start, doc.current_period_end = nxt
				if term:
					full = list(per_term.values())[:-1]         # the last term may be cut short by the loop
					self.assertTrue(all(n == term // ms.period_months(plan) for n in full), (start, period, term, per_term))


class PlanTerms(_Base):
	def test_term_validation(self):
		with self.assertRaises(frappe.ValidationError):
			_plan(period=ms.WHOLE_TERM, price=1500, fee=0)              # Whole term needs the term
		with self.assertRaises(frappe.ValidationError):
			_plan(period=ms.YEARLY, price=650, fee=0, term_months=18)    # not whole years
		plan = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)
		self.assertEqual(frappe.db.get_value("Item", plan.item, "no_of_months"), 36)
		_m, si = _sell(self.customer, plan.name)
		_pay(si)
		plan.reload()
		plan.term_months = 24
		with self.assertRaises(frappe.ValidationError):
			plan.save(ignore_permissions=True)                          # has members: the term stays

	def test_whole_term_invoice_covers_the_term(self):
		plan = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)
		m, si = _sell(self.customer, plan.name)
		row = frappe.get_doc("Sales Invoice", si).items[0]
		self.assertEqual((getdate(row.service_start_date), getdate(row.service_end_date), flt(row.rate)),
			(date(2026, 11, 15), date(2029, 11, 14), 1500))
		_pay(si)
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((getdate(doc.term_start), getdate(doc.term_end), getdate(doc.current_period_end)),
			(date(2026, 11, 15), date(2029, 11, 14), date(2029, 11, 14)))

	def test_whole_term_renews_for_another_whole_term(self):
		plan = _plan(period=ms.WHOLE_TERM, price=1000, fee=0, term_months=36)
		m, si = _sell(self.customer, plan.name)
		_pay(si)
		with _on("2029-11-15"):
			inv = ms.invoice_renewal(m)
		(line,) = frappe.get_doc("Sales Invoice", inv["sales_invoice"]).items
		self.assertEqual((getdate(line.service_start_date), getdate(line.service_end_date), flt(line.rate)),
			(date(2029, 11, 15), date(2032, 11, 14), 1000))
		_pay(inv["sales_invoice"])
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((getdate(doc.current_period_end), getdate(doc.term_start), getdate(doc.term_end)),
			(date(2032, 11, 14), date(2029, 11, 15), date(2032, 11, 14)))
		with _on("2029-12-15"), self.assertRaises(frappe.ValidationError):
			ms.invoice_renewal(m)                                       # nothing is due next month

	def test_whole_term_rejoin_after_a_suspension_is_a_whole_term(self):
		plan = _plan(period=ms.WHOLE_TERM, price=1000, fee=0, term_months=36)
		m, si = _sell(self.customer, plan.name)
		_pay(si)
		frappe.db.set_value(ms.DOCTYPE, m, "status", ms.SUSPENDED)
		with _on("2030-02-10"):
			inv = ms.invoice_renewal(m)
		(line,) = frappe.get_doc("Sales Invoice", inv["sales_invoice"]).items
		self.assertEqual((getdate(line.service_start_date), getdate(line.service_end_date)),
			(date(2030, 2, 10), date(2033, 2, 9)))

	def test_whole_term_deferred_balance_is_the_days_left(self):
		"""Deferred balance after November = paid x days left / days in the term (day by day)."""
		self.set_single(AS, "book_deferred_entries_based_on", "Days")
		self.set_single(AS, "book_deferred_entries_via_journal_entry", 0)
		plan = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)
		_m, si = _sell(self.customer, plan.name)
		frappe.get_doc({"doctype": "Process Deferred Accounting", "company": COMPANY, "type": "Income",
			"account": self.deferred, "posting_date": "2026-11-30", "start_date": "2026-11-01",
			"end_date": "2026-11-30"}).insert(ignore_permissions=True).submit()
		total = (date(2029, 11, 14) - date(2026, 11, 15)).days + 1
		left = (date(2029, 11, 14) - date(2026, 11, 30)).days
		balance = flt(frappe.db.sql("""select sum(credit) - sum(debit) from `tabGL Entry` where account=%s
			and is_cancelled=0 and voucher_no=%s""", (self.deferred, si))[0][0])
		self.assertAlmostEqual(balance, flt(1500 * left / total, 2), delta=0.02)


class Committed(_Base):
	"""A year's membership billed monthly: 12 charges, auto-renew required, a manager ends it."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.year_monthly = _plan(period=ms.MONTHLY, price=55, fee=0, term_months=12)
		cls.yearly_reminded = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("terms_test")
		self.addCleanup(frappe.db.rollback, save_point="terms_test")

	def _active(self, plan=None):
		with _on("2026-11-15"):
			m = ms.start_membership(self.customer, (plan or self.year_monthly).name)["name"]
			si = ms.invoice_membership(m)["sales_invoice"]
		_pay(si)
		return m

	def _to_last_period(self, m):
		frappe.db.set_value(ms.DOCTYPE, m, {"current_period_start": "2027-10-15", "current_period_end": "2027-11-14"})

	def test_sold_with_auto_renew_which_stays_on_without_a_card(self):
		with _on("2026-11-15"), self.assertRaises(frappe.ValidationError):
			ms.start_membership(self.customer, self.year_monthly.name, auto_renew=0)
		m = self._active()
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, doc.auto_renew, getdate(doc.term_start), getdate(doc.term_end)),
			(ms.ACTIVE, 1, date(2026, 11, 15), date(2027, 11, 14)))
		self.assertIn("next charge cannot go through", doc.last_charge_status)
		with _on("2026-12-01"):
			row = next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)
		self.assertEqual((row["committed"], row["next_charge_date"], row["needs_card"]), (True, date(2026, 12, 15), True))
		self.assertTrue(next(p for p in ms.page_overview()["plans"] if p.name == self.year_monthly.name).committed)
		with _on("2026-12-15"):
			self.assertEqual(ms.renew_memberships().get(ms.NO_CARD), 1)   # charged as agreed: no card shows it

	def test_auto_renew_cannot_be_turned_off_mid_term(self):
		m = self._active()
		with _on("2026-12-01"), self.assertRaises(frappe.ValidationError):
			ms.set_auto_renew(m, 0)
		self._to_last_period(m)
		with _on("2027-11-01"):
			self.assertEqual(ms.set_auto_renew(m, 0)["auto_renew"], 0)    # last period: no new term

	def test_cancel_runs_to_the_term_end_then_closes(self):
		m = self._active()
		with _on("2026-12-01"):
			row = ms.cancel_membership(m, "moving")
		self.assertEqual((row["status"], row["auto_renew"], row["cancel_at_term_end"], row["cancel_at_period_end"]),
			(ms.ACTIVE, 1, 1, 0))
		with _on("2026-12-15"):
			self.assertEqual(ms.renew_memberships().get(ms.NO_CARD), 1)   # still billed inside the term
		frappe.db.set_value(ms.DOCTYPE, m, {"status": ms.ACTIVE, "grace_until": None})
		self._to_last_period(m)
		with _on("2027-11-01"):
			(listed,) = ms.page_members(plan=self.year_monthly.name, search=self.customer)["rows"]
		self.assertEqual((listed["ends_on"], listed["next_charge_date"]), (date(2027, 11, 14), None))
		with _on("2027-11-15"):
			self.assertEqual(ms.renew_memberships().get(ms.SKIPPED), 1)   # no next term
			self.assertNotIn(m, [r["membership"] for r in ms.needs_attention()["rows"]])
			ms.close_ended_memberships()
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.CANCELLED)

	def _suspended_after_cancel(self, plan=None):
		"""Cancelled at the term end (2027-11-14) in March, then suspended in June."""
		m = self._active(plan)
		with _on("2027-03-01"):
			ms.cancel_membership(m, "moving", when=ms.END_AT_TERM)
		frappe.db.set_value(ms.DOCTYPE, m, {"status": ms.SUSPENDED, "current_period_start": "2027-05-15",
			"current_period_end": "2027-06-14"})
		return m

	def _take_payment(self, m, day):
		with _on(day):
			si = ms.invoice_renewal(m)["sales_invoice"]
			_pay(si)
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, getdate(doc.term_start), getdate(doc.term_end), doc.cancel_at_term_end),
			(ms.ACTIVE, date(2026, 11, 15), date(2027, 11, 14), 1), day)
		return getdate(doc.current_period_start), getdate(doc.current_period_end)

	def test_paying_after_a_suspension_keeps_the_agreed_end(self):
		m = self._suspended_after_cancel()
		self.assertEqual([self._take_payment(m, day) for day in ("2027-08-10", "2027-09-10", "2027-10-10")],
			[(date(2027, 8, 10), date(2027, 9, 9)), (date(2027, 9, 10), date(2027, 10, 9)),
				(date(2027, 10, 10), date(2027, 11, 9))])
		with _on("2027-11-01"):
			row = next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)
			(listed,) = ms.page_members(plan=self.year_monthly.name, search=self.customer)["rows"]
		self.assertEqual((row["next_charge_date"], listed["next_charge_date"]), (None, None))
		with _on("2027-11-10"):                               # the next period would run past the agreed end
			self.assertEqual(ms.renew_memberships().get(ms.SKIPPED), 1)
			self.assertNotIn(m, [r["membership"] for r in ms.needs_attention()["rows"]])
			with self.assertRaises(frappe.ValidationError):
				ms.invoice_renewal(m)
			ms.close_ended_memberships()
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.CANCELLED)

	def test_no_rejoin_when_no_whole_period_is_left(self):
		m = self._suspended_after_cancel()
		with _on("2027-10-20"), self.assertRaisesRegex(frappe.ValidationError, "full billing period"):
			ms.invoice_renewal(m)
		self.assertEqual(len(frappe.get_doc(ms.DOCTYPE, m).invoices), 1)

	def test_a_cancelled_member_who_rejoins_pays_no_new_term_fee(self):
		plan = _plan(period=ms.MONTHLY, price=55, term_months=12, fees=[{"charge": ms.EVERY_TERM, "amount": 40}])
		for cancelled, lines in ((1, 1), (0, 2)):
			m = self._suspended_after_cancel(plan)
			frappe.db.set_value(ms.DOCTYPE, m, "cancel_at_term_end", cancelled)
			with _on("2027-08-10"):
				si = ms.invoice_renewal(m)["sales_invoice"]
			self.assertEqual(len(frappe.get_doc("Sales Invoice", si).items), lines)
			self.customer = _customer_name()

	def test_manager_can_end_early_at_the_paid_period_end(self):
		m = self._active()
		with _on("2026-12-01"):
			row = ms.cancel_membership(m, "hardship", when=ms.END_AT_PERIOD)
		self.assertEqual((row["auto_renew"], row["cancel_at_period_end"], row["cancel_at_term_end"]), (0, 1, 0))
		with _on("2026-12-15"):
			ms.close_ended_memberships()
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.CANCELLED)

	def test_paying_the_first_period_of_the_next_term_moves_the_term(self):
		m = self._active()
		self._to_last_period(m)
		with _on("2027-11-15"):
			inv = ms.invoice_renewal(m)
		self.assertEqual(inv["auto_renew"], 1)                # no card yet: the counter saves one with this payment
		_pay(inv["sales_invoice"])
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((getdate(doc.current_period_start), getdate(doc.term_start), getdate(doc.term_end)),
			(date(2027, 11, 15), date(2027, 11, 15), date(2028, 11, 14)))

	def test_reminders_before_a_new_term_and_for_whole_term(self):
		frappe.db.set_value("Customer", self.customer, "email_id", "term-reminder@example.com")
		monthly = self._active()
		whole = self._active(self.yearly_reminded)
		frappe.db.set_value(ms.DOCTYPE, whole, "auto_renew", 1)
		with patch("ffl_core.membership.frappe.sendmail") as sendmail:
			with _on("2026-12-10"):
				self.assertEqual(ms.send_renewal_reminders(), 0)         # a monthly charge inside the term
			self._to_last_period(monthly)
			with _on("2027-11-10"):
				self.assertEqual(ms.send_renewal_reminders(), 1)         # the charge that starts a new term
			with _on("2029-11-10"):
				self.assertEqual(ms.send_renewal_reminders(), 1)
		self.assertEqual([c.kwargs["reference_name"] for c in sendmail.call_args_list], [monthly, whole])


class TermPerSale(_Base):
	"""The counter can set a membership's own term when selling it; the plan's term is the default."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("term_per_sale_test")
		self.addCleanup(frappe.db.rollback, save_point="term_per_sale_test")

	def _sell_term(self, plan, term=None):
		with _on("2026-11-15"):
			m = ms.start_membership(self.customer, plan.name, term_months=term)["name"]
			si = ms.invoice_membership(m)["sales_invoice"]
		_pay(si)
		return frappe.get_doc(ms.DOCTYPE, m)

	def test_a_plan_without_a_term_sold_for_18_months(self):
		plan = _plan(period=ms.MONTHLY, price=55, fee=0)
		doc = self._sell_term(plan, 18)
		self.assertEqual((doc.term_months, doc.auto_renew, getdate(doc.term_end)), (18, 1, date(2028, 5, 14)))
		with _on("2026-12-01"), self.assertRaises(frappe.ValidationError):
			ms.set_auto_renew(doc.name, 0)                          # committed for its own term

	def test_the_plans_term_is_the_default_and_a_later_plan_change_moves_nothing(self):
		plan = _plan(period=ms.MONTHLY, price=55, fee=0, term_months=12)
		doc = self._sell_term(plan)
		self.assertEqual((doc.term_months, getdate(doc.term_end)), (12, date(2027, 11, 14)))
		frappe.db.set_value(ms.PLAN, plan.name, "term_months", 24)   # behind the plan's own lock
		with _on("2027-11-15"):
			frappe.db.set_value(ms.DOCTYPE, doc.name, {"current_period_start": "2027-10-15",
				"current_period_end": "2027-11-14"})
			inv = ms.invoice_renewal(doc.name)
		_pay(inv["sales_invoice"])
		doc.reload()
		self.assertEqual((getdate(doc.term_start), getdate(doc.term_end)), (date(2027, 11, 15), date(2028, 11, 14)))

	def test_shorter_term_and_the_refusals(self):
		plan = _plan(period=ms.MONTHLY, price=55, fee=0, term_months=12)
		self.assertEqual(self._sell_term(plan, 0).auto_renew, 0)      # no term: not committed
		with _on("2026-11-15"):
			with self.assertRaises(frappe.ValidationError):
				ms.start_membership(_customer_name(), _plan(period=ms.YEARLY, price=650, fee=0).name, term_months=18)
			whole = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)
			with self.assertRaises(frappe.ValidationError):
				ms.start_membership(_customer_name(), whole.name, term_months=24)
			self.assertEqual(ms.start_membership(_customer_name(), whole.name, term_months=36)["term_months"], 36)


def _customer_name() -> str:
	from ffl_core.tests.test_customer_profile import _customer

	return _customer().name


class CpaRulings(_Base):
	"""cpa 2026-12-17: a commitment's sign-up fee is earned over the term; ending today decides the
	refund at once, as a credit note dated that day."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("cpa_rulings_test")
		self.addCleanup(frappe.db.rollback, save_point="cpa_rulings_test")

	def test_a_commitments_sign_up_fee_runs_over_the_term(self):
		plan = _plan(period=ms.MONTHLY, price=55, fee=100, term_months=12)
		_m, si = _sell(self.customer, plan.name, auto_renew=1)
		dates = {r.item_code: (getdate(r.service_start_date), getdate(r.service_end_date))
			for r in frappe.get_doc("Sales Invoice", si).items}
		self.assertEqual(dates[plan.item], (date(2026, 11, 15), date(2026, 12, 14)))
		self.assertEqual(dates[plan.fees[0].item], (date(2026, 11, 15), date(2027, 11, 14)))
		uncommitted = _plan(period=ms.MONTHLY, price=55, fee=100)
		_m, si = _sell(_customer_name(), uncommitted.name)
		self.assertEqual({getdate(r.service_end_date) for r in frappe.get_doc("Sales Invoice", si).items},
			{date(2026, 12, 14)})

	def test_ending_today_needs_the_refund_and_books_it_that_day(self):
		plan = _plan(period=ms.WHOLE_TERM, price=1500, fee=0, term_months=36)
		m, si = _sell(self.customer, plan.name)
		_pay(si)
		with _on("2027-03-10"):
			with self.assertRaises(frappe.ValidationError):
				ms.cancel_membership(m, "moving", when=ms.END_NOW)
			with self.assertRaises(frappe.ValidationError):
				ms.cancel_membership(m, "moving", when=ms.END_NOW, refund_amount=2000)
			row = ms.cancel_membership(m, "moving", when=ms.END_NOW, refund_amount=1000)
		self.assertEqual(row["status"], ms.CANCELLED)
		note = frappe.get_all("Sales Invoice", filters={"return_against": si, "docstatus": 1},
			fields=["name", "posting_date", "grand_total"])
		self.assertEqual(len(note), 1)
		self.assertEqual((getdate(note[0].posting_date), flt(note[0].grand_total)), (date(2027, 3, 10), -1000))
		self.assertEqual(getdate(frappe.get_doc("Sales Invoice", si).items[0].service_stop_date), date(2027, 3, 10))
		self.assertIn(note[0].name, frappe.db.get_value(ms.DOCTYPE, m, "cancel_reason"))

	def test_after_the_paid_month_only_a_fee_still_running_can_be_refunded(self):
		"""Suspended in January, the month paid in November long over: a sign-up fee earned over the term
		is still running, dues alone are not. Both lists the Cancel dialog opens from say which."""
		for fee in (100, 0):
			m, si = _sell(self.customer, _plan(period=ms.MONTHLY, price=55, fee=fee, term_months=12).name, auto_renew=1)
			_pay(si)
			frappe.db.set_value(ms.DOCTYPE, m, "status", ms.SUSPENDED)
			with _on("2027-01-10"):
				row = next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)
				listed = next(r for r in ms.needs_attention()["rows"] if r["membership"] == m)
				self.assertEqual((row["can_refund"], listed["can_refund"]), (bool(fee), bool(fee)))
				if not fee:
					with self.assertRaisesRegex(frappe.ValidationError, "no paid invoice running"):
						ms.cancel_membership(m, "moving", end_now=1, refund_amount=20)
				ended = ms.cancel_membership(m, "moving", end_now=1, refund_amount=20 if fee else 0)
			self.assertEqual((ended["status"], ended["can_refund"]), (ms.CANCELLED, False))
			self.assertEqual(bool(frappe.db.exists("Sales Invoice", {"return_against": si, "docstatus": 1})), bool(fee))
			self.customer = _customer_name()

	def test_ending_today_with_nothing_refunded(self):
		m, si = _sell(self.customer, self.plan.name)
		_pay(si)
		with _on("2026-11-20"):
			ms.cancel_membership(m, "fraud", end_now=1, refund_amount=0)
		self.assertFalse(frappe.db.exists("Sales Invoice", {"return_against": si, "docstatus": 1}))
