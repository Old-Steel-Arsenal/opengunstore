"""Memberships (ffl_core/membership.py): plans, sign-up invoices, deferred revenue, activation on
payment, cancel, the register guard and the account setup.

Site tests on the bootstrap company ("FFL Test") against the real doctypes and ERPNext's own
deferred revenue processing; nothing is stubbed but the clock (``membership.nowdate``).
"""
from __future__ import annotations

import random
from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from ffl_core import membership as ms
from ffl_core.api import manual_order
from ffl_core.setup import membership as setup
from ffl_core.setup.customer_profile import RELATIONSHIPS
from ffl_core.tests.settings_sandbox import SettingsSandbox
from ffl_core.tests.test_customer_profile import _customer, _uniq, _user

COMPANY = "FFL Test"
AS = setup.ACCOUNTS_SETTINGS


def _item(prefix: str, group: str = "Service") -> str:
	code = f"MEM-{prefix}-{frappe.generate_hash(length=6)}".upper()
	frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": group,
		"stock_uom": "Nos", "is_stock_item": 0, "is_sales_item": 1, "is_purchase_item": 0,
		"include_item_in_manufacturing": 0}).insert(ignore_permissions=True)
	return code


def _plan(period=ms.MONTHLY, price=30, fee=100, registration_item=None, fees=None, **kw) -> frappe._dict:
	"""A plan; *fee* > 0 gives it a Sign-up only fee (the old registration fee), *fees* any rows."""
	if fees is None:
		fees = [{"label": "Registration fee", "charge": ms.SIGN_UP, "amount": fee,
			"item": registration_item or _item("REG")}] if fee else []
	doc = frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Plan"), "active": 1, "billing_period": period,
		"price": price, "item": _item("DUES"), "fees": fees, "auto_renew_default": 0, **kw})
	doc.insert(ignore_permissions=True)
	return doc


def _reg(plan) -> str | None:
	"""The item of *plan*'s Sign-up only fee."""
	return next((f.item for f in plan.get("fees") or [] if f.charge == ms.SIGN_UP), None)


def _sell(customer, plan, start="2026-11-15", auto_renew=0) -> tuple[str, str]:
	"""Start + invoice a membership on *start*; returns (membership, sales invoice)."""
	with patch("ffl_core.membership.nowdate", return_value=start):
		m = ms.start_membership(customer, plan, auto_renew=auto_renew)["name"]
		si = ms.invoice_membership(m)["sales_invoice"]
	return m, si


def _pay(si, amount=None) -> None:
	owed = flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount"))
	manual_order.record_payment(si, "Cash", amount=owed if amount is None else amount)


def _gl(voucher, account) -> tuple[float, float]:
	row = frappe.db.sql("""select sum(debit), sum(credit) from `tabGL Entry` where voucher_no=%s and account=%s
		and is_cancelled=0""", (voucher, account))[0]
	return flt(row[0]), flt(row[1])


class _Base(SettingsSandbox, FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		setup.ensure()
		cls.deferred, cls.income = setup.accounts(COMPANY)
		cls.plan = _plan()

	def setUp(self):
		frappe.set_user("Administrator")
		self.customer = _customer().name


class Periods(FrappeTestCase):
	def test_monthly_and_yearly_period_ends(self):
		cases = [
			("2026-11-15", ms.MONTHLY, date(2026, 12, 14)),
			("2026-12-01", ms.MONTHLY, date(2026, 12, 31)),
			# A day the next month lacks clamps to its last day, then − 1.
			("2027-01-31", ms.MONTHLY, date(2027, 2, 27)),
			("2027-01-30", ms.MONTHLY, date(2027, 2, 27)),
			("2028-01-31", ms.MONTHLY, date(2028, 2, 28)),     # leap year: Feb 29 − 1
			("2026-11-15", ms.YEARLY, date(2027, 11, 14)),
			("2028-02-29", ms.YEARLY, date(2029, 2, 27)),
		]
		for start, period, end in cases:
			self.assertEqual(ms.period_end(start, period), end, (start, period))


class AccountSetup(SettingsSandbox, FrappeTestCase):
	def test_accounts_created_once_and_settings_untouched(self):
		self.set_single(AS, "book_deferred_entries_based_on", "Months")
		self.set_single(AS, "automatically_process_deferred_accounting_entry", 0)
		self.set_single(AS, "book_deferred_entries_via_journal_entry", 0)
		setup.ensure()
		self.assertEqual(setup.ensure()["accounts"], 0)              # idempotent on re-migrate
		deferred, income = setup.accounts(COMPANY)
		info = frappe.db.get_value("Account", deferred, ["root_type", "parent_account"], as_dict=True)
		self.assertEqual(info.root_type, "Liability")
		self.assertTrue(info.parent_account.startswith("Current Liabilities"), info.parent_account)
		self.assertEqual(frappe.db.get_value("Account", income, "root_type"), "Income")
		# after_migrate never touches the store's Accounts Settings.
		self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_based_on"), "Months")
		self.assertEqual(frappe.db.get_single_value(AS, "automatically_process_deferred_accounting_entry"), 0)

	def test_apply_deferred_settings_never_toggles_the_journal_entry_switch(self):
		for via_je in (0, 1):
			self.set_single(AS, "book_deferred_entries_based_on", "Months")
			self.set_single(AS, "automatically_process_deferred_accounting_entry", 0)
			self.set_single(AS, "book_deferred_entries_via_journal_entry", via_je)
			self.assertEqual(len(setup.apply_deferred_settings()), 2)
			self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_based_on"), "Days")
			self.assertEqual(frappe.db.get_single_value(AS, "automatically_process_deferred_accounting_entry"), 1)
			self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_via_journal_entry"), via_je)
			self.assertEqual(setup.apply_deferred_settings(), [])

	def test_first_active_plan_applies_the_settings_later_plans_do_not(self):
		setup.ensure()
		frappe.db.savepoint("plans")
		try:
			frappe.db.sql("update `tabMembership Plan` set active = 0")
			self.set_single(AS, "book_deferred_entries_based_on", "Months")
			self.set_single(AS, "automatically_process_deferred_accounting_entry", 0)
			_plan()
			self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_based_on"), "Days")
			self.set_single(AS, "book_deferred_entries_based_on", "Months")
			_plan()                                                      # another active plan exists
			self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_based_on"), "Months")
			frappe.db.sql("update `tabMembership Plan` set active = 0")
			only = _plan()
			self.set_single(AS, "book_deferred_entries_based_on", "Months")
			only.reload()
			only.description = "edited"
			only.save(ignore_permissions=True)                           # re-saving the only plan
			self.assertEqual(frappe.db.get_single_value(AS, "book_deferred_entries_based_on"), "Months")
		finally:
			frappe.db.rollback(save_point="plans")


class PlanRules(_Base):
	def test_plan_item_gets_the_accounts_deferral_and_price(self):
		p = self.plan
		item = frappe.get_doc("Item", p.item)
		self.assertEqual((item.enable_deferred_revenue, item.no_of_months), (1, 1))
		row = next(r for r in item.item_defaults if r.company == COMPANY)
		self.assertEqual((row.income_account, row.deferred_revenue_account), (self.income, self.deferred))
		self.assertEqual(flt(frappe.db.get_value("Item Price", {"item_code": p.item, "selling": 1},
			"price_list_rate")), 30)
		self.assertEqual(flt(frappe.db.get_value("Item Price", {"item_code": _reg(p), "selling": 1},
			"price_list_rate")), 100)

	def test_plan_validation(self):
		with self.assertRaises(frappe.ValidationError):        # the item is already this plan's
			frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Dup"),
				"billing_period": ms.MONTHLY, "price": 5, "item": self.plan.item}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):        # grace on needs days
			_plan(grace_enabled=1, grace_days=0)
		fee = frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("NoReg"), "billing_period": ms.MONTHLY,
			"price": 5, "item": _item("X"), "fees": [{"charge": ms.EVERY_TERM, "amount": 10}]}).insert(
			ignore_permissions=True)
		self.assertTrue(fee.fees[0].item)                       # a fee with no item gets one made
		self.assertEqual(fee.fees[0].label, "Term fee")         # ... and a label from when it is charged
		with self.assertRaises(frappe.ValidationError):        # a fee item must not be the billed item
			_plan(fees=[{"charge": ms.SIGN_UP, "amount": 10, "item": self.plan.item}])
		with self.assertRaises(frappe.ValidationError):        # ... nor the plan's own billed item
			frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Same"), "billing_period": ms.MONTHLY,
				"price": 5, "item": (x := _item("Y")), "fees": [{"charge": ms.SIGN_UP, "amount": 10, "item": x}]}
				).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):        # one item, one fee row
			_plan(fees=[{"charge": ms.SIGN_UP, "amount": 10, "item": (y := _item("Z"))},
				{"charge": ms.EVERY_PERIOD, "amount": 5, "item": y}])
		with self.assertRaises(frappe.ValidationError):        # a fee has an amount
			_plan(fees=[{"charge": ms.SIGN_UP, "amount": 0}])
		stock = frappe.get_doc({"doctype": "Item", "item_code": _uniq("STK"), "item_group": "Products",
			"stock_uom": "Nos", "is_stock_item": 1}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):        # a stock item is not a service
			frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Stock"), "billing_period": ms.MONTHLY,
				"price": 5, "item": stock.name}).insert(ignore_permissions=True)
		self.assertEqual(_plan(grace_enabled=1, grace_days=3).grace_days, 3)


