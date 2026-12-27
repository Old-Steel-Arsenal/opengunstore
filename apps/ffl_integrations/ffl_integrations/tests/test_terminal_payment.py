"""Terminal card payment against a counter Sales Invoice (Create Order / Pending
Order → Record Payment): charge → poll → Payment Entry, with the gateway mocked
at the PayrocClient boundary. The invoice is a real unpaid counter order so the
ledger half (record_payment) runs for real."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from ffl_core.api import manual_order
from ffl_core.tests.narrow_stubs import answer_only, doctype_is
from ffl_core.tests.test_build_order import BuildOrderMixin
from ffl_integrations.payments import api
from ffl_integrations.tests.site_fixtures import ensure_credit_card_mop_account, payroc_configured


# These tests stand in for a store whose Payroc is configured (the test site holds no key).
_PAYROC_CONFIGURED = payroc_configured()


def setUpModule():
	_PAYROC_CONFIGURED.start()


def tearDownModule():
	_PAYROC_CONFIGURED.stop()

PAYMENT_HREF = "https://x/merchant/api/v1/transaction/payments/REF-TP-1"


def _approved(client, *, amount, ref="REF-TP-1", code="OK1"):
	client.poll_payment_instruction.return_value = {"status": "COMPLETED",
		"links": [{"rel": "payment", "href": PAYMENT_HREF}]}
	client.payment_link.return_value = PAYMENT_HREF
	client.retrieve_payment.return_value = {"uniqueReference": ref,
		"customerAccount": {"cardType": "Visa", "maskedPan": "****1111"},
		"transactionResult": {"resultCode": "A", "approvalCode": code,
			"authorizedAmount": amount}}


def _declined(client):
	client.poll_payment_instruction.return_value = {"status": "COMPLETED",
		"links": [{"rel": "payment", "href": PAYMENT_HREF}]}
	client.payment_link.return_value = PAYMENT_HREF
	client.retrieve_payment.return_value = {"uniqueReference": "REF-DECL",
		"transactionResult": {"resultCode": "D", "resultMessage": "Declined"}}


@patch("ffl_integrations.payments.api._integration_ready", return_value=True)
@patch("ffl_integrations.payments.api._check_perm")
@patch("ffl_integrations.payroc.adapter.PayrocClient")
class TerminalPaymentTest(BuildOrderMixin, FrappeTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		# A fresh CI site's "Credit Card" Mode of Payment has no account for the
		# test company; the Payment Entry the approval books needs one.
		ensure_credit_card_mop_account()

	def _unpaid_order(self, rate=100):
		out = manual_order.create_order({
			"buyer_type": "individual", "customer": self._indiv("TP Card Buyer"),
			"dispose_now": 0, "payment_received": 0,
			"items": [{"item_code": "BO-ACC", "qty": 1, "rate": rate, "serials": []}],
		})
		return out["sales_invoice"], flt(out["outstanding"])

	def _records(self, si):
		return frappe.get_all(api.TERMINAL_PAYMENT, filters={"sales_invoice": si},
			fields=["name", "status", "amount", "instruction_id", "unique_reference",
				"payment_entry", "approval_code"], order_by="creation asc")

	def _start(self, client, si, amount=None, iid="PI-TP-1"):
		client.create_payment_instruction.return_value = {
			"paymentInstructionId": iid, "status": "IN_PROGRESS"}
		return api.charge_sales_invoice(si, amount=amount)

	# --- card taken off the terminal (Virtual Terminal) --------------------

	def test_create_order_card_off_terminal_needs_its_code_while_terminal_live(self, cc, _p, _r):
		"""Create Order with "Charge via Terminal" unticked marks the card paid
		without the A80 — with the terminal live it was run on the Virtual
		Terminal, so it needs the approval code record_payment would."""
		payload = {"buyer_type": "individual", "customer": self._indiv("TP VT Buyer"),
			"dispose_now": 0, "payment_received": 1, "mode_of_payment": api.MODE_OF_PAYMENT_NAME,
			"items": [{"item_code": "BO-ACC", "qty": 1, "rate": 100, "serials": []}]}
		with patch("ffl_integrations.integration_gate.payroc_ready", return_value=True):
			with self.assertRaises(frappe.ValidationError) as ctx:
				manual_order.create_order(dict(payload))
			self.assertIn("virtual terminal", str(ctx.exception).lower())
			out = manual_order.create_order(dict(payload, transaction_number="APPR 7788"))
		si = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual([p.reference_no for p in si.payments if flt(p.amount)], ["APPR 7788"])
		cc.from_settings.return_value.create_payment_instruction.assert_not_called()

	# --- charge -----------------------------------------------------------

	def test_charge_records_the_instruction_for_the_whole_balance(self, cc, _p, _r):
		si, outstanding = self._unpaid_order()
		out = self._start(cc.from_settings.return_value, si)
		self.assertEqual(out["instruction_id"], "PI-TP-1")
		self.assertEqual(out["amount"], outstanding)
		kw = cc.from_settings.return_value.create_payment_instruction.call_args.kwargs
		self.assertEqual(kw["amount"], outstanding)
		self.assertEqual(kw["order_id"], si)
		rec = self._records(si)
		self.assertEqual([(r.status, r.amount, r.instruction_id) for r in rec],
			[("IN_PROGRESS", outstanding, "PI-TP-1")])

	def test_charge_refuses_more_than_the_balance_and_zero(self, cc, _p, _r):
		si, outstanding = self._unpaid_order()
		with self.assertRaises(frappe.ValidationError):
			api.charge_sales_invoice(si, amount=outstanding + 5)
		with self.assertRaises(frappe.ValidationError):
			api.charge_sales_invoice(si, amount=0)
		self.assertEqual(self._records(si), [])

	def test_charge_reuses_an_in_flight_instruction(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		client.poll_payment_instruction.return_value = {"status": "IN_PROGRESS"}
		again = api.charge_sales_invoice(si)
		self.assertEqual(again["instruction_id"], "PI-TP-1")
		self.assertEqual(client.create_payment_instruction.call_count, 1)

	def test_charge_settles_an_unrecorded_approval_instead_of_a_second_charge(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding)
		res = api.charge_sales_invoice(si)
		self.assertTrue(res["ok"] and res.get("already"))
		self.assertEqual(client.create_payment_instruction.call_count, 1)
		self.assertTrue(res["payment_entry"])
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0)

	def test_charge_after_a_decline_starts_a_fresh_instruction(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		_declined(client)
		client.create_payment_instruction.return_value = {
			"paymentInstructionId": "PI-TP-2", "status": "IN_PROGRESS"}
		out = api.charge_sales_invoice(si)
		self.assertEqual(out["instruction_id"], "PI-TP-2")
		self.assertEqual([r.status for r in self._records(si)], ["DECLINED", "IN_PROGRESS"])

	def test_second_card_carries_its_own_order_id(self, cc, _p, _r):
		"""Payroc refuses a second payment instruction on an orderId whose sale
		already went through ("Order has already been processed"), so the card for
		a balance must go out under its own id — card 1 keeps the bare invoice
		name."""
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si, amount=40)
		self.assertEqual(
			client.create_payment_instruction.call_args.kwargs["order_id"], si)
		_approved(client, amount=40)
		api.poll_sales_invoice_charge(si, "PI-TP-1")

		self._start(client, si, amount=outstanding - 40, iid="PI-TP-2")
		self.assertEqual(
			client.create_payment_instruction.call_args.kwargs["order_id"], f"{si}-A2")

	def test_the_invoice_lock_is_the_first_read_of_its_transaction(self, cc, _p, _r):
		"""A request that waited for the lock must see the charge the other one started: any read before
		the lock would pin an older snapshot (REPEATABLE READ)."""
		si, _ = self._unpaid_order()
		events, real = [], frappe.db.get_value

		def spy(*args, **kwargs):
			events.append("lock" if kwargs.get("for_update") else "read")
			return real(*args, **kwargs)
		with patch.object(api, "_safe_commit", side_effect=lambda: events.append("commit")), \
				answer_only("frappe.db.get_value", doctype_is("Sales Invoice"), side_effect=spy):
			self._start(cc.from_settings.return_value, si)
		self.assertEqual(events[events.index("lock") - 1], "commit")

	def test_charge_is_inert_when_the_integration_is_off(self, cc, _p, ready):
		ready.return_value = False
		self.assertEqual(api.charge_sales_invoice("SINV-nope"), {"skip": True})

	# --- poll -------------------------------------------------------------

	def test_deposit_approval_books_a_payment_entry_and_leaves_the_balance(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si, amount=40)
		_approved(client, amount=40)
		res = api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertTrue(res["ok"])
		self.assertEqual(res["amount"], 40)
		self.assertEqual(res["unique_reference"], "REF-TP-1")
		self.assertFalse(res["paid"])
		self.assertAlmostEqual(res["outstanding"], outstanding - 40, places=2)
		rec = self._records(si)[0]
		self.assertEqual((rec.status, rec.amount, rec.approval_code), ("CHARGED", 40, "OK1"))
		pe = frappe.get_doc("Payment Entry", rec.payment_entry)
		self.assertEqual(pe.docstatus, 1)
		self.assertEqual(pe.mode_of_payment, api.MODE_OF_PAYMENT_NAME)
		self.assertEqual(pe.reference_no, "REF-TP-1")
		self.assertEqual(flt(pe.paid_amount), 40)
		self.assertAlmostEqual(flt(frappe.db.get_value(
			"Sales Invoice", si, "outstanding_amount")), outstanding - 40, places=2)

	def test_approval_without_a_gateway_reference_still_books(self, cc, _p, _r):
		"""record_payment demands a reference for a card while the terminal is
		live; a captured charge whose payment came back with no uniqueReference
		must still book — against its approval code (what the batch shows), or
		the terminal record's name when even that is missing — never strand."""
		client = cc.from_settings.return_value
		for iid, code, expect_code in (("PI-TP-1", "OK7", True), ("PI-TP-2", "", False)):
			with self.subTest(code=code):
				si, outstanding = self._unpaid_order()
				self._start(client, si, iid=iid)
				_approved(client, amount=outstanding, ref="", code=code)
				with patch("ffl_integrations.integration_gate.payroc_ready", return_value=True):
					res = api.poll_sales_invoice_charge(si, iid)
				self.assertTrue(res["ok"] and res["paid"])
				rec = self._records(si)[0]
				self.assertEqual(frappe.db.get_value("Payment Entry", rec.payment_entry,
					"reference_no"), "OK7" if expect_code else rec.name)

	def test_full_approval_settles_the_invoice(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding)
		res = api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertTrue(res["paid"])
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0)

	def test_decline_books_nothing(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_declined(client)
		res = api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertFalse(res["ok"])
		self.assertEqual(res["error"], "Declined")
		rec = self._records(si)[0]
		self.assertEqual((rec.status, rec.payment_entry), ("DECLINED", None))
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), outstanding)

	def test_in_progress_passes_through(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		client.poll_payment_instruction.return_value = {"status": "IN_PROGRESS"}
		self.assertEqual(api.poll_sales_invoice_charge(si, "PI-TP-1"),
			{"ok": False, "status": "IN_PROGRESS"})

	def test_a_second_poll_of_a_settled_charge_does_not_book_twice(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si, amount=30)
		_approved(client, amount=30)
		first = api.poll_sales_invoice_charge(si, "PI-TP-1")
		second = api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertEqual(second["payment_entry"], first["payment_entry"])
		# Counted against THIS invoice: create_order commits, so sibling tests'
		# entries with the same mocked gateway reference outlive their rollback.
		self.assertEqual(frappe.db.count("Payment Entry Reference",
			{"reference_doctype": "Sales Invoice", "reference_name": si, "docstatus": 1}), 1)

	def test_a_racing_settle_from_a_stale_row_does_not_book_twice(self, cc, _p, _r):
		"""A poll and a cancel (or two screens) each read the row IN_PROGRESS before
		either settled: the second settle must re-read the record, not book again."""
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si, amount=30)
		stale = api._terminal_payment_row(si, "PI-TP-1")
		_approved(client, amount=30)
		first = api.poll_sales_invoice_charge(si, "PI-TP-1")
		p = api._gateways()(stale.processor or api.LEGACY_PROCESSOR)
		second = api._settle_terminal_payment(p, p.poll("PI-TP-1"), stale)
		self.assertEqual(second["payment_entry"], first["payment_entry"])
		self.assertEqual(frappe.db.count("Payment Entry Reference",
			{"reference_doctype": "Sales Invoice", "reference_name": si, "docstatus": 1}), 1)

	@patch("ffl_integrations.payments.api.notify_admins")
	@patch("ffl_core.api.manual_order.record_payment", side_effect=RuntimeError("ledger down"))
	def test_booking_failure_keeps_the_money_fact_and_stops_a_reswipe(self, _rp, alert, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding)
		with self.assertRaises(frappe.ValidationError) as cm:
			api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertIn("Do not retry", str(cm.exception))
		rec = self._records(si)[0]
		# The capture is on record (with its gateway reference) even though the
		# ledger side failed — the alert carries the same facts.
		self.assertEqual((rec.status, rec.unique_reference, rec.payment_entry),
			("CHARGED", "REF-TP-1", None))
		self.assertTrue(alert.called)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), outstanding)

	def _unbooked_charge(self, client, amount=None):
		"""An approval whose Payment Entry failed to book: the row is CHARGED with no payment_entry."""
		si, outstanding = self._unpaid_order()
		self._start(client, si, amount=amount)
		ref = f"REF-{frappe.generate_hash(length=10)}"
		_approved(client, amount=amount or outstanding, ref=ref)
		with patch("ffl_core.api.manual_order.record_payment", side_effect=RuntimeError("ledger down")), \
				patch("ffl_integrations.payments.api.notify_admins"), \
				self.assertRaises(frappe.ValidationError):
			api.poll_sales_invoice_charge(si, "PI-TP-1")
		client.create_payment_instruction.reset_mock()
		return si, outstanding, ref

	def test_charging_again_after_a_failed_booking_books_it_and_charges_nothing(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding, ref = self._unbooked_charge(client)
		res = api.charge_sales_invoice(si)
		client.create_payment_instruction.assert_not_called()
		self.assertTrue(res["ok"] and res["already"] and res["paid"])
		self.assertEqual((res["unique_reference"], flt(res["amount"])), (ref, outstanding))
		(rec,) = self._records(si)
		self.assertEqual(res["payment_entry"], rec.payment_entry)
		self.assertEqual(frappe.db.get_value("Payment Entry", rec.payment_entry,
			["docstatus", "paid_amount", "reference_no"]), (1, outstanding, ref))
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0)

	def test_booking_that_fails_again_still_starts_no_second_charge(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding, _ref = self._unbooked_charge(client)
		with patch("ffl_core.api.manual_order.record_payment", side_effect=RuntimeError("ledger down")), \
				patch("ffl_integrations.payments.api.notify_admins"), \
				self.assertRaises(frappe.ValidationError):
			api.charge_sales_invoice(si)
		client.create_payment_instruction.assert_not_called()
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), outstanding)

	def test_a_charge_the_back_office_recorded_by_hand_is_not_booked_twice(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding, ref = self._unbooked_charge(client, amount=40)
		by_hand = manual_order.record_payment(si, api.MODE_OF_PAYMENT_NAME, amount=40,
			transaction_number=ref)["payment_entry"]
		res = api.charge_sales_invoice(si)
		client.create_payment_instruction.assert_not_called()
		self.assertTrue(res["already"])
		self.assertEqual((res["payment_entry"], self._records(si)[0].payment_entry), (by_hand, by_hand))
		self.assertAlmostEqual(flt(frappe.db.get_value(
			"Sales Invoice", si, "outstanding_amount")), outstanding - 40, places=2)
		# Settled: the balance can be charged now.
		self.assertEqual(self._start(client, si, iid="PI-TP-2")["instruction_id"], "PI-TP-2")

	def test_a_charge_recorded_by_hand_under_its_approval_code_is_not_booked_twice(self, cc, _p, _r):
		"""Record Payment asks for the approval code, so that is what the back office types."""
		client = cc.from_settings.return_value
		si, outstanding, _ref = self._unbooked_charge(client, amount=40)
		by_hand = manual_order.record_payment(si, api.MODE_OF_PAYMENT_NAME, amount=40,
			transaction_number="OK1")["payment_entry"]
		res = api.charge_sales_invoice(si)
		client.create_payment_instruction.assert_not_called()
		self.assertEqual((res["already"], res["payment_entry"]), (True, by_hand))
		self.assertAlmostEqual(flt(frappe.db.get_value(
			"Sales Invoice", si, "outstanding_amount")), outstanding - 40, places=2)

	def test_another_payment_with_the_same_approval_code_is_not_taken_for_the_charge(self, cc, _p, _r):
		"""Approval codes are short and repeat: another order's, another card charge's or a check's is not it."""
		from ffl_integrations.tests.test_gunbroker_record_payment import _ensure_mode_account
		client = cc.from_settings.return_value
		si, outstanding, ref = self._unbooked_charge(client, amount=40)
		_ensure_mode_account(manual_order.CHECK_MONEY_ORDER, frappe.db.get_value("Sales Invoice", si, "company"))
		self._start(client, si, amount=None)          # books the charge
		first = self._records(si)[0].payment_entry
		self.assertEqual(frappe.db.get_value("Payment Entry", first, "reference_no"), ref)
		frappe.db.set_value("Payment Entry", first, "reference_no", "OK1")    # a charge with no gateway reference
		other, _owed = self._unpaid_order()
		manual_order.record_payment(other, api.MODE_OF_PAYMENT_NAME, amount=20, transaction_number="OK1")
		manual_order.record_payment(si, manual_order.CHECK_MONEY_ORDER, amount=10, transaction_number="OK1")
		row = frappe._dict(name="new", sales_invoice=si, unique_reference="REF-NONE", approval_code="OK1")
		self.assertFalse(api.entry_by_hand(row, frappe.db.get_value("Sales Invoice", si, "customer")))
		self.assertFalse(api.entry_by_hand(frappe._dict(row, approval_code=None), None))

	def test_an_unbooked_charge_on_a_paid_invoice_is_named_not_booked(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _outstanding, ref = self._unbooked_charge(client)
		manual_order.record_payment(si, "Cash")
		with self.assertRaisesRegex(frappe.ValidationError, ref):
			api.charge_sales_invoice(si)
		client.create_payment_instruction.assert_not_called()
		self.assertIsNone(self._records(si)[0].payment_entry)

	# --- more money than the invoice owes ---------------------------------

	def _cash_during_the_charge(self, si, amount):
		"""Cash that reached the books while the card was on the terminal (past record_payment's check)."""
		manual_order._book_payment_entry(frappe.get_doc("Sales Invoice", si), "Cash", amount)

	@patch("ffl_integrations.payments.api.notify_admins")
	def test_an_approval_over_the_balance_is_booked_whole(self, alert, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		self._cash_during_the_charge(si, 60)
		_approved(client, amount=outstanding)
		res = api.poll_sales_invoice_charge(si, "PI-TP-1")
		self.assertTrue(res["ok"] and res["paid"])
		pe = frappe.get_doc("Payment Entry", res["payment_entry"])
		self.assertEqual((flt(pe.paid_amount), flt(pe.unallocated_amount), pe.reference_no, pe.mode_of_payment),
			(outstanding, 60, "REF-TP-1", api.MODE_OF_PAYMENT_NAME))
		self.assertEqual([(r.reference_name, flt(r.allocated_amount)) for r in pe.references],
			[(si, outstanding - 60)])
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0)
		self.assertEqual(alert.call_count, 1)
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Sales Invoice", "reference_name": si,
			"content": ("like", "%more than%")}))

	@patch("ffl_integrations.payments.api.notify_admins")
	def test_an_approval_on_a_paid_invoice_is_the_customers_credit(self, alert, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		self._cash_during_the_charge(si, outstanding)
		_approved(client, amount=outstanding)
		res = api.poll_sales_invoice_charge(si, "PI-TP-1")
		pe = frappe.get_doc("Payment Entry", res["payment_entry"])
		self.assertEqual((pe.docstatus, flt(pe.paid_amount), flt(pe.unallocated_amount), pe.references),
			(1, outstanding, outstanding, []))
		self.assertEqual(alert.call_count, 1)

	def test_no_payment_is_recorded_while_a_card_charge_is_running(self, cc, _p, ready):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		with self.assertRaisesRegex(frappe.ValidationError, "still running"):
			manual_order.record_payment(si, "Cash", amount=60)
		row = self._records(si)[0].name
		frappe.db.set_value(api.TERMINAL_PAYMENT, row, "payment_request", "PR-OPEN")
		with self.assertRaisesRegex(frappe.ValidationError, "PR-OPEN.*hour"):
			manual_order.record_payment(si, "Cash", amount=60)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), outstanding)
		# The processor was switched off: nothing can finish the charge, so it does not hold the cash up.
		ready.return_value = False
		self.assertTrue(manual_order.record_payment(si, "Cash", amount=60)["ok"])

	def test_a_payment_reads_the_charge_left_open_on_the_order_first(self, cc, _p, _r):
		"""The screen was closed during the charge; the processor knows how it ended."""
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		client.poll_payment_instruction.side_effect = Exception("network down")
		with self.assertRaisesRegex(frappe.ValidationError, "could not be checked"):
			manual_order.record_payment(si, "Cash", amount=60)
		client.poll_payment_instruction.side_effect = None
		client.poll_payment_instruction.return_value = {"status": "CANCELED"}
		client.create_payment_instruction.reset_mock()
		self.assertTrue(manual_order.record_payment(si, "Cash", amount=60)["ok"])
		client.create_payment_instruction.assert_not_called()
		self.assertEqual(self._records(si)[0].status, "CANCELED")
		# This one was approved: the money is recorded, and the clerk looks again before taking more.
		self._start(client, si, amount=20, iid="PI-TP-2")
		_approved(client, amount=20, ref="REF-LEFT-OPEN")
		with self.assertRaisesRegex(frappe.ValidationError, "just recorded"):
			manual_order.record_payment(si, "Cash", amount=20)
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), outstanding - 80, 2)
		self.assertTrue(manual_order.record_payment(si, "Cash")["paid"])

	# --- the order changes while a charge is running ----------------------

	def _change(self, how, si):
		if how == "cancel":
			return manual_order.cancel_order(si, "changed their mind")
		if how == "edit":
			return manual_order.update_order(si, manual_order.get_order_for_edit(si)["payload"])
		return frappe.get_doc("Sales Invoice", si).cancel()

	def test_an_order_is_not_changed_while_its_card_charge_is_running(self, cc, _p, ready):
		client = cc.from_settings.return_value
		for how in ("cancel", "edit", "desk"):
			with self.subTest(how=how):
				ready.return_value = True
				si, _ = self._unpaid_order()
				self._start(client, si)
				client.poll_payment_instruction.return_value = {"status": "IN_PROGRESS"}
				with self.assertRaisesRegex(frappe.ValidationError, "still running"):
					self._change(how, si)
				client.poll_payment_instruction.side_effect = Exception("network down")
				with self.assertRaisesRegex(frappe.ValidationError, "could not be checked"):
					self._change(how, si)
				client.poll_payment_instruction.side_effect = None
				self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 1)
				# Its processor was switched off: nothing can answer for the charge any more.
				ready.return_value = False
				self._change(how, si)
				self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 2)

	def test_an_order_is_locked_before_its_charges_when_it_is_changed(self, cc, _p, _r):
		"""Every charge path locks the invoice first: a cancel that locked the charges first deadlocked with it.
		The lock is its transaction's first read, or the charge it waited for would not be seen."""
		client = cc.from_settings.return_value
		events, get_value, sql = [], frappe.db.get_value, frappe.db.sql

		def value(*args, **kwargs):
			events.append("invoice" if kwargs.get("for_update") else "read")
			return get_value(*args, **kwargs)

		def query(*args, **kwargs):
			events.append("charges")
			return sql(*args, **kwargs)
		for how in ("cancel", "edit"):
			with self.subTest(how=how):
				si, _ = self._unpaid_order()
				self._start(client, si)
				client.poll_payment_instruction.return_value = {"status": "IN_PROGRESS"}
				events.clear()
				with patch.object(api, "_safe_commit", side_effect=lambda: events.append("commit")), \
						answer_only("frappe.db.get_value", doctype_is("Sales Invoice"), side_effect=value), \
						answer_only("frappe.db.sql", lambda q, *a, **k: "tabCard Terminal Payment" in str(q)
							and "for update" in str(q).lower(), side_effect=query), \
						self.assertRaisesRegex(frappe.ValidationError, "still running"):
					self._change(how, si)
				first = events.index("invoice")
				self.assertEqual(events[first - 1], "commit")
				self.assertLess(first, events.index("charges"))

	def test_an_approval_found_while_changing_the_order_is_recorded_first(self, cc, _p, _r):
		client = cc.from_settings.return_value
		for how in ("cancel", "edit", "desk"):
			with self.subTest(how=how):
				si, outstanding = self._unpaid_order()
				self._start(client, si)
				_approved(client, amount=outstanding, ref=f"REF-LATE-{how}")
				with self.assertRaisesRegex(frappe.ValidationError, "just recorded"):
					self._change(how, si)
				self.assertEqual(frappe.db.get_value("Sales Invoice", si, ["docstatus", "outstanding_amount"]), (1, 0))
				self.assertTrue(self._records(si)[0].payment_entry)

	def test_a_charge_linked_to_its_entry_stays_linked_when_the_change_is_refused(self, cc, _p, _r):
		"""The refusal rolls the request back: what was linked has to be committed before it, or every retry
		is refused the same way."""
		client = cc.from_settings.return_value
		si, outstanding, ref = self._unbooked_charge(client, amount=40)
		by_hand = manual_order.record_payment(si, api.MODE_OF_PAYMENT_NAME, amount=40,
			transaction_number=ref)["payment_entry"]
		committed = []
		with patch.object(api, "_safe_commit", side_effect=lambda: committed.append(self._records(si)[0].payment_entry)), \
				self.assertRaisesRegex(frappe.ValidationError, "just recorded"):
			self._change("cancel", si)
		self.assertEqual(committed[-1:], [by_hand])
		out = manual_order.cancel_order(si, "changed their mind", refund_mode="Cash")
		self.assertAlmostEqual(out["refunded_amount"], 40, places=2)

	def test_a_refused_cancel_leaves_the_orders_distributor_orders_alone(self, cc, _p, _r):
		"""Recording the approval commits: what the cancel wrote before that would stay although it is refused."""
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding, ref="REF-LATE-DO")
		leg = frappe.get_doc({"doctype": "Distributor Order", "distributor": "RSR", "status": "Draft",
			"source_doctype": "Sales Invoice", "source_name": si})
		leg.flags.ignore_mandatory = leg.flags.ignore_links = True
		leg.insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "just recorded"):
			self._change("desk", si)
		self.assertEqual(frappe.db.get_value("Distributor Order", leg.name, "status"), "Draft")

	def test_a_declined_charge_does_not_hold_the_order(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		_declined(client)
		self.assertTrue(self._change("cancel", si)["ok"])
		self.assertEqual(self._records(si)[0].status, "DECLINED")

	def test_a_saved_card_charge_without_an_answer_holds_the_order(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._records(si)[0].name, "saved_card", "SC-1")
		with self.assertRaisesRegex(frappe.ValidationError, "Charge saved card"):
			self._change("cancel", si)
		client.poll_payment_instruction.assert_not_called()

	def test_the_sweep_records_a_counter_charge_whose_screen_was_closed(self, cc, _p, _r):
		from ffl_integrations.payments import pay_link

		client = cc.from_settings.return_value
		orders = {}
		for case, minutes in (("fresh", 1), ("answered", 10), ("saved card", 10), ("given up", 3 * 24 * 60)):
			si, outstanding = self._unpaid_order()
			self._start(client, si, iid=f"PI-{case}")
			row = self._records(si)[0].name
			frappe.db.set_value(api.TERMINAL_PAYMENT, row, {"creation":
				frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-minutes),
				"saved_card": "SC-1" if case == "saved card" else None}, update_modified=False)
			orders[case] = si
		_approved(client, amount=outstanding, ref="REF-SWEPT")
		client.poll_payment_instruction.reset_mock()
		pay_link.sweep()
		status = {case: self._records(si)[0].status for case, si in orders.items()}
		self.assertEqual(status, {"fresh": "IN_PROGRESS", "answered": "CHARGED", "saved card": "IN_PROGRESS",
			"given up": "IN_PROGRESS"})
		self.assertAlmostEqual(flt(frappe.db.get_value("Sales Invoice", orders["answered"], "outstanding_amount")), 0)

	# --- cancel -----------------------------------------------------------

	def test_cancel_marks_the_record_canceled(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, _ = self._unpaid_order()
		self._start(client, si)
		client.poll_payment_instruction.return_value = {"status": "IN_PROGRESS"}
		client.cancel_payment_instruction.return_value = {"status": "CANCELED"}
		self.assertEqual(api.cancel_sales_invoice_charge(si, "PI-TP-1"),
			{"ok": True, "status": "CANCELED"})
		self.assertEqual(self._records(si)[0].status, "CANCELED")

	def test_cancel_racing_an_approval_settles_it(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding)
		res = api.cancel_sales_invoice_charge(si, "PI-TP-1")
		self.assertTrue(res["ok"] and res["reconciled"])
		self.assertFalse(client.cancel_payment_instruction.called)
		self.assertEqual(self._records(si)[0].status, "CHARGED")

	# --- record -----------------------------------------------------------

	def test_a_charged_record_cannot_be_deleted(self, cc, _p, _r):
		client = cc.from_settings.return_value
		si, outstanding = self._unpaid_order()
		self._start(client, si)
		_approved(client, amount=outstanding)
		api.poll_sales_invoice_charge(si, "PI-TP-1")
		name = self._records(si)[0].name
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(api.TERMINAL_PAYMENT, name, ignore_permissions=True)


class ChargeAmountTest(FrappeTestCase):
	"""The one amount rule both card paths (terminal and saved card) share."""

	def test_blank_amount_takes_the_whole_balance(self):
		self.assertEqual(api._charge_amount("SI-X", 125.004, None), 125.0)
		self.assertEqual(api._charge_amount("SI-X", 125, ""), 125.0)

	def test_partial_and_within_tolerance(self):
		self.assertEqual(api._charge_amount("SI-X", 125, "50"), 50.0)
		self.assertEqual(api._charge_amount("SI-X", 125, 125.01), 125.01)

	def test_rejects_paid_zero_and_over_balance(self):
		for outstanding, amount in ((0.01, None), (125, 0), (125, -5), (125, 125.02)):
			with self.assertRaises(frappe.ValidationError):
				api._charge_amount("SI-X", outstanding, amount)
