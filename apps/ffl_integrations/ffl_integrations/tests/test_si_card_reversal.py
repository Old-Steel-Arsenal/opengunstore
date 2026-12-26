"""Void / refund a card charge on a counter Sales Invoice (payments/si_reversal.py).

Real schema end to end — counter orders, saved-card charges, Payment Entries, credit notes, Journal
Entries, memberships — with only the Payroc client (the gateway) mocked.
"""
from __future__ import annotations

import json as _json
from unittest.mock import patch

import frappe
import requests
from frappe.utils import add_days, flt, nowdate

from ffl_core import membership as ms
from ffl_core.api import manual_order
from ffl_core.setup import membership as membership_setup
from ffl_core.tests.narrow_stubs import before_migrate
from ffl_core.tests.test_membership import _sell
from ffl_integrations.payments import api, saved_cards, si_reversal as rv
from ffl_integrations.payroc.client import PayrocError
from ffl_integrations.tests.site_fixtures import payroc_configured
from ffl_integrations.tests.test_card_on_file import _CardOnFileBase, _payment
from ffl_integrations.tests.test_membership_renewal import _plan

_PAYROC_CONFIGURED = payroc_configured()


def setUpModule():
	_PAYROC_CONFIGURED.start()


def tearDownModule():
	_PAYROC_CONFIGURED.stop()


def _gl(voucher: str) -> dict:
	rows = frappe.db.sql("""select account, sum(debit) d, sum(credit) c from `tabGL Entry`
		where voucher_no=%s and is_cancelled=0 group by account""", voucher, as_dict=True)
	return {r.account: flt(r.d) - flt(r.c) for r in rows}