class RegisterGuard(_Base):
	def test_pos_invoice_with_a_membership_item_is_refused(self):
		for code in (self.plan.item, _reg(self.plan)):
			doc = frappe._dict(items=[frappe._dict(item_code=code)])
			with self.assertRaises(frappe.ValidationError) as ctx:
				ms.refuse_on_pos_invoice(doc)
			self.assertIn("Memberships panel", str(ctx.exception))
		ms.refuse_on_pos_invoice(frappe._dict(items=[frappe._dict(item_code=_item("OTHER"))]))   # no raise

	def test_real_pos_invoice_is_refused_at_validate(self):
		from ffl_core.tests.pos_opening import ensure_pos_profile, todays_pos_opening
		profile = ensure_pos_profile(COMPANY)
		todays_pos_opening(COMPANY, profile)
		inv = frappe.get_doc({"doctype": "POS Invoice", "company": COMPANY, "pos_profile": profile,
			"customer": self.customer, "items": [{"item_code": self.plan.item, "qty": 1, "rate": 30}]})
		inv.set_missing_values()
		with self.assertRaises(frappe.ValidationError) as ctx:
			inv.insert(ignore_permissions=True)
		self.assertIn("Memberships panel", str(ctx.exception))

	def test_no_plan_no_change(self):
		frappe.db.savepoint("noplan")
		try:
			frappe.db.sql("delete from `tabMembership Plan`")
			ms.refuse_on_pos_invoice(frappe._dict(items=[frappe._dict(item_code=self.plan.item)]))   # no raise
			self.assertEqual(ms.get_memberships(self.customer), {"plans": [], "memberships": [], "shared": [],
				"cards": ms.get_memberships(self.customer)["cards"], "family": [], "relationships": list(RELATIONSHIPS),
				"can_cancel": True})
		finally:
			frappe.db.rollback(save_point="noplan")


