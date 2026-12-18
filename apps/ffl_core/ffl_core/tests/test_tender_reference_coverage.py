"""A tender reference covers the payment it was typed for, not every later one.

ERPNext keeps one payment row per mode, so a second Zelle transfer on a parked
order only raises that row's amount. The first transfer's reference is still on
the row; a gate that asked only "is there a reference?" let the second transfer
through with none. ``track_reference_coverage`` records how much each reference
covers, and the shared gate asks for the rest.
"""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.compliance.payment_mode import (
	require_check_money_order_number,
	require_zelle_transaction_no,
	unreferenced_amount,
)
from ffl_core.setup.payments import ZELLE, ensure_manual_modes_of_payment

_CUSTOMER = "_Test Reference Coverage Buyer"
_ITEM = "REF-COVERAGE-SVC"


def _row(amount, reference="", covered=0.0):
	return frappe._dict({"mode_of_payment": ZELLE, "amount": amount,
		"reference_no": reference, "ffl_reference_amount": covered})


class UnreferencedAmount(FrappeTestCase):
	def test_no_reference_owes_the_whole_row(self):
		self.assertEqual(unreferenced_amount(_row(100)), 100)

	def test_a_later_payment_on_the_row_is_owed(self):
		self.assertEqual(unreferenced_amount(_row(1250.75, "A", 800.25)), 450.50)

	def test_a_covered_or_lowered_row_owes_nothing(self):
		self.assertEqual(unreferenced_amount(_row(100, "A", 100)), 0)
		self.assertEqual(unreferenced_amount(_row(80, "A", 100)), 0)

	def test_a_reference_from_before_tracking_counts_as_covering_the_row(self):
		self.assertEqual(unreferenced_amount(_row(100, "A", 0)), 0)

	def test_refund_rows_compare_magnitudes(self):
		self.assertEqual(unreferenced_amount(_row(-150, "A", 100)), 50)


class GateAsksForTheLaterPayment(FrappeTestCase):
	def _doc(self, *rows):
		return frappe._dict({"docstatus": 1, "is_consolidated": 0, "payments": list(rows)})

	def test_names_the_amount_still_owed(self):
		with self.assertRaises(frappe.ValidationError) as ctx:
			require_zelle_transaction_no(self._doc(_row(1250.75, "A", 800.25)))
		self.assertIn("450.50", str(ctx.exception))

	def test_check_gate_shares_the_rule(self):
		row = frappe._dict({"mode_of_payment": "Check/Money Order", "amount": 300,
			"reference_no": "1001", "ffl_reference_amount": 200})
		with self.assertRaises(frappe.ValidationError):
			require_check_money_order_number(self._doc(row))

	def test_covered_row_passes(self):
		require_zelle_transaction_no(self._doc(_row(1250.75, "A, B", 1250.75)))


class CoverageOnARealDraft(FrappeTestCase):
	"""Through the real validate hooks, the way the register saves a parked order."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import dev_site
		dev_site.run()
		ensure_manual_modes_of_payment()
		if not frappe.db.exists("Customer", _CUSTOMER):
			frappe.get_doc({"doctype": "Customer", "customer_name": _CUSTOMER,
				"customer_group": "Individual", "territory": "All Territories"}).insert(ignore_permissions=True)
		if not frappe.db.exists("Item", _ITEM):
			frappe.get_doc({"doctype": "Item", "item_code": _ITEM, "item_name": _ITEM,
				"item_group": "Ammunition", "stock_uom": "Nos", "is_stock_item": 0}).insert(ignore_permissions=True)
		from ffl_core.tests.pos_opening import todays_pos_opening
		todays_pos_opening(dev_site.COMPANY)

	def _draft(self, amount, reference):
		inv = frappe.new_doc("POS Invoice")
		inv.pos_profile = "FFL Test"
		inv.customer = _CUSTOMER
		inv.append("items", {"item_code": _ITEM, "qty": 1, "rate": 100, "price_list_rate": 100})
		inv.set_missing_values()
		inv.set("payments", [])
		inv.append("payments", {"mode_of_payment": ZELLE, "amount": amount, "reference_no": reference})
		inv.flags.ignore_permissions = True
		inv.save()
		return inv

	def _zelle(self, inv):
		return next(r for r in inv.payments if r.mode_of_payment == ZELLE)

	def _gate_on_submit(self, inv):
		inv.docstatus = 1   # the gate is submit-time; run it as the submit would
		try:
			require_zelle_transaction_no(inv)
		finally:
			inv.docstatus = 0

	def test_second_transfer_on_the_same_row_needs_its_own_reference(self):
		inv = self._draft(60, "ZEL-1")
		self.assertEqual(self._zelle(inv).ffl_reference_amount, 60)

		# Second transfer: the cashier raises the row; the old reference stays.
		self._zelle(inv).amount = 100
		inv.save()
		self.assertEqual(self._zelle(inv).ffl_reference_amount, 60)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._gate_on_submit(inv)
		self.assertIn("40.00", str(ctx.exception))

		# Its number is appended: now the reference covers the whole row.
		self._zelle(inv).reference_no = "ZEL-1, ZEL-2"
		inv.save()
		self.assertEqual(self._zelle(inv).ffl_reference_amount, 100)
		self._gate_on_submit(inv)

	def test_the_client_cannot_claim_coverage_for_an_unchanged_reference(self):
		inv = self._draft(60, "ZEL-1")
		row = self._zelle(inv)
		row.amount = 100
		row.ffl_reference_amount = 100
		inv.save()
		self.assertEqual(self._zelle(inv).ffl_reference_amount, 60)

	def test_clearing_the_reference_clears_coverage(self):
		inv = self._draft(60, "ZEL-1")
		self._zelle(inv).reference_no = ""
		inv.save()
		self.assertEqual(self._zelle(inv).ffl_reference_amount, 0)