@patch("ffl_integrations.payroc.adapter.PayrocClient")
class SalesInvoiceCardReversal(_CardOnFileBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		membership_setup.ensure()
		cls.plan = _plan()

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("si_reversal_test")
		self.addCleanup(frappe.db.rollback, save_point="si_reversal_test")

	# ---------------------------------------------------------------- helpers

	def _card(self, cust) -> str:
		return frappe.get_doc({"doctype": saved_cards.SAVED_CARD, "customer": cust, "processor": "payroc",
			"token": "2967530000001234", "merchant_reference": f"t-{frappe.generate_hash(length=10)}",
			"card_summary": "Visa •1111", "card_expiry": "1229", "usage": "UNSCHEDULED", "status": "Active",
			"is_default": 1, "initial_reference": "REF0000001",
			"authorization": saved_cards.card_on_file_offer(cust)["agreement"]}).insert(ignore_permissions=True).name

	def _charged(self, client, si=None, rate=100, ref=None):
		"""A counter order (or *si*) paid in full by a saved-card charge → (si, charge row, amount)."""
		cust = frappe.db.get_value("Sales Invoice", si, "customer") if si else self._customer()
		if not si:
			si, _owed = self._unpaid_order(cust, rate=rate)
		owed = flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount"))
		ref = ref or f"REF-{frappe.generate_hash(length=6)}"
		client.charge_stored_credential.return_value = _payment(ref, owed)
		self.assertTrue(saved_cards.charge_saved_card(si, self._card(cust))["ok"])
		row = frappe.db.get_value(api.TERMINAL_PAYMENT, {"sales_invoice": si, "status": "CHARGED"}, "name")
		return si, row, owed

	def _taxed_invoice(self, rate=100, qty=1, rates=None) -> str:
		"""A submitted invoice for a non-stock item (one line per *rates* entry) with an 8.25% tax row."""
		company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")
		tax = frappe.db.get_value("Account", {"company": company, "account_name": "SIR Sales Tax"}, "name")
		if not tax:
			parent = frappe.db.get_value("Account", {"company": company, "root_type": "Liability", "is_group": 1},
				"name", order_by="lft")
			tax = frappe.get_doc({"doctype": "Account", "account_name": "SIR Sales Tax", "company": company,
				"parent_account": parent, "account_type": "Tax"}).insert(ignore_permissions=True).name
		si = frappe.get_doc({"doctype": "Sales Invoice", "customer": self._customer(), "company": company,
			"items": [{"item_code": "BO-ACC", "qty": qty, "rate": r} for r in (rates or [rate])],
			"taxes": [{"charge_type": "On Net Total", "account_head": tax, "rate": 8.25, "description": "Test tax"}]})
		si.flags.ignore_permissions = True
		si.insert()
		si.submit()
		return si.name

	@staticmethod
	def _row(name):
		return frappe.db.get_value(api.TERMINAL_PAYMENT, name, ["status", "refunded_amount", "reversal_lock",
			"reversal_entry_type", "reversal_entry", "payment_entry"], as_dict=True)

	@staticmethod
	def _outstanding(si):
		return flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount"))

	# ---------------------------------------------------------------- void

	def test_void_same_day_cancels_the_payment(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		client.reverse.return_value = {}
		out = rv.void_sales_invoice_charge(row, "rang the wrong card")
		self.assertTrue(out["ok"])
		client.reverse.assert_called_once()
		r = self._row(row)
		self.assertEqual((r.status, flt(r.refunded_amount), r.reversal_entry_type, r.reversal_lock),
			("VOIDED", amt, "Payment Entry", None))
		self.assertEqual(frappe.db.get_value("Payment Entry", r.payment_entry, "docstatus"), 2)
		self.assertAlmostEqual(self._outstanding(si), amt, 2)

	def test_void_of_an_earlier_days_payment_books_a_journal_entry(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		pe = self._row(row).payment_entry
		frappe.db.set_value("Payment Entry", pe, "posting_date", add_days(nowdate(), -1))
		client.reverse.return_value = {}
		rv.void_sales_invoice_charge(row, "customer changed their mind")
		r = self._row(row)
		self.assertEqual((r.status, r.reversal_entry_type), ("VOIDED", "Journal Entry"))
		self.assertEqual(frappe.db.get_value("Payment Entry", pe, "docstatus"), 1)
		clearing = frappe.db.get_value("Payment Entry", pe, "paid_to")
		debtors = frappe.db.get_value("Sales Invoice", si, "debit_to")
		self.assertEqual(_gl(r.reversal_entry), {debtors: amt, clearing: -amt})
		self.assertAlmostEqual(self._outstanding(si), amt, 2)

	def test_void_refused_by_the_gateway_books_nothing(self, cc):
		client = cc.from_settings.return_value
		si, row, _amt = self._charged(client)
		client.reverse.side_effect = PayrocError("HTTP 409 already settled", outcome_known=True)
		with self.assertRaisesRegex(frappe.ValidationError, "refund it instead"):
			rv.void_sales_invoice_charge(row, "x")
		r = self._row(row)
		self.assertEqual((r.status, flt(r.refunded_amount), r.reversal_lock), ("CHARGED", 0, None))
		self.assertEqual(self._outstanding(si), 0)

	def test_unknown_outcome_locks_until_resolved(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		client.reverse.side_effect = requests.Timeout()
		with self.assertRaisesRegex(frappe.ValidationError, "Resolve card reversal"):
			rv.void_sales_invoice_charge(row, "x")
		self.assertEqual(_json.loads(self._row(row).reversal_lock)["action"], "void")
		client.reverse.reset_mock()
		client.refund.reset_mock()
		for again in (lambda: rv.void_sales_invoice_charge(row, "x"),
				lambda: rv.refund_sales_invoice_charge(row, 1, rv.COLLECT_AGAIN, "x")):
			with self.assertRaisesRegex(frappe.ValidationError, "never confirmed"):
				again()
		client.reverse.assert_not_called()
		client.refund.assert_not_called()
		# Not done after all → unlocked, nothing booked.
		self.assertFalse(rv.resolve_card_reversal(row, 0, "portal shows it still captured")["booked"])
		self.assertEqual((self._row(row).status, self._row(row).reversal_lock), ("CHARGED", None))
		# Locked again; this time the portal shows it voided → booked like an approval.
		client.reverse.side_effect = requests.Timeout()
		with self.assertRaises(frappe.ValidationError):
			rv.void_sales_invoice_charge(row, "x")
		with self.assertRaisesRegex(frappe.ValidationError, "reference"):
			rv.resolve_card_reversal(row, 1, "portal shows VOID")
		self.assertTrue(rv.resolve_card_reversal(row, 1, "portal shows VOID", "PORTAL-1")["booked"])
		self.assertEqual(self._row(row).status, "VOIDED")
		self.assertAlmostEqual(self._outstanding(si), amt, 2)

	def test_a_charge_voided_outside_the_pos_can_be_recorded(self, cc):
		"""Voided on the terminal's own menu: the gateway refuses a second reversal and holds no money any more."""
		client = cc.from_settings.return_value
		client.reverse.side_effect = PayrocError("HTTP 409 already reversed", outcome_known=True)
		client.refund.side_effect = PayrocError("HTTP 400 not refundable", outcome_known=True)
		for status, give_back in (("VOIDED", lambda row, amt: rv.void_sales_invoice_charge(row, "sale called off")),
				("REFUNDED", lambda row, amt: rv.refund_sales_invoice_charge(row, amt, rv.COLLECT_AGAIN, "sale called off"))):
			with self.subTest(status=status):
				si, row, amt = self._charged(client)
				client.retrieve_payment.return_value = {"transactionResult": {"status": "COMPLETE"}}
				with self.assertRaisesRegex(frappe.ValidationError, "refund it instead|nothing was refunded"):
					give_back(row, amt)
				self.assertEqual((self._row(row).status, self._row(row).reversal_lock), ("CHARGED", None))
				client.retrieve_payment.return_value = {"transactionResult": {"status": "VOID"}}
				if status == "REFUNDED":     # a part of it is not what the void gave back
					with self.assertRaisesRegex(frappe.ValidationError, "nothing was refunded"):
						rv.refund_sales_invoice_charge(row, amt / 2, rv.COLLECT_AGAIN, "half")
				give_back(row, amt)
				self.assertEqual(self._row(row).status, status)
				self.assertAlmostEqual(self._outstanding(si), amt, 2)
				self.assertIsNone(manual_order.cancel_order(si, "sale called off")["refund_entry"])
				self.assertAlmostEqual(self._on_account(si), 0, 2)

	# ---------------------------------------------------------------- refund

	def test_partial_return_cent_gap_is_closed_not_doubled(self, cc):
		"""Two lines leave a cent gap after the pro rata split (60 + 25 at 8.25%, $20 back comes to
		$19.99): the correction must close it, not push the credit note to $19.98 and refuse."""
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client, si=self._taxed_invoice(rates=[60, 25]))
		self.assertAlmostEqual(amt, 92.01, 2)
		client.refund.return_value = {"refundReference": "RF-GAP"}
		out = rv.refund_sales_invoice_charge(row, 20.00, rv.RETURN, "one item returned")
		cn = frappe.get_doc("Sales Invoice", out["credit_note"])
		self.assertAlmostEqual(-flt(cn.grand_total), 20.00, 2)
		self.assertAlmostEqual(out["amount"], 20.00, 2)
		self.assertAlmostEqual(client.refund.call_args.kwargs["refund_amount"], 20.00, 2)

	def test_partial_return_refund_credits_pro_rata(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client, si=self._taxed_invoice(100))
		self.assertAlmostEqual(amt, 108.25, 2)
		client.refund.return_value = {"refundReference": "RF-1"}
		out = rv.refund_sales_invoice_charge(row, round(amt / 4, 2), rv.RETURN, "one of four returned")
		cn = frappe.get_doc("Sales Invoice", out["credit_note"])
		# A part of the sale: a credit note naming the invoice, not a quantity return against it.
		self.assertEqual((cn.docstatus, cn.is_return, cn.return_against), (1, 1, None))
		self.assertIn(si, cn.remarks)
		self.assertAlmostEqual(-flt(cn.grand_total), out["amount"], 2)
		self.assertAlmostEqual(out["amount"], amt / 4, delta=0.011)
		self.assertAlmostEqual(client.refund.call_args.kwargs["refund_amount"], out["amount"], 2)
		orig = frappe.get_doc("Sales Invoice", si)
		self.assertGreater(flt(orig.total_taxes_and_charges), 0, "the order must be taxed to test the tax pro rata")
		self.assertAlmostEqual(-flt(cn.total_taxes_and_charges), flt(orig.total_taxes_and_charges) / 4, delta=0.011)
		pe = frappe.get_doc("Payment Entry", out["entry"])
		self.assertEqual((pe.payment_type, pe.docstatus, pe.reference_no, pe.references[0].reference_name),
			("Pay", 1, "RF-1", cn.name))
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", cn.name, "outstanding_amount")), 0, 2)
		r = self._row(row)
		self.assertEqual(r.status, "CHARGED")
		self.assertAlmostEqual(flt(r.refunded_amount), out["amount"], 2)
		# The rest, then nothing left.
		rest = round(amt - out["amount"], 2)
		out2 = rv.refund_sales_invoice_charge(row, rest, rv.COLLECT_AGAIN, "rest")
		self.assertEqual(self._row(row).status, "REFUNDED")
		self.assertAlmostEqual(self._outstanding(si), out2["amount"], 2)
		with self.assertRaisesRegex(frappe.ValidationError, "nothing left"):
			rv.refund_sales_invoice_charge(row, 1, rv.COLLECT_AGAIN, "more")

	def test_collect_again_puts_it_back_on_the_invoice(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		client.refund.return_value = {"refundReference": "RF-2"}
		out = rv.refund_sales_invoice_charge(row, amt, rv.COLLECT_AGAIN, "paying cash instead")
		self.assertEqual(out["entry_type"], "Journal Entry")
		self.assertIsNone(out["credit_note"])
		self.assertAlmostEqual(self._outstanding(si), amt, 2)
		self.assertNotIn(frappe.db.get_value("Sales Invoice", si, "against_income_account"), _gl(out["entry"]))

	def test_refusals_before_the_gateway(self, cc):
		client = cc.from_settings.return_value
		_si, row, amt = self._charged(client)
		with self.assertRaisesRegex(frappe.ValidationError, "left to refund"):
			rv.refund_sales_invoice_charge(row, amt + 1, rv.COLLECT_AGAIN, "x")
		with self.assertRaisesRegex(frappe.ValidationError, "Say why"):
			rv.void_sales_invoice_charge(row, " ")
		with patch.object(frappe, "get_roles", return_value=["Sales User"]), \
				self.assertRaises(frappe.PermissionError):
			rv.void_sales_invoice_charge(row, "x")
		with patch("ffl_integrations.payments.si_reversal._stock_or_book", return_value="it sells stock items"), \
				self.assertRaisesRegex(frappe.ValidationError, "Cancel Order"):
			rv.refund_sales_invoice_charge(row, 1, rv.RETURN, "x")
		with patch("ffl_integrations.payments.api._integration_ready", return_value=False), \
				self.assertRaisesRegex(frappe.ValidationError, "portal"):
			rv.void_sales_invoice_charge(row, "x")
		self.assertIsNone(self._row(row).reversal_lock)
		client.reverse.assert_not_called()
		client.refund.assert_not_called()

	def test_declined_refund_drops_the_draft_credit_note(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		before = frappe.db.count("Sales Invoice", {"return_against": si})
		client.refund.side_effect = PayrocError("HTTP 400 bad request", outcome_known=True)
		with self.assertRaisesRegex(frappe.ValidationError, "nothing was refunded"):
			rv.refund_sales_invoice_charge(row, amt, rv.RETURN, "x")
		self.assertEqual(frappe.db.count("Sales Invoice", {"return_against": si}), before)
		self.assertEqual((self._row(row).status, self._row(row).reversal_lock), ("CHARGED", None))

	def test_unknown_refund_resolved_as_done_submits_the_credit_note(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		client.refund.side_effect = requests.ConnectionError()
		with self.assertRaises(frappe.ValidationError):
			rv.refund_sales_invoice_charge(row, amt, rv.RETURN, "x")
		self.assertEqual(_json.loads(self._row(row).reversal_lock)["refund_type"], rv.RETURN)
		# No draft credit note waits in the books while the outcome is unknown.
		self.assertEqual(frappe.db.count("Sales Invoice", {"return_against": si}), 0)
		out = rv.resolve_card_reversal(row, 1, "portal shows the refund", "PORTAL-RF")
		self.assertEqual(frappe.db.get_value("Sales Invoice", out["credit_note"], "docstatus"), 1)
		self.assertEqual(self._row(row).status, "REFUNDED")

	def test_partial_returns_on_a_multi_unit_line_can_repeat(self, cc):
		client = cc.from_settings.return_value
		si = self._taxed_invoice(rate=3.33, qty=10)
		si, row, amt = self._charged(client, si=si)
		client.refund.return_value = {"refundReference": "RF-Q"}
		first = rv.refund_sales_invoice_charge(row, round(amt / 2, 2), rv.RETURN, "half returned")
		self.assertAlmostEqual(first["amount"], round(amt / 2, 2), 2)
		second = rv.refund_sales_invoice_charge(row, round(amt / 4, 2), rv.RETURN, "price lowered")
		self.assertAlmostEqual(second["amount"], round(amt / 4, 2), 2)
		for out in (first, second):
			self.assertEqual(frappe.db.get_value("Sales Invoice", out["credit_note"], "docstatus"), 1)
		self.assertAlmostEqual(flt(self._row(row).refunded_amount), first["amount"] + second["amount"], 2)

	# ---------------------------------------------------------------- a charge over the balance

	def _overcharged(self, client, cash=60):
		"""An order whose card took the whole total while *cash* was booked on it → (invoice, charge row, total)."""
		cust = self._customer()
		si, owed = self._unpaid_order(cust, rate=100)

		def charge(**kw):
			manual_order._book_payment_entry(frappe.get_doc("Sales Invoice", si), "Cash", cash)
			return _payment(f"REF-{frappe.generate_hash(length=6)}", owed)
		client.charge_stored_credential.side_effect = charge
		with patch("ffl_integrations.payments.api.notify_admins"):
			self.assertTrue(saved_cards.charge_saved_card(si, self._card(cust))["ok"])
		row = frappe.db.get_value(api.TERMINAL_PAYMENT, {"sales_invoice": si, "status": "CHARGED"}, "name")
		self.assertAlmostEqual(self._on_account(si), -cash, 2)
		return si, row, owed

	def _on_account(self, si):
		"""The customer's balance in the ledger: owed to the store above zero, credit below it."""
		return flt(frappe.db.sql("""select sum(debit) - sum(credit) from `tabGL Entry` where is_cancelled = 0
			and party_type = 'Customer' and party = %s""", frappe.db.get_value("Sales Invoice", si, "customer"))[0][0])

	def _credit(self, row):
		return flt(frappe.db.get_value("Payment Entry", self._row(row).payment_entry, "unallocated_amount"))

	def test_void_puts_back_only_what_the_charge_paid_on_the_invoice(self, cc):
		client = cc.from_settings.return_value
		client.reverse.return_value = {}
		for days, entry_type in ((0, "Payment Entry"), (1, "Journal Entry")):
			with self.subTest(entry_type=entry_type):
				si, row, owed = self._overcharged(client)
				frappe.db.set_value("Payment Entry", self._row(row).payment_entry, "posting_date", add_days(nowdate(), -days))
				rv.void_sales_invoice_charge(row, "paid part in cash")
				self.assertEqual((self._row(row).status, self._row(row).reversal_entry_type), ("VOIDED", entry_type))
				self.assertAlmostEqual(self._outstanding(si), owed - 60, 2)
				self.assertAlmostEqual(self._on_account(si), owed - 60, 2)
				if entry_type == "Journal Entry":
					self.assertAlmostEqual(self._credit(row), 0, 2)

	def test_collect_again_gives_the_credit_back_first(self, cc):
		client = cc.from_settings.return_value
		si, row, owed = self._overcharged(client)
		self.assertAlmostEqual(rv.card_charges(si)["charges"][0]["overpaid"], 60, 2)
		client.refund.return_value = {"refundReference": "RF-OVER"}
		rv.refund_sales_invoice_charge(row, 60, rv.COLLECT_AGAIN, "charged too much")
		self.assertAlmostEqual(self._outstanding(si), 0, 2)
		self.assertAlmostEqual(self._on_account(si), 0, 2)
		self.assertAlmostEqual(self._credit(row), 0, 2)
		self.assertAlmostEqual(rv.card_charges(si)["charges"][0]["overpaid"], 0, 2)
		rv.refund_sales_invoice_charge(row, owed - 60, rv.COLLECT_AGAIN, "paying cash instead")
		self.assertAlmostEqual(self._outstanding(si), owed - 60, 2)
		self.assertEqual(self._row(row).status, "REFUNDED")

	# ---------------------------------------------------------------- a charge whose booking failed

	def _unbooked(self, client, si=None):
		"""An order whose card was charged while the booking failed → (invoice, charge row, amount)."""
		cust = frappe.db.get_value("Sales Invoice", si, "customer") if si else self._customer()
		if not si:
			si, _owed = self._unpaid_order(cust, rate=100)
		owed = self._outstanding(si)
		client.charge_stored_credential.return_value = _payment(f"REF-{frappe.generate_hash(length=6)}", owed)
		with patch("ffl_core.api.manual_order.record_payment", side_effect=RuntimeError("books closed")), \
				patch("ffl_integrations.payments.api.notify_admins"), self.assertRaises(frappe.ValidationError):
			saved_cards.charge_saved_card(si, self._card(cust))
		row = frappe.db.get_value(api.TERMINAL_PAYMENT, {"sales_invoice": si, "status": "CHARGED"}, "name")
		self.assertFalse(self._row(row).payment_entry)
		self.assertAlmostEqual(self._outstanding(si), owed, 2)
		return si, row, owed

	def test_giving_back_a_charge_that_was_never_booked_books_nothing(self, cc):
		client = cc.from_settings.return_value
		client.reverse.return_value = {}
		client.refund.return_value = {"refundReference": "RF-NB"}
		for status, give_back, gateway in (
				("VOIDED", lambda row, amt: rv.void_sales_invoice_charge(row, "wrong card"), client.reverse),
				("REFUNDED", lambda row, amt: rv.refund_sales_invoice_charge(
					row, amt, rv.COLLECT_AGAIN, "paying cash"), client.refund)):
			with self.subTest(status=status):
				si, row, owed = self._unbooked(client)
				out = give_back(row, owed)
				gateway.assert_called_once()
				r = self._row(row)
				self.assertEqual((r.status, flt(r.refunded_amount), r.reversal_lock), (status, owed, None))
				self.assertEqual((out["entry_type"], out["entry"], r.reversal_entry), (None, None, None))
				self.assertAlmostEqual(self._outstanding(si), owed, 2)
				self.assertAlmostEqual(self._on_account(si), owed, 2)

	def test_a_charge_whose_entry_was_cancelled_is_not_put_back_twice(self, cc):
		client = cc.from_settings.return_value
		client.reverse.return_value = {}
		si, row, owed = self._charged(client)
		frappe.get_doc("Payment Entry", self._row(row).payment_entry).cancel()
		rv.void_sales_invoice_charge(row, "wrong card")
		self.assertEqual(self._row(row).status, "VOIDED")
		self.assertAlmostEqual(self._outstanding(si), owed, 2)

	def test_a_charge_the_back_office_recorded_by_hand_is_taken_back(self, cc):
		client = cc.from_settings.return_value
		client.reverse.return_value = {}
		si, row, owed = self._unbooked(client)
		manual_order.record_payment(si, api.MODE_OF_PAYMENT_NAME, amount=owed,
			transaction_number=frappe.db.get_value(api.TERMINAL_PAYMENT, row, "unique_reference"))
		self.assertAlmostEqual(self._outstanding(si), 0, 2)
		rv.void_sales_invoice_charge(row, "wrong card")
		self.assertAlmostEqual(self._outstanding(si), owed, 2)
		self.assertAlmostEqual(self._on_account(si), owed, 2)

	def test_only_the_rest_of_an_unbooked_charge_is_booked_after_a_part_went_back(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-NB2"}
		si, row, owed = self._unbooked(client)
		rv.refund_sales_invoice_charge(row, 30, rv.COLLECT_AGAIN, "paying part in cash")
		self.assertAlmostEqual(self._outstanding(si), owed, 2)
		self.assertTrue(api._record_unbooked_charge(si)["already"])
		self.assertAlmostEqual(self._outstanding(si), 30, 2)
		self.assertAlmostEqual(self._on_account(si), 30, 2)

	def test_a_return_books_the_charge_before_paying_the_credit_note_out_of_it(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-NB3"}
		si, row, owed = self._unbooked(client, si=self._taxed_invoice(100))
		out = rv.refund_sales_invoice_charge(row, owed, rv.RETURN, "returned")
		self.assertTrue(self._row(row).payment_entry)
		self.assertAlmostEqual(self._outstanding(out["credit_note"]), 0, 2)
		self.assertAlmostEqual(self._on_account(si), 0, 2)

	# ---------------------------------------------------------------- memberships

	def test_membership_invoice_needs_the_membership_ended(self, cc):
		client = cc.from_settings.return_value
		cust = self._customer()
		m, si = _sell(cust, self.plan, start=nowdate())
		si, row, amt = self._charged(client, si=si)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "status"), ms.ACTIVE)
		for call in (lambda: rv.void_sales_invoice_charge(row, "x"),
				lambda: rv.refund_sales_invoice_charge(row, amt, rv.RETURN, "x"),
				lambda: rv.refund_sales_invoice_charge(row, amt, rv.COLLECT_AGAIN, "x")):
			with self.assertRaisesRegex(frappe.ValidationError, "membership"):
				call()
		client.refund.assert_not_called()
		ms.cancel_membership(m, "test", end_now=1, refund_amount=0)
		client.refund.return_value = {"refundReference": "RF-M"}
		out = rv.refund_sales_invoice_charge(row, amt, rv.RETURN, "membership refunded")
		cn = frappe.get_doc("Sales Invoice", out["credit_note"])
		self.assertTrue(all(not i.enable_deferred_revenue for i in cn.items))
		self.assertEqual(self._row(row).status, "REFUNDED")

	def _ended_with_refund(self, client, refund):
		"""A membership paid by card, then ended today with *refund* credited → (invoice, charge row, credit note)."""
		m, si = _sell(self._customer(), self.plan, start=nowdate())
		si, row, _amt = self._charged(client, si=si)
		ms.cancel_membership(m, "moving", when=ms.END_NOW, refund_amount=refund)
		return si, row, frappe.db.get_value("Sales Invoice", {"return_against": si, "docstatus": 1}, "name")

	@staticmethod
	def _credit_notes(si):
		return frappe.get_all("Sales Invoice", filters={"is_return": 1, "docstatus": 1,
			"customer": frappe.db.get_value("Sales Invoice", si, "customer")}, pluck="name")

	@staticmethod
	def _customer_balance(si):
		return flt(frappe.db.sql("""select sum(debit) - sum(credit) from `tabGL Entry` where is_cancelled = 0
			and party_type = 'Customer' and party = %s""", frappe.db.get_value("Sales Invoice", si, "customer"))[0][0])

	def test_card_refund_pays_out_the_credit_note_ending_the_membership_made(self, cc):
		client = cc.from_settings.return_value
		si, row, note = self._ended_with_refund(client, 50)
		self.assertAlmostEqual(self._customer_balance(si), -50, 2)      # owed to the customer
		client.refund.return_value = {"refundReference": "RF-M1"}
		first = rv.refund_sales_invoice_charge(row, 20, rv.RETURN, "part now")
		self.assertAlmostEqual(self._outstanding(note), -30, 2)
		with self.assertRaisesRegex(frappe.ValidationError, note):      # more than the credit note still owes
			rv.refund_sales_invoice_charge(row, 50, rv.RETURN, "too much")
		self.assertEqual(client.refund.call_count, 1)
		self.assertIsNone(self._row(row).reversal_lock)
		second = rv.refund_sales_invoice_charge(row, 30, rv.RETURN, "the rest")
		self.assertEqual({first["credit_note"], second["credit_note"], *self._credit_notes(si)}, {note})
		self.assertAlmostEqual(self._outstanding(note), 0, 2)
		self.assertAlmostEqual(self._customer_balance(si), 0, 2)
		self.assertAlmostEqual(flt(self._row(row).refunded_amount), 50, 2)
		# Nothing is owed on that credit note any more: a further refund makes its own.
		self.assertNotEqual(rv.refund_sales_invoice_charge(row, 10, rv.RETURN, "goodwill")["credit_note"], note)

	def test_a_refund_confirmed_in_the_portal_pays_the_open_credit_note_too(self, cc):
		client = cc.from_settings.return_value
		si, row, note = self._ended_with_refund(client, 50)
		client.refund.side_effect = requests.ConnectionError()
		with self.assertRaises(frappe.ValidationError):
			rv.refund_sales_invoice_charge(row, 50, rv.RETURN, "x")
		out = rv.resolve_card_reversal(row, 1, "portal shows the refund", "PORTAL-M")
		self.assertEqual((out["credit_note"], self._credit_notes(si)), (note, [note]))
		self.assertAlmostEqual(self._customer_balance(si), 0, 2)

	# ---------------------------------------------------------------- form + reconcile

	def test_card_charges_lists_what_can_be_given_back(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		out = rv.card_charges(si)
		self.assertEqual([(c["name"], c["left"], c["can_void"]) for c in out["charges"]], [(row, amt, True)])
		client.reverse.return_value = {}
		rv.void_sales_invoice_charge(row, "x")
		self.assertEqual(rv.card_charges(si)["charges"], [])

	def test_reconcile_reads_the_refunded_amount(self, cc):
		from ffl_integrations.payroc import reconcile

		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		client.refund.return_value = {"refundReference": "RF-R"}
		rv.refund_sales_invoice_charge(row, 10, rv.COLLECT_AGAIN, "x")
		ref = frappe.db.get_value(api.TERMINAL_PAYMENT, row, "unique_reference")
		since = frappe.utils.get_datetime(add_days(nowdate(), -1))
		got = {c.ref: c for c in reconcile._captured_charges(since)}
		self.assertAlmostEqual(flt(got[ref].refunded_amount), 10, 2)

	# ---------------------------------------------------------------- Cancel Order and Edit on a card-paid order

	def _edit(self, si, rate=None, **kw):
		payload = manual_order.get_order_for_edit(si)["payload"]
		if rate is not None:
			payload["items"][0]["rate"] = rate
		return manual_order.update_order(si, payload, **kw)

	def test_cancel_order_never_records_a_card_refund_nobody_sent(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		with self.assertRaisesRegex(frappe.ValidationError, "Card refund"):
			manual_order.cancel_order(si, "changed their mind", refund_mode=api.MODE_OF_PAYMENT_NAME,
				refund_reference="TYPED-1")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)
		client.refund.return_value = {"refundReference": "RF-CO"}
		rv.refund_sales_invoice_charge(row, amt, rv.COLLECT_AGAIN, "order cancelled")
		out = manual_order.cancel_order(si, "changed their mind")
		self.assertIsNone(out["refund_entry"])
		self.assertEqual(self._row(row).status, "REFUNDED")
		self.assertAlmostEqual(self._on_account(si), 0, 2)

	def test_a_refund_made_in_the_portal_is_recorded_and_never_sent_again(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		with self.assertRaisesRegex(frappe.ValidationError, "portal"):
			manual_order.cancel_order(si, "changed their mind", refund_mode=api.MODE_OF_PAYMENT_NAME)

		def record(amount, reference):
			return rv.refund_sales_invoice_charge(row, amount, rv.COLLECT_AGAIN, "portal shows it", portal_reference=reference)
		for amount, reference, refusal in ((40, "4111 1111 1111 1111", "card number"), (amt + 1, "PRT-1", "left to refund"),
				(40, frappe.db.get_value(api.TERMINAL_PAYMENT, row, "unique_reference"), "already recorded")):
			with self.assertRaisesRegex(frappe.ValidationError, refusal):
				record(amount, reference)
		with patch.object(frappe, "get_roles", return_value=["Sales User"]), self.assertRaises(frappe.PermissionError):
			record(40, "PRT-1")
		first = record(40, "PRT-1")
		self.assertEqual(frappe.db.get_value("Journal Entry", first["entry"], "cheque_no"), "PRT-1")
		with self.assertRaisesRegex(frappe.ValidationError, "already recorded"):
			record(40, "PRT-1")
		# The processor switched off changes nothing: the money is back already.
		with patch("ffl_integrations.payments.api._integration_ready", return_value=False):
			record(amt - 40, "PRT-2")
		client.refund.assert_not_called()
		self.assertEqual(self._row(row).status, "REFUNDED")
		self.assertIsNone(manual_order.cancel_order(si, "changed their mind")["refund_entry"])
		self.assertAlmostEqual(self._on_account(si), 0, 2)

	def test_card_money_of_a_cancelled_invoice_can_still_go_back_to_the_card(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-LATE"}
		si, row, amt = self._charged(client)
		frappe.get_doc("Sales Invoice", si).cancel()
		self.assertAlmostEqual(self._on_account(si), -amt, 2)
		out = rv.card_charges(si)
		self.assertEqual([(c["name"], c["left"]) for c in out["charges"]], [(row, amt)])
		with self.assertRaisesRegex(frappe.ValidationError, "cancelled"):
			rv.refund_sales_invoice_charge(row, 40, rv.RETURN, "customer called")
		rv.refund_sales_invoice_charge(row, 40, rv.COLLECT_AGAIN, "customer called")
		self.assertAlmostEqual(self._on_account(si), 40 - amt, 2)
		self.assertAlmostEqual(rv.card_charges(si)["charges"][0]["left"], amt - 40, 2)
		rv.refund_sales_invoice_charge(row, amt - 40, rv.COLLECT_AGAIN, "customer called")
		self.assertAlmostEqual(self._on_account(si), 0, 2)
		self.assertEqual((self._row(row).status, rv.card_charges(si)["charges"]), ("REFUNDED", []))

	def test_cancelling_an_overcharged_order_names_all_the_card_has_to_get_back(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-OV"}
		si, row, owed = self._overcharged(client)
		with self.assertRaisesRegex(frappe.ValidationError, f"{owed:.2f}"):
			manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME)
		rv.refund_sales_invoice_charge(row, owed, rv.COLLECT_AGAIN, "order cancelled")
		out = manual_order.cancel_order(si, "x", refund_mode="Cash")
		self.assertAlmostEqual(out["refunded_amount"], 60, 2)
		self.assertAlmostEqual(self._on_account(si), 0, 2)

	def test_card_order_refunded_in_cash_leaves_nothing_for_the_card(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		out = manual_order.cancel_order(si, "changed their mind", refund_mode="Cash")
		self.assertAlmostEqual(out["refunded_amount"], amt, 2)
		self.assertAlmostEqual(self._on_account(si), 0, 2)
		self.assertAlmostEqual(self._credit(row), 0, 2)
		open_items = frappe.db.sql("""select against_voucher_no, sum(amount) from `tabPayment Ledger Entry`
			where delinked = 0 and party = %s group by against_voucher_no having abs(sum(amount)) > 0.005""",
			frappe.db.get_value("Sales Invoice", si, "customer"))
		self.assertEqual(open_items, ())
		self.assertEqual(rv.card_charges(si)["charges"], [])
		with self.assertRaisesRegex(frappe.ValidationError, "nothing left"):
			rv.refund_sales_invoice_charge(row, amt, rv.COLLECT_AGAIN, "again")
		client.refund.assert_not_called()

	def test_a_refund_recorded_before_receipts_were_matched_is_not_given_again(self, cc):
		client = cc.from_settings.return_value
		si, row, amt = self._charged(client)
		doc = frappe.get_doc("Sales Invoice", si)
		doc.cancel()
		manual_order._refund_payment_entry(doc, amt, "Cash", None, "before matching")
		self.assertAlmostEqual(self._credit(row), amt, 2)
		self.assertEqual(rv.card_charges(si)["charges"], [])

	def test_a_card_refund_made_outside_the_pos_needs_its_reference_and_day(self, cc):
		cust = self._customer()
		yesterday = add_days(nowdate(), -1)
		for taken_here in (False, True):
			with self.subTest(taken_here=taken_here):
				if taken_here:   # its processor was switched off since: the portal is the only way
					si, _row, _amt = self._charged(cc.from_settings.return_value)
				else:            # a Virtual Terminal payment: no charge of ours on it
					si, _owed = self._unpaid_order(cust)
					manual_order.record_payment(si, api.MODE_OF_PAYMENT_NAME, transaction_number="VT-1")
				frappe.db.set_value("Sales Invoice", si, "posting_date", add_days(nowdate(), -3))
				with patch("ffl_integrations.payments.api._integration_ready", return_value=False):
					with self.assertRaisesRegex(frappe.ValidationError, "approval code"):
						manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME)
					for day in (add_days(nowdate(), 1), add_days(nowdate(), -4)):
						with self.assertRaisesRegex(frappe.ValidationError, "day the refund was made"):
							manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME,
								refund_reference="PORTAL-RF", refunded_on=day)
					out = manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME,
						refund_reference="PORTAL-RF", refunded_on=yesterday)
				self.assertEqual(frappe.db.get_value("Payment Entry", out["refund_entry"],
					["reference_no", "posting_date"]), ("PORTAL-RF", frappe.utils.getdate(yesterday)))
				self.assertAlmostEqual(self._on_account(si), 0, 2)
				self.assertEqual(rv.card_charges(si)["charges"], [])

	def test_edit_carries_what_is_left_after_a_collect_again(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-CARRY"}
		si, row, amt = self._charged(client)
		rv.refund_sales_invoice_charge(row, 20, rv.COLLECT_AGAIN, "paying 20 in cash")
		out = self._edit(si)
		self.assertAlmostEqual(out["carried_amount"], amt - 20, 2)
		self.assertAlmostEqual(out["outstanding"], 20, 2)
		self.assertIsNone(out["refund_entry"])
		self.assertAlmostEqual(self._on_account(si), 20, 2)
		self.assertAlmostEqual(self._credit(row), 0, 2)

	def test_the_charge_follows_an_edit_and_can_still_go_back(self, cc):
		from ffl_integrations.payroc import ledger, reconcile

		client = cc.from_settings.return_value
		client.reverse.return_value = {}
		si, row, amt = self._charged(client)
		first = self._edit(si)["sales_invoice"]
		second = self._edit(first)["sales_invoice"]
		self.assertEqual(rv.card_charges(si)["charges"], [])
		self.assertEqual([(c["name"], c["left"], c["can_void"]) for c in rv.card_charges(second)["charges"]],
			[(row, amt, True)])
		# The gateway's orderId names the first invoice for good.
		self.assertEqual(ledger._pos_by_order(f"{si}-A2").name, second)
		since = frappe.utils.get_datetime(add_days(nowdate(), -1))
		self.assertIn(second, [c.name for c in reconcile._captured_charges(since)])
		rv.void_sales_invoice_charge(row, "changed their mind")
		self.assertAlmostEqual(self._outstanding(second), amt, 2)
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, row, "sales_invoice"), second)
		third = self._edit(second)
		self.assertAlmostEqual(third["outstanding"], amt, 2)
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, row, "sales_invoice"), third["sales_invoice"])

	def test_an_edit_refunded_in_cash_leaves_the_card_only_the_new_total(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-REST"}
		si, row, _amt = self._charged(client)
		out = self._edit(si, rate=60, refund_mode="Cash")
		new = self._edit(out["sales_invoice"])["sales_invoice"]
		charge = rv.card_charges(new)["charges"][0]
		self.assertAlmostEqual(charge["left"], out["grand_total"], 2)
		self.assertEqual((charge["overpaid"], charge["can_void"]), (0, False))
		with self.assertRaisesRegex(frappe.ValidationError, "left to refund"):
			rv.refund_sales_invoice_charge(row, out["grand_total"] + 1, rv.COLLECT_AGAIN, "x")
		rv.refund_sales_invoice_charge(row, out["grand_total"], rv.COLLECT_AGAIN, "x")
		self.assertAlmostEqual(self._on_account(new), out["grand_total"], 2)
		self.assertAlmostEqual(self._outstanding(new), out["grand_total"], 2)

	def test_patch_moves_charges_stranded_by_earlier_edits(self, cc):
		from ffl_integrations.patches import move_card_payments_to_the_replacing_invoice as patch_module

		client = cc.from_settings.return_value
		rows = {}
		for case, kw in (("same total", {}), ("part refunded", {"rate": 60, "refund_mode": "Cash"})):
			si, row, _amt = self._charged(client)
			rows[case] = (row, si, self._edit(si, **kw)["sales_invoice"])
			frappe.db.set_value(api.TERMINAL_PAYMENT, row, {"sales_invoice": si, "origin_invoice": None})
		cancelled, stays, _amt = self._charged(client)
		frappe.get_doc("Sales Invoice", cancelled).cancel()
		live, live_row, _amt = self._charged(client)
		patch_module.execute()
		patch_module.execute()
		at = lambda row: frappe.db.get_value(api.TERMINAL_PAYMENT, row, ["sales_invoice", "origin_invoice"])  # noqa: E731
		row, old, new = rows["same total"]
		self.assertEqual(at(row), (new, old))
		row, old, _new = rows["part refunded"]
		self.assertEqual(at(row), (old, None))
		self.assertEqual((at(stays)[0], at(live_row)[0]), (cancelled, live))

	def _part_returned(self, client):
		"""A $200 service order (+ tax) paid by card, then $100 of it given back as a Return."""
		client.refund.return_value = {"refundReference": f"RF-{frappe.generate_hash(length=6)}"}
		si, row, amt = self._charged(client, rate=200)
		note = rv.refund_sales_invoice_charge(row, 100, rv.RETURN, "price lowered")["credit_note"]
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, row, "credit_notes"), note)
		return si, row, amt, note

	def _assert_undone(self, si, notes):
		"""Nothing of the sale is left in the books: no revenue, no tax, no balance, no credit note."""
		self.assertEqual([_gl(d) for d in (si, *notes)], [{}] * (1 + len(notes)))
		self.assertEqual({frappe.db.get_value("Sales Invoice", d, "docstatus") for d in (si, *notes)}, {2})
		self.assertAlmostEqual(self._on_account(si), 0, 2)
		self.assertEqual(rv.card_charges(si)["charges"], [])

	def test_cancel_after_a_card_return_refunds_only_the_rest(self, cc):
		client = cc.from_settings.return_value
		si, row, amt, note = self._part_returned(client)
		out = manual_order.cancel_order(si, "changed their mind", refund_mode="Cash")
		self.assertAlmostEqual(out["refunded_amount"], amt - 100, 2)
		self._assert_undone(si, [note])
		# A deposit: the queue says what a cancel still refunds.
		cust = self._customer()
		si, _owed = self._unpaid_order(cust, rate=200)
		client.charge_stored_credential.return_value = _payment("REF-DEP", 150)
		saved_cards.charge_saved_card(si, self._card(cust), amount=150)
		row = frappe.db.get_value(api.TERMINAL_PAYMENT, {"sales_invoice": si}, "name")
		note = rv.refund_sales_invoice_charge(row, 100, rv.RETURN, "price lowered")["credit_note"]
		queued = next(r for r in manual_order.list_pending_dispositions() if r["sales_invoice"] == si)
		self.assertEqual((queued["paid_total"], queued["refund_due"]), (150, 50))
		self.assertAlmostEqual(manual_order.cancel_order(si, "x", refund_mode="Cash")["refunded_amount"], 50, 2)
		self._assert_undone(si, [note])

	def test_cancel_after_everything_went_back_to_the_card_refunds_nothing(self, cc):
		client = cc.from_settings.return_value
		si, row, amt, note = self._part_returned(client)
		with self.assertRaisesRegex(frappe.ValidationError, f"{amt - 100:.2f}"):
			manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME)
		rest = rv.refund_sales_invoice_charge(row, 50, rv.RETURN, "more")["credit_note"]
		rv.refund_sales_invoice_charge(row, amt - 150, rv.COLLECT_AGAIN, "order cancelled")
		out = manual_order.cancel_order(si, "x")
		self.assertEqual((out["refund_entry"], out["refunded_amount"]), (None, 0))
		self._assert_undone(si, [note, rest])
		# A sale returned whole is a return against the invoice; it does not hold the cancel either.
		si, row, amt = self._charged(client)
		whole = rv.refund_sales_invoice_charge(row, amt, rv.RETURN, "all of it")["credit_note"]
		self.assertIsNone(manual_order.cancel_order(si, "x")["refund_entry"])
		self._assert_undone(si, [whole])

	def test_a_part_returned_order_refunded_in_the_portal_reads_as_refunded_in_full(self, cc):
		from ffl_integrations.payroc import ledger, reconcile

		client = cc.from_settings.return_value
		si, row, amt, _note = self._part_returned(client)
		with patch("ffl_integrations.payments.api._integration_ready", return_value=False):
			manual_order.cancel_order(si, "x", refund_mode=api.MODE_OF_PAYMENT_NAME, refund_reference="PORTAL-1")
		ref = frappe.db.get_value(api.TERMINAL_PAYMENT, row, "unique_reference")
		since = frappe.utils.get_datetime(add_days(nowdate(), -1))
		charge = next(c for c in reconcile._captured_charges(since) if c.ref == ref)
		self.assertAlmostEqual(charge.refunded_amount, amt, 2)
		self.assertAlmostEqual(ledger._pos_refunded("Sales Invoice", si), amt, 2)

	def test_an_order_with_a_card_return_is_not_edited(self, cc):
		from ffl_integrations.patches import record_credit_notes_of_card_refunds as patch_module

		si, row, _amt, note = self._part_returned(cc.from_settings.return_value)
		# A refund from before the field existed is filled in by the patch.
		frappe.db.set_value(api.TERMINAL_PAYMENT, row, "credit_notes", None)
		patch_module.execute()
		with self.assertRaisesRegex(frappe.ValidationError, note):
			manual_order.get_order_for_edit(si)

	def test_the_patches_find_the_card_return_of_an_order_edited_before_the_upgrade(self, cc):
		"""The charge moves to the replacing invoice; its credit note still names the first one."""
		from ffl_integrations.patches import move_card_payments_to_the_replacing_invoice as move_module
		from ffl_integrations.patches import record_credit_notes_of_card_refunds as notes_module

		si, row, amt, note = self._part_returned(cc.from_settings.return_value)
		frappe.db.set_value(api.TERMINAL_PAYMENT, row, "credit_notes", None)
		with patch.object(manual_order, "_card_returns", return_value={}):     # no such refusal before the upgrade
			new = self._edit(si)["sales_invoice"]
		frappe.db.set_value(api.TERMINAL_PAYMENT, row, {"sales_invoice": si, "origin_invoice": None})
		move_module.execute()
		notes_module.execute()
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, row, ["sales_invoice", "origin_invoice", "credit_notes"]),
			(new, si, note))
		out = manual_order.cancel_order(new, "changed their mind", refund_mode="Cash")
		self.assertAlmostEqual(out["refunded_amount"], amt - 100, 2)
		self._assert_undone(new, [note])

	def test_a_card_return_made_while_the_upgrade_runs_is_booked(self, cc):
		"""The new code serves until `bench migrate` adds the charge record's new columns."""
		from ffl_integrations.patches import record_credit_notes_of_card_refunds as patch_module
		from ffl_integrations.payroc import ledger

		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-UPGRADE"}
		si, row, amt = self._charged(client, rate=200)
		with before_migrate("credit_notes", "origin_invoice"):
			note = rv.refund_sales_invoice_charge(row, 100, rv.RETURN, "price lowered")["credit_note"]
			self.assertIsInstance(manual_order.list_pending_dispositions(), list)
			for change in (lambda: manual_order.cancel_order(si, "x", refund_mode="Cash"),
					lambda: manual_order.get_order_for_edit(si)):
				with self.assertRaisesRegex(frappe.ValidationError, "being updated"):
					change()
			self.assertEqual(ledger._pos_by_order(f"{si}-A2").name, si)
		self.assertEqual((flt(self._row(row).refunded_amount), self._row(row).reversal_lock), (100, None))
		patch_module.execute()
		self.assertAlmostEqual(manual_order.cancel_order(si, "x", refund_mode="Cash")["refunded_amount"], amt - 100, 2)
		self._assert_undone(si, [note])

	def test_a_lower_total_on_a_card_order_goes_through_card_refund(self, cc):
		client = cc.from_settings.return_value
		client.refund.return_value = {"refundReference": "RF-LOWER"}
		si, row, amt = self._charged(client)
		frappe.db.savepoint("lower_total")
		with self.assertRaisesRegex(frappe.ValidationError, f"{si}.*Card refund"):
			self._edit(si, rate=60, refund_mode=api.MODE_OF_PAYMENT_NAME, refund_reference="TYPED-2")
		frappe.db.rollback(save_point="lower_total")
		back = flt(amt * 0.4, 2)
		rv.refund_sales_invoice_charge(row, back, rv.COLLECT_AGAIN, "price lowered")
		out = self._edit(si, rate=60)
		self.assertAlmostEqual(out["outstanding"], 0, 2)
		self.assertAlmostEqual(out["carried_amount"], amt - back, 2)
		self.assertIsNone(out["refund_entry"])
		self.assertAlmostEqual(self._on_account(si), 0, 2)