class SignUp(_Base):
	def test_invoice_lines_dates_and_ledger(self):
		m, si_name = _sell(self.customer, self.plan.name)
		si = frappe.get_doc("Sales Invoice", si_name)
		self.assertEqual((si.docstatus, si.is_pos, getdate(si.posting_date)), (1, 0, date(2026, 11, 15)))
		self.assertEqual([(r.item_code, flt(r.rate)) for r in si.items],
			[(self.plan.item, 30), (_reg(self.plan), 100)])
		for r in si.items:
			self.assertEqual((r.enable_deferred_revenue, getdate(r.service_start_date), getdate(r.service_end_date)),
				(1, date(2026, 11, 15), date(2026, 12, 14)))
			self.assertEqual((r.deferred_revenue_account, r.income_account), (self.deferred, self.income))
		# Dr receivable / Cr Deferred Membership Revenue; nothing is income on the day of sale.
		self.assertEqual(_gl(si.name, self.deferred), (0, 130))
		self.assertEqual(_gl(si.name, self.income), (0, 0))
		self.assertEqual(_gl(si.name, si.debit_to)[0], flt(si.grand_total))
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, len(doc.invoices), doc.invoices[0].status), (ms.PENDING, 1, ms.UNPAID))
		# Asking again hands back the same unpaid invoice.
		self.assertEqual(ms.invoice_membership(m)["sales_invoice"], si.name)

	def test_dues_are_taxed_here_whatever_address_the_member_has(self):
		"""The club is served in the store: an out-of-state Shipping address on file does not take
		the sales tax off the dues."""
		from ffl_core.compliance.interstate_tax import _default_template
		from ffl_core.setup import tax

		tax.ensure()   # the 0% out-of-state template
		frappe.get_doc({"doctype": "Address", "address_title": self.customer, "address_type": "Shipping",
			"address_line1": "1 Strip Blvd", "city": "Las Vegas", "state": "NV", "pincode": "89101",
			"country": "United States", "is_shipping_address": 1,
			"links": [{"link_doctype": "Customer", "link_name": self.customer}]}).insert(ignore_permissions=True)
		# Service items may be exempt altogether: a plan billed on a taxed item shows the difference.
		plan = _plan(fee=0, item=_item("TAXED", group="Products"))
		_m, si_name = _sell(self.customer, plan.name)
		si = frappe.get_doc("Sales Invoice", si_name)
		self.assertEqual(si.taxes_and_charges, _default_template(COMPANY))
		self.assertGreater(flt(si.total_taxes_and_charges), 0)
		self.assertFalse(si.shipping_address_name)

	def test_unpaid_stays_pending_paid_turns_active(self):
		m, si = _sell(self.customer, self.plan.name)
		_pay(si, amount=50)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.PENDING)
		_pay(si)
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, getdate(doc.start_date), getdate(doc.current_period_start),
			getdate(doc.current_period_end), doc.invoices[0].status),
			(ms.ACTIVE, date(2026, 11, 15), date(2026, 11, 15), date(2026, 12, 14), ms.PAID))

	def test_activation_failure_never_blocks_the_payment(self):
		m, si = _sell(self.customer, self.plan.name)
		with patch("ffl_core.membership.settle", side_effect=RuntimeError("boom")):
			_pay(si)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.PENDING)
		frappe.db.delete("Error Log", {"method": f"Membership {m} not activated on payment"})   # MyISAM: not rolled back
		row = next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)
		self.assertEqual(row["status"], ms.ACTIVE)

	def test_paid_with_auto_renew_but_no_saved_card_turns_auto_renew_off(self):
		m, si = _sell(self.customer, self.plan.name, auto_renew=1)
		_pay(si)
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, doc.auto_renew, doc.saved_card), (ms.ACTIVE, 0, None))
		self.assertIn("auto-renew is off", doc.last_charge_status)

	def test_registration_only_on_the_first_membership_of_the_plan(self):
		# A dropped sign-up never started: the next one still pays the fee.
		m0, si0 = _sell(self.customer, self.plan.name)
		# Pin the clock to the invoice's month: a discard in a later month credits the invoice
		# instead of cancelling it (void_invoice), which is not what this test is about.
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			ms.discard_membership(m0, "changed mind")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si0, "docstatus"), 2)
		m1, si1 = _sell(self.customer, self.plan.name)
		self.assertEqual(len(frappe.get_doc("Sales Invoice", si1).items), 2)
		_pay(si1)
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			ms.cancel_membership(m1, "moving away", end_now=1, refund_amount=0)
		m2, si2 = _sell(self.customer, self.plan.name, start="2026-12-01")
		self.assertEqual([r.item_code for r in frappe.get_doc("Sales Invoice", si2).items], [self.plan.item])

	def test_one_live_membership_per_customer_per_plan(self):
		a = ms.start_membership(self.customer, self.plan.name)["name"]
		self.assertEqual(ms.start_membership(self.customer, self.plan.name, auto_renew=1)["name"], a)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, a, "auto_renew"), 1)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": ms.DOCTYPE, "customer": self.customer, "plan": self.plan.name,
				"status": ms.PENDING}).insert(ignore_permissions=True)
		_m, si = _sell(self.customer, self.plan.name)
		_pay(si)
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.start_membership(self.customer, self.plan.name)
		self.assertIn("already has", str(ctx.exception))
		# Another plan is another membership.
		other = _plan(fee=0)
		self.assertTrue(ms.start_membership(self.customer, other.name)["name"])

	def test_walk_in_and_switched_off_plan_refused(self):
		with patch("ffl_core.customer_profile._system_customer_names", return_value={self.customer}):
			with self.assertRaises(frappe.ValidationError):
				ms.start_membership(self.customer, self.plan.name)
		off = _plan(fee=0, active=0)
		with self.assertRaises(frappe.ValidationError):
			ms.start_membership(self.customer, off.name)

	def test_terms_signed_for_the_membership_before_invoicing(self):
		from ffl_core.agreements import request_agreement
		tpl = frappe.get_doc({"doctype": "Agreement Template", "title": _uniq("Member terms"),
			"body": "<p>{{ customer_name }} joins {{ plan }} at {{ price }} {{ period }}; next {{ next_charge_date }}.</p>",
			"scope": "Per document", "requirement": "Optional"}).insert(ignore_permissions=True)
		plan = _plan(fee=0, terms_template=tpl.name)
		with patch("ffl_core.membership.nowdate", return_value="2026-11-15"):
			row = ms.start_membership(self.customer, plan.name, auto_renew=1)
			self.assertEqual(row["terms_state"], "missing")
			with self.assertRaises(frappe.ValidationError):
				ms.invoice_membership(row["name"])
			r = request_agreement(self.customer, tpl.name, deliver="none", reference_doctype=ms.DOCTYPE,
				reference_name=row["name"])
			body = frappe.db.get_value("Customer Agreement", r["name"], "body_snapshot")
			self.assertIn(plan.name, body)
			self.assertIn("$30", body.replace(" ", ""))
			self.assertIn(frappe.format_value("2026-12-15", {"fieldtype": "Date"}), body)   # next charge
			frappe.db.set_value("Customer Agreement", r["name"], "status", "Signed")
			self.assertTrue(ms.invoice_membership(row["name"])["sales_invoice"])


class DeferredRevenue(_Base):
	def _process_november(self):
		doc = frappe.get_doc({"doctype": "Process Deferred Accounting", "company": COMPANY, "type": "Income",
			"account": self.deferred, "posting_date": "2026-11-30", "start_date": "2026-11-01",
			"end_date": "2026-11-30"})
		doc.insert(ignore_permissions=True)
		doc.submit()

	def _recognized(self, si) -> float:
		return flt(frappe.db.sql("""select sum(credit) - sum(debit) from `tabGL Entry` where account=%s
			and is_cancelled=0 and posting_date between '2026-11-01' and '2026-11-30' and (voucher_no=%s or voucher_no in
			(select parent from `tabJournal Entry Account` where reference_name=%s))""",
			(self.income, si, si))[0][0])

	def test_november_recognizes_sixteen_of_thirty_days(self):
		"""$30 monthly + $100 registration from 11-15 (11-15..12-14, 30 days): November = 16 days."""
		for via_je in (0, 1):
			self.set_single(AS, "book_deferred_entries_based_on", "Days")
			self.set_single(AS, "book_deferred_entries_via_journal_entry", via_je)
			self.set_single(AS, "submit_journal_entries", 1)
			_m, si = _sell(_customer().name, self.plan.name)
			self._process_november()
			self.assertAlmostEqual(self._recognized(si), flt(30 * 16 / 30, 2) + flt(100 * 16 / 30, 2), places=2,
				msg=f"via journal entry = {via_je}")

	def test_end_now_sets_the_stop_date_and_keeps_the_invoice(self):
		m, si = _sell(self.customer, self.plan.name)
		_pay(si)
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			row = ms.cancel_membership(m, "moved away", end_now=1, refund_amount=0)
		self.assertEqual(row["status"], ms.CANCELLED)
		doc = frappe.get_doc("Sales Invoice", si)
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual({getdate(r.service_stop_date) for r in doc.items}, {date(2026, 11, 20)})
		# November then recognizes everything still deferred (the stop date is the last service day).
		self.set_single(AS, "book_deferred_entries_based_on", "Days")
		self.set_single(AS, "submit_journal_entries", 1)
		self._process_november()
		self.assertAlmostEqual(self._recognized(si), 130, places=2)


	def test_drop_in_the_same_month_cancels_the_invoice(self):
		m, si = _sell(self.customer, self.plan.name)
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			ms.discard_membership(m, "walked out")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 2)

	def test_drop_after_a_booked_month_voids_with_a_credit_note(self):
		"""Deferred revenue already booked November from the unpaid invoice: cancelling would rewrite
		November, so service stops and a full, undeferred credit note takes it back."""
		for via_je in (0, 1):
			with self.subTest(via_journal_entry=via_je):
				self._drop_after_booking(via_je)

	def _drop_after_booking(self, via_je):
		self.set_single(AS, "book_deferred_entries_based_on", "Days")
		self.set_single(AS, "book_deferred_entries_via_journal_entry", via_je)
		self.set_single(AS, "submit_journal_entries", 1)
		customer = _customer().name
		frappe.db.set_value("Customer", customer, "email_id", "member-void@example.com")   # receipts would mail
		m, si = _sell(customer, self.plan.name)
		self._process_november()
		booked = self._recognized(si)
		self.assertGreater(booked, 0)
		with patch("ffl_core.membership.nowdate", return_value="2026-12-03"), \
				patch("ffl_core.receipts.frappe.enqueue") as enqueue:
			ms.discard_membership(m, "never paid")
		self.assertFalse([c for c in enqueue.call_args_list if "send_sale_receipt" in str(c)])
		self.assertIsNone(frappe.flags.get("ffl_suppress_sale_receipt"))   # restored
		doc = frappe.get_doc("Sales Invoice", si)
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual({getdate(r.service_stop_date) for r in doc.items}, {date(2026, 12, 3)})
		self.assertAlmostEqual(flt(doc.outstanding_amount), 0, places=2)
		ret = frappe.get_doc("Sales Invoice", {"return_against": si, "docstatus": 1})
		self.assertEqual(getdate(ret.posting_date), date(2026, 12, 3))
		self.assertEqual({r.enable_deferred_revenue for r in ret.items}, {0})
		self.assertAlmostEqual(self._recognized(si), booked, places=2)    # November untouched
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.CANCELLED)

	def test_credit_note_against_a_membership_invoice_is_not_deferred(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		_m, si = _sell(self.customer, self.plan.name)
		_pay(si)
		ret = make_sales_return(si)
		ret.update({"set_posting_time": 1, "posting_date": "2026-11-20"})
		ret.insert(ignore_permissions=True)
		self.assertEqual({r.enable_deferred_revenue for r in ret.items}, {0})
		self.assertEqual({r.income_account for r in ret.items}, {self.income})


class CreditedUnpaid(_Base):
	"""A credit note on an unpaid membership invoice takes the sale back; it is not a payment."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("credited_unpaid_test")
		self.addCleanup(frappe.db.rollback, save_point="credited_unpaid_test")
		self.simple = _plan(fee=0, grace_enabled=1, grace_days=3)

	def _credit(self, si, day="2026-11-20", rate=None, for_self=0):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		ret = make_sales_return(si)
		ret.update({"set_posting_time": 1, "posting_date": day, "update_outstanding_for_self": for_self})
		if rate:
			ret.items[0].update({"rate": rate, "price_list_rate": rate})
		ret.flags.ignore_permissions = True
		ret.insert()
		ret.submit()
		return ret.name

	def _reconcile(self, si):
		doc = frappe.get_doc("Payment Reconciliation")
		doc.update({"company": COMPANY, "party_type": "Customer", "party": self.customer,
			"receivable_payable_account": frappe.db.get_value("Sales Invoice", si, "debit_to")})
		doc.get_unreconciled_entries()
		doc.allocate_entries(frappe._dict(invoices=[x.as_dict() for x in doc.invoices if x.invoice_number == si],
			payments=[x.as_dict() for x in doc.payments]))
		doc.reconcile()
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0, places=2)

	def _panel(self, m, day="2026-11-20"):
		with patch("ffl_core.membership.nowdate", return_value=day):
			return next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)

	def test_a_credited_sign_up_is_cancelled_not_activated(self):
		m, si = _sell(self.customer, self.simple.name)
		note = self._credit(si)
		self.assertEqual(self._panel(m)["status"], ms.CANCELLED)
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.start_date, doc.invoices[0].status, doc.invoices[0].credit_note), (None, ms.CANCELLED, note))
		self.assertIn(note, doc.cancel_reason)
		self.assertFalse(ms.is_member(self.customer))
		self.assertEqual({getdate(r.service_stop_date) for r in frappe.get_doc("Sales Invoice", si).items},
			{date(2026, 11, 20)})
		self.assertTrue(ms.start_membership(self.customer, self.simple.name)["name"])   # may sign up again

	def test_a_sign_up_with_an_open_credit_note_can_be_dropped(self):
		m, si = _sell(self.customer, self.simple.name)
		note = self._credit(si, for_self=1)
		self.assertEqual(self._panel(m)["status"], ms.PENDING)
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			self.assertEqual(ms.discard_membership(m, "walked out")["status"], ms.CANCELLED)
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)
		self.assertEqual(frappe.get_doc(ms.DOCTYPE, m).invoices[0].credit_note, note)

	def test_a_credited_renewal_moves_no_period(self):
		m, si = _sell(self.customer, self.simple.name)
		_pay(si)
		frappe.db.set_value(ms.DOCTYPE, m, {"status": ms.PAST_DUE, "grace_until": "2026-12-17"})
		with patch("ffl_core.membership.nowdate", return_value="2026-12-16"):
			renewal = ms.invoice_renewal(m)["sales_invoice"]
		note = self._credit(renewal, day="2026-12-16", for_self=1)
		self._reconcile(renewal)
		with patch("ffl_core.receipts.send_sale_receipt") as receipt:
			self.assertEqual(self._panel(m, "2026-12-16")["status"], ms.PAST_DUE)
		receipt.assert_not_called()
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((getdate(doc.current_period_end), doc.invoices[1].status, doc.invoices[1].credit_note),
			(date(2026, 12, 14), ms.CANCELLED, note))
		with patch("ffl_core.membership.nowdate", return_value="2026-12-17"):
			self.assertNotEqual(ms.invoice_renewal(m)["sales_invoice"], renewal)       # billed again, to be paid

	def test_a_price_cut_on_a_paid_invoice_still_activates(self):
		m, si = _sell(self.customer, self.simple.name)
		self._credit(si, rate=5)
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 25, places=2)
		_pay(si)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.ACTIVE)


class PaymentReversed(_Base):
	"""A cancelled Payment Entry (a bounced check) takes back what that payment gave the membership."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("payment_reversed_test")
		self.addCleanup(frappe.db.rollback, save_point="payment_reversed_test")
		self.simple = _plan(fee=0)
		self.grace = _plan(fee=0, grace_enabled=1, grace_days=5)

	def _bounce(self, si, day):
		pe = frappe.get_all("Payment Entry Reference", filters={"reference_name": si, "docstatus": 1}, pluck="parent")[-1]
		with patch("ffl_core.membership.nowdate", return_value=day):
			frappe.get_doc("Payment Entry", pe).cancel()

	def _renew(self, m, day):
		with patch("ffl_core.membership.nowdate", return_value=day):
			si = ms.invoice_renewal(m)["sales_invoice"]
		self._pay_on(si, day)
		return si

	def _pay_on(self, si, day):
		with patch("ffl_core.membership.nowdate", return_value=day):
			_pay(si)

	def _doc(self, m):
		return frappe.get_doc(ms.DOCTYPE, m)

	def _period(self, m):
		doc = self._doc(m)
		return doc.status, getdate(doc.current_period_start), getdate(doc.current_period_end)

	def test_the_first_payment_goes_back_to_pending(self):
		plan = _plan(period=ms.YEARLY, price=650, fee=100, term_months=12)
		m, si = _sell(self.customer, plan.name)
		_pay(si)
		self._bounce(si, "2026-11-20")
		doc = self._doc(m)
		self.assertEqual((doc.status, doc.start_date, doc.current_period_start, doc.current_period_end, doc.term_start,
			doc.term_end, doc.invoices[0].status), (ms.PENDING, None, None, None, None, None, ms.UNPAID))
		self.assertFalse(ms.is_member(self.customer))
		row = next(r for r in ms.get_memberships(self.customer)["memberships"] if r["name"] == m)
		self.assertEqual((row["unpaid_invoice"], row["outstanding"]), (si, 750))
		self.assertEqual(ms.invoice_membership(m)["sales_invoice"], si)          # collected on the same invoice
		self._pay_on(si, "2026-11-21")
		self.assertEqual(self._period(m), (ms.ACTIVE, date(2026, 11, 15), date(2027, 11, 14)))
		self.assertEqual(getdate(self._doc(m).term_end), date(2027, 11, 14))
		self._bounce(si, "2026-11-22")
		with patch("ffl_core.membership.nowdate", return_value="2026-11-22"):
			ms.discard_membership(m, "check bounced")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, ["docstatus", "outstanding_amount"]), (1, 16.44))   # 8 days served

	def test_a_part_payment_that_goes_back_counts_too(self):
		m, si = _sell(self.customer, self.simple.name)
		_pay(si, amount=10)
		_pay(si)
		self._bounce(si, "2026-11-20")
		self.assertEqual(self._doc(m).status, ms.PENDING)

	def test_a_renewal_goes_back_to_the_last_paid_period(self):
		for plan, status in ((self.grace, ms.PAST_DUE), (self.simple, ms.SUSPENDED)):
			self.customer = _customer().name
			m, si = _sell(self.customer, plan.name)
			_pay(si)
			renewal = self._renew(m, "2026-12-15")
			self.assertEqual(self._period(m), (ms.ACTIVE, date(2026, 12, 15), date(2027, 1, 14)))
			self._bounce(renewal, "2026-12-18")
			self.assertEqual(self._period(m), (status, date(2026, 11, 15), date(2026, 12, 14)))
			self.assertIn(renewal, self._doc(m).last_charge_status)
			with patch("ffl_core.membership.nowdate", return_value="2026-12-18"):
				self.assertEqual(ms.is_member(self.customer), status == ms.PAST_DUE)
				self.assertIn(m, [r["membership"] for r in ms.needs_attention()["rows"]])
			# Taking the payment again collects the same invoice and gives the same period.
			self.assertEqual(self._renew(m, "2026-12-20"), renewal)
			self.assertEqual(self._period(m), (ms.ACTIVE, date(2026, 12, 15), date(2027, 1, 14)))

	def test_grace_already_over_suspends(self):
		m, si = _sell(self.customer, self.grace.name)
		_pay(si)
		renewal = self._renew(m, "2026-12-15")
		self._bounce(renewal, "2027-01-05")
		self.assertEqual(self._period(m), (ms.SUSPENDED, date(2026, 11, 15), date(2026, 12, 14)))
		self.assertNotEqual(self._renew(m, "2027-02-10"), renewal)       # its period is over: a new one from today

	def test_a_bounced_renewal_paid_after_its_period_starts_nothing(self):
		m, si = _sell(self.customer, self.grace.name)
		_pay(si)
		renewal = self._renew(m, "2026-12-15")
		self._bounce(renewal, "2027-01-05")
		self._pay_on(renewal, "2027-03-20")
		self.assertEqual(self._period(m), (ms.SUSPENDED, date(2026, 12, 15), date(2027, 1, 14)))
		self.assertEqual([r.status for r in self._doc(m).invoices], [ms.PAID, ms.PAID])
		self.assertIn(renewal, self._doc(m).last_charge_status)
		self.assertFalse(ms.is_member(self.customer))
		self.assertNotEqual(self._renew(m, "2027-03-20"), renewal)
		self.assertEqual(self._period(m), (ms.ACTIVE, date(2027, 3, 20), date(2027, 4, 19)))

	def test_a_bounced_sign_up_paid_after_its_period_starts_nothing(self):
		plan = _plan(fee=100)
		m, si = _sell(self.customer, plan.name)
		_pay(si)
		self._bounce(si, "2026-11-20")
		self._pay_on(si, "2027-01-10")
		self.assertEqual(self._period(m), (ms.SUSPENDED, date(2026, 11, 15), date(2026, 12, 14)))
		self.assertFalse(ms.is_member(self.customer))
		renewal = self._renew(m, "2027-01-10")
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", renewal, "grand_total")), 30)   # no second sign-up fee
		self.assertEqual(self._period(m), (ms.ACTIVE, date(2027, 1, 10), date(2027, 2, 9)))

	def test_a_rejoin_that_goes_back_restores_the_start_date(self):
		m, si = _sell(self.customer, self.simple.name)
		_pay(si)
		self._renew(m, "2026-12-15")
		frappe.db.set_value(ms.DOCTYPE, m, "status", ms.SUSPENDED)
		rejoin = self._renew(m, "2027-03-20")
		self.assertEqual(getdate(self._doc(m).start_date), date(2027, 3, 20))
		self._bounce(rejoin, "2027-03-25")
		self.assertEqual(self._period(m), (ms.SUSPENDED, date(2026, 12, 15), date(2027, 1, 14)))
		self.assertEqual(getdate(self._doc(m).start_date), date(2026, 11, 15))

	def test_an_earlier_period_leaves_the_membership_running(self):
		m, si = _sell(self.customer, self.simple.name)
		_pay(si)
		self._renew(m, "2026-12-15")
		self._bounce(si, "2026-12-20")
		self.assertEqual(self._period(m), (ms.ACTIVE, date(2026, 12, 15), date(2027, 1, 14)))
		self.assertEqual([r.status for r in self._doc(m).invoices], [ms.UNPAID, ms.PAID])
		with patch("ffl_core.membership.nowdate", return_value="2026-12-21"):
			ms.cancel_membership(m, "not renewing")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)   # that month was used: still owed
		_pay(si)
		self.assertEqual(self._period(m), (ms.ACTIVE, date(2026, 12, 15), date(2027, 1, 14)))

	def test_a_failure_never_blocks_the_cancel(self):
		m, si = _sell(self.customer, self.simple.name)
		_pay(si)
		with patch("ffl_core.membership._take_back", side_effect=RuntimeError("boom"), create=True):
			self._bounce(si, "2026-11-20")
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 30, places=2)
		self.assertEqual(self._doc(m).status, ms.ACTIVE)
		log = {"method": f"Membership {m} not updated on a cancelled payment"}
		self.assertTrue(frappe.db.exists("Error Log", log))
		frappe.db.delete("Error Log", log)                        # MyISAM: not rolled back


class EndedUnpaid(_Base):
	"""A membership that ends after its payment was cancelled (cpa members-12): the days served stay
	owed, the rest is credited with its tax."""

	def _on(self, day):
		return patch("ffl_core.membership.nowdate", return_value=day)

	def _bounced(self, plan, start, bounce, **kw):
		"""A sign-up from *start*, paid, whose payment is cancelled on *bounce*."""
		m, si = _sell(self.customer, plan.name, start=start, **kw)
		_pay(si)
		with self._on(bounce):
			frappe.get_doc("Payment Entry", {"docstatus": 1, "party": self.customer}).cancel()
		return m, si

	def _renewed(self, plan, bounce):
		"""A monthly member from 11-01 whose first renewal (12-01 to 12-31) is paid and bounces."""
		m, si = _sell(self.customer, plan.name, start="2026-11-01")
		_pay(si)
		with self._on("2026-12-01"):
			renewal = ms.invoice_renewal(m)["sales_invoice"]
		_pay(renewal)
		with self._on(bounce):
			frappe.get_last_doc("Payment Entry", {"docstatus": 1, "party": self.customer}).cancel()
		return m, renewal

	def _ends(self, m, day, drop=False):
		with self._on(day):
			ms.discard_membership(m, "check bounced") if drop else ms.cancel_membership(m, "check bounced", end_now=1, refund_amount=0)
		return self._row(m)

	def _row(self, m):
		return frappe.get_doc(ms.DOCTYPE, m).invoices[-1]

	def _owed(self, si):
		return flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount"), 2)

	def test_a_yearly_sign_up_owes_the_days_served(self):
		plan = _plan(period=ms.YEARLY, price=650, fee=0)
		for start, bounce, end, net in (("2026-11-01", "2026-12-10", "2026-12-20", 578.77),
				("2026-12-01", "2026-12-10", "2026-12-15", 632.19)):          # the month it was billed in, too
			self.customer = _customer().name
			m, si = self._bounced(plan, start, bounce)
			row = self._ends(m, end, drop=True)
			note = frappe.get_doc("Sales Invoice", row.credit_note)
			self.assertEqual((row.status, -note.net_total, getdate(note.posting_date)), (ms.UNPAID, net, getdate(end)))
			self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)
			owed = flt(frappe.db.get_value("Sales Invoice", si, "grand_total")) + flt(note.grand_total)
			self.assertEqual(self._owed(si), flt(owed, 2))
			self.assertAlmostEqual(owed, 650 - net, places=2)
			# Paying what is left settles the row and brings nobody back.
			_pay(si)
			self.assertEqual((self._row(m).status, frappe.db.get_value(ms.DOCTYPE, m, "status")), (ms.PAID, ms.CANCELLED))

	def test_the_days_of_grace_count_after_a_payment_that_was_cancelled(self):
		plan = _plan(price=50, fee=0, grace_enabled=1, grace_days=7)
		for bounce, end, owed in (("2026-12-05", "2026-12-06", 9.68), ("2026-12-05", "2026-12-20", 11.29),
				("2026-12-10", "2026-12-20", 16.13)):                       # 6, 7 and 10 of 31 days
			self.customer = _customer().name
			m, renewal = self._renewed(plan, bounce)
			self._ends(m, end)
			self.assertEqual(self._owed(renewal), owed, (bounce, end))

	def test_a_period_served_whole_is_owed_whole(self):
		m, si = self._bounced(_plan(price=50, fee=0), "2026-11-01", "2026-12-10")
		row = self._ends(m, "2026-12-12", drop=True)
		self.assertEqual((row.status, row.credit_note, self._owed(si)), (ms.UNPAID, None, 50))

	def test_a_fee_for_the_term_is_owed_by_its_own_dates(self):
		plan = _plan(price=50, fee=60, term_months=12)
		for bounce, owed in (("2026-11-10", 18.31), ("2026-12-10", 54.93)):
			self.customer = _customer().name
			m, si = self._bounced(plan, "2026-11-01", bounce, auto_renew=1)
			self._ends(m, "2026-12-20", drop=True)
			self.assertEqual(self._owed(si), owed, bounce)

	def test_nobody_paid_nothing_is_owed(self):
		"""Never paid, benefits during the grace included; and a payment booked and taken off the same day."""
		plan = _plan(price=50, fee=0, grace_enabled=1, grace_days=7)
		m, si = _sell(self.customer, plan.name, start="2026-11-01")
		_pay(si)
		with self._on("2026-12-01"):
			renewal = ms.invoice_renewal(m)["sales_invoice"]
		self.assertEqual(self._ends(m, "2026-12-06").status, ms.CANCELLED)
		self.assertEqual(frappe.db.get_value("Sales Invoice", renewal, "docstatus"), 2)
		self.customer = _customer().name
		m, si = _sell(self.customer, plan.name, start="2026-11-01")
		_pay(si)
		entry = frappe.get_doc("Payment Entry", {"docstatus": 1, "party": self.customer})
		entry.db_set("creation", "2026-11-01 10:00:00", update_modified=False)
		with self._on("2026-11-01"):
			frappe.get_doc("Payment Entry", entry.name).cancel()
		self.assertEqual(self._ends(m, "2026-11-20", drop=True).status, ms.CANCELLED)
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 2)

	def test_the_period_before_a_rejoin_is_credited_by_its_own_days(self):
		m, renewal = self._renewed(_plan(price=50, fee=0), "2026-12-10")      # no grace: Suspended
		with self._on("2027-02-01"):
			rejoin = ms.invoice_renewal(m)["sales_invoice"]
		self.assertNotEqual(rejoin, renewal)
		_pay(rejoin)
		with self._on("2027-02-05"):
			ms.cancel_membership(m, "moved")                             # at the end of the period paid
		self.assertEqual(self._owed(renewal), 16.13)
		rows = {r.sales_invoice: r.status for r in frappe.get_doc(ms.DOCTYPE, m).invoices}
		self.assertEqual((rows[renewal], rows[rejoin]), (ms.UNPAID, ms.PAID))

	def test_cancelling_again_after_the_credit_note_ends_it_today(self):
		m, renewal = self._renewed(_plan(price=50, fee=0), "2026-12-10")
		with self._on("2027-02-01"):
			_pay(ms.invoice_renewal(m)["sales_invoice"])
		with self._on("2027-02-05"):
			ms.cancel_membership(m, "moved")
		with self._on("2027-02-08"):
			ms.cancel_membership(m, "today after all", end_now=1, refund_amount=0)
		self.assertEqual((frappe.db.get_value(ms.DOCTYPE, m, "status"), self._owed(renewal)), (ms.CANCELLED, 16.13))

	def test_an_older_month_with_money_on_it_does_not_hold_up_the_cancel(self):
		"""Part of November was paid in good money and part bounced while December runs. A row from before
		served_until was kept is left owed the same way."""
		for legacy in (False, True):
			self.customer = _customer().name
			m, si = _sell(self.customer, _plan(price=50, fee=0).name, start="2026-11-01")
			if legacy:
				_pay(si)
			else:
				_pay(si, amount=30)
				_pay(si)
			with self._on("2026-12-01"):
				_pay(ms.invoice_renewal(m)["sales_invoice"])
			entry = frappe.get_all("Payment Entry Reference", filters={"reference_name": si, "docstatus": 1},
				pluck="parent", order_by="creation asc")[0]
			with self._on("2026-12-10"):
				frappe.get_doc("Payment Entry", entry).cancel()
			if legacy:
				frappe.db.set_value(ms.INVOICE_ROW, {"parent": m, "sales_invoice": si}, "served_until", None)
			owed = self._owed(si)
			with self._on("2026-12-12"):
				ms.cancel_membership(m, "moved")
			self.assertEqual((owed, self._owed(si)), ((50, 50) if legacy else (30, 30)))
			self.assertEqual(frappe.get_doc(ms.DOCTYPE, m).invoices[0].status, ms.UNPAID)

	def test_the_income_left_is_the_days_served(self):
		m, si = self._bounced(_plan(period=ms.YEARLY, price=650, fee=0), "2026-11-01", "2026-12-10")
		from erpnext.accounts.deferred_revenue import convert_deferred_revenue_to_income
		process = frappe.get_doc({"doctype": "Process Deferred Accounting", "company": COMPANY, "type": "Income",
			"posting_date": "2026-11-30", "start_date": "2026-11-01", "end_date": "2026-11-30"}).insert()
		convert_deferred_revenue_to_income(process.name, "2026-11-01", "2026-11-30")
		note = self._ends(m, "2026-12-20", drop=True).credit_note
		convert_deferred_revenue_to_income(process.name, "2026-12-01", "2026-12-31")
		total = {a: sum(c - d for d, c in (_gl(si, a), _gl(note, a))) for a in (self.deferred, self.income)}
		self.assertAlmostEqual(total[self.income], 71.23, places=2)
		self.assertAlmostEqual(total[self.deferred], 0, places=2)


class Cancel(_Base):
	def _active(self):
		m, si = _sell(self.customer, self.plan.name)
		_pay(si)
		return m, si

	def test_cancel_at_period_end_then_closed_after_it(self):
		m, si = self._active()
		with patch("ffl_core.membership.nowdate", return_value="2026-11-20"):
			row = ms.cancel_membership(m, "not renewing")
		self.assertEqual((row["status"], row["cancel_at_period_end"], row["auto_renew"], row["next_charge_date"]),
			(ms.ACTIVE, 1, 0, None))
		self.assertFalse(any(r.service_stop_date for r in frappe.get_doc("Sales Invoice", si).items))
		with patch("ffl_core.membership.nowdate", return_value="2026-12-14"):
			ms.close_ended_memberships()
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.ACTIVE)
		with patch("ffl_core.membership.nowdate", return_value="2026-12-15"):
			ms.close_ended_memberships()
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.CANCELLED)
		with self.assertRaises(frappe.ValidationError):
			ms.set_auto_renew(m, 1)

	def test_cancel_needs_a_manager_and_a_reason(self):
		m, _si = self._active()
		with self.assertRaises(frappe.ValidationError):
			ms.cancel_membership(m, "  ")
		frappe.set_user(_user("member-clerk@example.com", "Sales User"))
		with self.assertRaises(frappe.PermissionError):
			ms.cancel_membership(m, "no")
		# The counter may still switch auto-renew off.
		self.assertEqual(ms.set_auto_renew(m, 0)["auto_renew"], 0)

	def test_membership_invoice_is_not_cancelled_from_the_invoice(self):
		_m, si = self._active()
		doc = frappe.get_doc("Sales Invoice", si)
		with self.assertRaises(frappe.ValidationError) as ctx:
			ms.refuse_invoice_cancel(doc)
		self.assertIn("credit note", str(ctx.exception))

	def test_drop_refused_once_paid_in_part(self):
		m, si = _sell(self.customer, self.plan.name)
		_pay(si, amount=10)
		with self.assertRaises(frappe.ValidationError):
			ms.discard_membership(m, "oops")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)

	def test_auto_renew_on_needs_a_recurring_card(self):
		m, _si = self._active()
		with self.assertRaises(frappe.ValidationError):
			ms.set_auto_renew(m, 1)
		self.assertEqual(ms.saved_card_usage(_si), None)

	def test_panel_lists_and_heals(self):
		m, si = _sell(self.customer, self.plan.name)
		# Paid by a path that does not run the Payment Entry hook: the panel catches up.
		frappe.db.set_value("Sales Invoice", si, "outstanding_amount", 0)
		out = ms.get_memberships(self.customer)
		row = next(r for r in out["memberships"] if r["name"] == m)
		self.assertEqual(row["status"], ms.ACTIVE)
		self.assertTrue(any(p.name == self.plan.name for p in out["plans"]))
		frappe.set_user(_user("member-clerk2@example.com", "Sales User"))
		self.assertFalse(ms.get_memberships(self.customer)["can_cancel"])


class PlanItems(_Base):
	def test_a_plan_without_items_makes_them(self):
		name = _uniq("Range")
		plan = frappe.get_doc({"doctype": ms.PLAN, "plan_name": name, "active": 1, "billing_period": ms.MONTHLY,
			"price": 30, "fees": [{"charge": ms.SIGN_UP, "amount": 25}]}).insert(ignore_permissions=True)
		self.assertEqual(plan.item, name)
		self.assertEqual(_reg(plan), f"{name} Registration fee")
		item = frappe.get_doc("Item", plan.item)
		self.assertEqual((item.is_stock_item, item.has_serial_no, item.item_group, item.enable_deferred_revenue),
			(0, 0, "Service", 1))
		self.assertEqual(flt(frappe.db.get_value("Item Price", {"item_code": plan.item, "selling": 1},
			"price_list_rate")), 30)
		self.assertEqual(flt(frappe.db.get_value("Item Price", {"item_code": _reg(plan), "selling": 1},
			"price_list_rate")), 25)

	def test_a_taken_code_gets_a_number_and_a_fee_added_later_gets_its_item(self):
		name = _uniq("Taken")
		frappe.get_doc({"doctype": "Item", "item_code": name, "item_name": name, "item_group": "Service",
			"stock_uom": "Nos", "is_stock_item": 0}).insert(ignore_permissions=True)
		plan = frappe.get_doc({"doctype": ms.PLAN, "plan_name": name, "active": 1, "billing_period": ms.YEARLY,
			"price": 300}).insert(ignore_permissions=True)
		self.assertEqual(plan.item, f"{name} 2")
		self.assertFalse(_reg(plan))
		plan.append("fees", {"charge": ms.SIGN_UP, "amount": 50})
		plan.save(ignore_permissions=True)
		self.assertEqual(_reg(plan), f"{name} Registration fee")

	def test_a_store_naming_items_by_series_links_the_real_item(self):
		old = frappe.db.get_default("item_naming_by")
		frappe.db.set_default("item_naming_by", "Naming Series")
		try:
			plan = frappe.get_doc({"doctype": ms.PLAN, "plan_name": _uniq("Series"), "active": 1,
				"billing_period": ms.MONTHLY, "price": 30}).insert(ignore_permissions=True)
		finally:
			frappe.db.set_default("item_naming_by", old)
		self.assertTrue(frappe.db.exists("Item", plan.item))
		self.assertNotEqual(plan.item, plan.plan_name)                # a series name, not the plan name
		self.assertEqual(frappe.db.get_value("Item", plan.item, "item_name"), plan.plan_name)

	def test_a_bad_plan_leaves_no_item_behind(self):
		name = _uniq("Bad")
		frappe.db.savepoint("bad_plan")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": ms.PLAN, "plan_name": name, "active": 1, "billing_period": ms.MONTHLY,
				"price": 30, "grace_enabled": 1, "grace_days": 0}).insert(ignore_permissions=True)
		frappe.db.rollback(save_point="bad_plan")
		self.assertFalse(frappe.db.exists("Item", name))


class Page(_Base):
	def test_overview_counts_members_billing_and_renewals(self):
		monthly = _plan(price=30, fee=0)
		yearly = _plan(period=ms.YEARLY, price=120, fee=0)
		before = ms.page_overview()["totals"]
		a, si = _sell(self.customer, monthly.name, start=nowdate())
		_pay(si)
		b, si = _sell(_customer().name, yearly.name, start=nowdate())
		_pay(si)
		# Due tomorrow and auto-renewing: counted as renewing soon.
		frappe.db.set_value(ms.DOCTYPE, a, {"auto_renew": 1, "current_period_end": nowdate()})
		out = ms.page_overview()
		t = out["totals"]
		self.assertEqual(t["active"] - before["active"], 2)
		self.assertAlmostEqual(t["monthly"] - before["monthly"], 40, places=2)   # 30 + 120 / 12
		self.assertEqual(t["renewing_soon"] - before["renewing_soon"], 1)
		self.assertEqual(next(p for p in out["plans"] if p.name == monthly.name).members, 1)
		self.assertTrue(out["can_manage"] and out["can_edit_plans"])
		self.assertIsInstance(out["attention"]["rows"], list)

	def test_the_counter_sees_no_attention_list_and_cannot_edit_plans(self):
		frappe.set_user(_user("member-clerk3@example.com", "Sales User"))
		out = ms.page_overview()
		self.assertIsNone(out["attention"])
		self.assertIsNone(out["totals"]["attention"])
		self.assertFalse(out["can_manage"] or out["can_edit_plans"])

	def test_member_list_filters_searches_and_shows_the_next_charge(self):
		plan = _plan(fee=0)
		phone = "555" + str(random.randint(1000000, 9999999))
		cust = _customer(mobile_no=phone)
		m, si = _sell(cust.name, plan.name, start=nowdate())
		_pay(si)
		frappe.db.set_value(ms.DOCTYPE, m, "auto_renew", 1)
		rows = ms.page_members(plan=plan.name)["rows"]
		self.assertEqual([r["name"] for r in rows], [m])
		end = frappe.db.get_value(ms.DOCTYPE, m, "current_period_end")
		self.assertEqual(getdate(rows[0]["next_charge_date"]), getdate(add_days(end, 1)))
		self.assertEqual([r["name"] for r in ms.page_members(search=phone)["rows"]], [m])
		self.assertEqual(ms.page_members(plan=plan.name, status=ms.SUSPENDED)["rows"], [])
		self.assertEqual(ms.page_members(search="no-such-customer-zz")["rows"], [])
		frappe.db.set_value(ms.DOCTYPE, m, "cancel_at_period_end", 1)
		row = ms.page_members(plan=plan.name)["rows"][0]
		self.assertEqual((row["next_charge_date"], getdate(row["ends_on"])), (None, getdate(end)))


class PlanFees(_Base):
	"""The Fees table (fee_lines): which invoice carries which fee."""

	def _member(self, plan, start_date, status=ms.ACTIVE):
		return frappe._dict(name="MEM-X", customer=self.customer, plan=plan.name, start_date=start_date,
			status=status)

	def test_the_three_charges_on_the_first_invoice_and_on_renewals(self):
		plan = _plan(period=ms.MONTHLY, fees=[
			{"label": "Join", "charge": ms.SIGN_UP, "amount": 100, "item": (join := _item("JOIN"))},
			{"label": "Upkeep", "charge": ms.EVERY_PERIOD, "amount": 5, "item": (upkeep := _item("UPK"))},
			{"label": "Insurance", "charge": ms.EVERY_TERM, "amount": 25, "item": (ins := _item("INS"))}])
		_m, si = _sell(self.customer, plan.name, start="2026-01-31")
		self.assertEqual([(r.item_code, flt(r.rate)) for r in frappe.get_doc("Sales Invoice", si).items],
			[(plan.item, 30), (join, 100), (upkeep, 5), (ins, 25)])
		# Renewals of a member who started on Jan 31: every period the upkeep, the insurance once a year.
		doc = self._member(plan, date(2026, 1, 31))
		cases = [(date(2026, 2, 28), [upkeep]), (date(2026, 3, 31), [upkeep]), (date(2026, 12, 31), [upkeep]),
			(date(2027, 1, 31), [upkeep, ins]), (date(2027, 2, 28), [upkeep]), (date(2028, 1, 31), [upkeep, ins])]
		for start, want in cases:
			self.assertEqual([i for i, _a in ms.fee_lines(doc, plan, start, renewal=True)], want, start)
		# A rejoin after a suspension starts a term over.
		self.assertEqual([i for i, _a in ms.fee_lines(self._member(plan, date(2026, 1, 31), ms.SUSPENDED), plan,
			date(2026, 6, 10), renewal=True)], [upkeep, ins])

	def test_every_term_on_a_yearly_plan_is_on_every_invoice(self):
		plan = _plan(period=ms.YEARLY, price=650, fees=[{"charge": ms.EVERY_TERM, "amount": 40, "item": _item("INS")}])
		doc = self._member(plan, date(2028, 2, 29))
		for start in (date(2029, 2, 28), date(2030, 2, 28), date(2032, 2, 29)):
			self.assertEqual(len(ms.fee_lines(doc, plan, start, renewal=True)), 1, start)

	def test_sign_up_only_keeps_the_registration_rule(self):
		_m, si = _sell(self.customer, self.plan.name)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "net_total")), 130)
		doc = self._member(self.plan, date(2026, 11, 15))
		self.assertEqual(ms.fee_lines(doc, self.plan, date(2026, 12, 15), renewal=True), [])

	def test_fee_items_are_membership_items(self):
		plan = _plan(fees=[{"charge": ms.EVERY_PERIOD, "amount": 5, "item": (upkeep := _item("UPK"))}])
		self.assertIn(upkeep, ms.plan_items())
		item = frappe.get_doc("Item", upkeep)
		self.assertEqual(item.enable_deferred_revenue, 1)
		self.assertEqual(flt(frappe.db.get_value("Item Price", {"item_code": upkeep, "selling": 1}, "price_list_rate")), 5)
		with self.assertRaises(frappe.ValidationError):        # another plan's billed item is not a fee
			_plan(fees=[{"charge": ms.SIGN_UP, "amount": 10, "item": plan.item}])
		out = ms.page_overview()
		row = next(p for p in out["plans"] if p.name == plan.name)
		self.assertEqual(row.fees, [{"label": "Period fee", "amount": 5, "charge": ms.EVERY_PERIOD}])

	def test_a_new_plan_price_leaves_one_customers_price_alone(self):
		theirs = frappe.get_doc({"doctype": "Item Price", "item_code": self.plan.item, "customer": self.customer,
			"price_list": "Standard Selling", "price_list_rate": 20}).insert(ignore_permissions=True).name
		self.plan.price = 35
		ms.sync_plan_item(self.plan)
		self.assertEqual(sorted(frappe.get_all("Item Price", filters={"item_code": self.plan.item},
			fields=["customer", "price_list_rate"], as_list=True), key=str), [(self.customer, 20), (None, 35)])
		frappe.delete_doc("Item Price", theirs, ignore_permissions=True)

	def test_the_registration_fee_moves_to_a_sign_up_row_and_bills_the_same(self):
		from ffl_core.patches.membership_registration_fee_to_fees import move

		reg = _item("REG")
		plan = _plan(fee=0)
		old = frappe._dict(name=plan.name, registration_item=reg, registration_fee=100)
		self.assertEqual(move([old, frappe._dict(name=plan.name, registration_item=None, registration_fee=50)]), 1)
		self.assertEqual(move([old]), 0)                         # run twice: one row
		plan.reload()
		self.assertEqual([(f.label, f.charge, f.item, flt(f.amount)) for f in plan.fees],
			[("Registration fee", ms.SIGN_UP, reg, 100)])
		ms.sync_plan_item(plan)                                  # as the item was when it was the registration item
		_m, si = _sell(self.customer, plan.name)
		self.assertEqual([(r.item_code, flt(r.rate)) for r in frappe.get_doc("Sales Invoice", si).items],
			[(plan.item, 30), (reg, 100)])
