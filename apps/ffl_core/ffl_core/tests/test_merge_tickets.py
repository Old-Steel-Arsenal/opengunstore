"""merge_tickets — one customer's parked tickets become one: lines, terminal card money and a
Pending 4473 move to the kept ticket; anything that cannot move refuses the merge."""
from __future__ import annotations

import json

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from ffl_core.api.merge_tickets import MERGED_INTO_FIELD, merge_tickets, mergeable_tickets
from ffl_core.tests.test_pending_4473_orders import Pending4473Fixtures


class MergeTickets(Pending4473Fixtures, FrappeTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		cls.other_customer = "_Test Merge Other Buyer"
		if not frappe.db.exists("Customer", cls.other_customer):
			frappe.get_doc({"doctype": "Customer", "customer_name": cls.other_customer,
				"customer_group": "Individual", "territory": "All Territories"}).insert(ignore_permissions=True)
		abbr = frappe.get_cached_value("Company", cls.company, "abbr")
		for mode in ("Credit Card", "Zelle"):
			mop = frappe.get_doc("Mode of Payment", mode) if frappe.db.exists("Mode of Payment", mode) \
				else frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": mode, "type": "Bank"})
			if not any(r.company == cls.company for r in mop.accounts):
				mop.append("accounts", {"company": cls.company, "default_account": f"Cash - {abbr}"})
				mop.save(ignore_permissions=True)

	def _serial(self, serial: str) -> str:
		if not frappe.db.exists("Serial No", serial):
			frappe.get_doc({"doctype": "Serial No", "serial_no": serial, "item_code": "P4473-GUN",
				"company": self.company}).insert(ignore_permissions=True)
		return serial

	def _gun(self, serial: str, **kw) -> str:
		return self._draft_invoice("P4473-GUN", serial=self._serial(serial), **kw)

	def _stamp(self, name: str, **values) -> None:
		frappe.db.set_value("POS Invoice", name, values, update_modified=False)

	def _tender(self, name: str, mode: str, amount: float, ref: str = "") -> None:
		frappe.db.delete("Sales Invoice Payment", {"parent": name, "mode_of_payment": mode})
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		frappe.get_doc({"doctype": "Sales Invoice Payment", "parent": name, "parenttype": "POS Invoice",
			"parentfield": "payments", "mode_of_payment": mode, "amount": amount,
			"account": f"Cash - {abbr}", "reference_no": ref,
			"idx": 50 + frappe.db.count("Sales Invoice Payment", {"parent": name})}).db_insert()

	def _charge(self, name: str, amount: float, ref: str, status: str = "CHARGED") -> None:
		row = frappe.new_doc("Card Charge")
		row.update({"parenttype": "POS Invoice", "parent": name, "parentfield": "card_charges",
			"idx": 1 + frappe.db.count("Card Charge", {"parent": name}), "status": status,
			"amount": amount, "refunded_amount": 0, "unique_reference": ref, "attempt": 1,
			"processor": "payroc"})
		row.name = frappe.generate_hash(length=10)
		row.db_insert()
		self._stamp(name, card_charged_amount=amount, card_status="PARTIAL", card_unique_reference=ref)

	def _clear_tender(self, *names) -> None:
		# Zero, not delete: a POS Invoice must keep a mode of payment row to save.
		for n in names:
			frappe.db.set_value("Sales Invoice Payment", {"parent": n}, "amount", 0, update_modified=False)

	def _deleted(self, name: str) -> dict:
		row = frappe.get_all("Deleted Document", filters={"deleted_doctype": "POS Invoice",
			"deleted_name": name}, fields=["name", "data"], order_by="creation desc", limit=1)[0]
		return frappe._dict(row, payload=json.loads(row.data))

	# ------------------------------------------------------------------ merge

	def test_lines_move_to_the_oldest_ticket_and_the_others_go(self):
		a = self._gun("MRG-S1")
		b = self._gun("MRG-S2")
		c = self._draft_invoice("P4473-ACC")
		self._clear_tender(a, b, c)
		out = merge_tickets([c, b, a])
		self.assertEqual(out["name"], a)
		self.assertEqual(sorted(out["merged"]), sorted([b, c]))
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual(sorted(r.serial_no or "" for r in kept.items), ["", "MRG-S1", "MRG-S2"])
		self.assertEqual(flt(kept.net_total), 1800)
		for gone in (b, c):
			self.assertFalse(frappe.db.exists("POS Invoice", gone))
			self.assertEqual(self._deleted(gone).payload.get(MERGED_INTO_FIELD), a)

	def test_a_ticket_dated_before_the_shift_merges_as_todays(self):
		a, b = self._gun("MRG-D1"), self._gun("MRG-D2")
		self._clear_tender(a, b)
		self._tender(a, "Credit Card", 100)
		self._charge(a, 100, "REF-MRG-D1")
		tax_before = flt(frappe.db.get_value("POS Invoice", a, "total_taxes_and_charges"))
		# Edit Posting Date and Time ticked, two days ago: ERPNext keeps such a date on a save.
		self._stamp(a, posting_date=add_days(nowdate(), -2), posting_time="10:00:00", set_posting_time=1)
		self.assertEqual(merge_tickets([a, b])["name"], a)
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual((getdate(kept.posting_date), kept.set_posting_time), (getdate(nowdate()), 0))
		self.assertEqual(sorted((r.serial_no, flt(r.rate)) for r in kept.items), [("MRG-D1", 600), ("MRG-D2", 600)])
		self.assertEqual(flt(kept.net_total), 1200)
		self.assertAlmostEqual(flt(kept.total_taxes_and_charges), 2 * tax_before, places=2)
		total = flt(kept.rounded_total) or flt(kept.grand_total)
		self.assertAlmostEqual(flt(kept.outstanding_amount), flt(total - 100, 2), places=2)

	def test_a_dated_ticket_of_a_shift_left_open_past_midnight_keeps_its_date(self):
		a, b, yesterday = self._gun("MRG-D3"), self._gun("MRG-D4"), add_days(nowdate(), -1)
		self._clear_tender(a, b)
		self._stamp(a, posting_date=yesterday, posting_time="10:00:00", set_posting_time=1)
		opening = frappe.db.get_value("POS Opening Entry", {"pos_profile": "FFL Test", "status": "Open", "docstatus": 1},
			["name", "period_start_date"], as_dict=True)
		frappe.db.set_value("POS Opening Entry", opening.name, "period_start_date", f"{yesterday} 09:00:00")
		try:
			merge_tickets([a, b])
		finally:
			frappe.db.set_value("POS Opening Entry", opening.name, "period_start_date", opening.period_start_date)
		self.assertEqual(getdate(frappe.db.get_value("POS Invoice", a, "posting_date")), getdate(yesterday))
		# The picker lists the buyer's oldest 30 tickets, and this class's tests share one buyer.
		frappe.delete_doc("POS Invoice", a, ignore_permissions=True)

	def test_a_serial_kept_in_a_bundle_moves_as_its_serial(self):
		a = self._gun("MRG-B1")
		b, _bundle = self._bundle_draft("MRG-B2")
		self._clear_tender(a, b)
		frappe.db.set_value("POS Invoice", b, "form_4473_status", "N/A", update_modified=False)
		merge_tickets([a, b])
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual(sorted(r.serial_no for r in kept.items), ["MRG-B1", "MRG-B2"])
		self.assertFalse(frappe.db.exists("POS Invoice", b))

	def test_a_merged_away_ticket_is_never_restored(self):
		from ffl_core.api.pos_recycle_bin import list_deleted_invoices, restore_deleted_invoice

		a, b = self._gun("MRG-R1"), self._gun("MRG-R2")
		self._clear_tender(a, b)
		merge_tickets([a, b])
		self.assertNotIn(b, [r["name"] for r in list_deleted_invoices()])
		with self.assertRaisesRegex(frappe.ValidationError, "merged into"):
			restore_deleted_invoice(self._deleted(b).name)

	def test_terminal_card_money_moves_with_its_rows_and_remembers_its_ticket(self):
		a, b = self._gun("MRG-C1"), self._gun("MRG-C2")
		self._clear_tender(a, b)
		self._tender(a, "Credit Card", 100)
		self._charge(a, 100, "REF-MRG-A")
		self._tender(b, "Credit Card", 150)
		self._charge(b, 150, "REF-MRG-B")
		merge_tickets([a, b])
		rows = frappe.get_all("Card Charge", filters={"parent": a, "parenttype": "POS Invoice"},
			fields=["unique_reference", "origin_invoice", "idx"], order_by="idx")
		self.assertEqual([(r.unique_reference, r.origin_invoice or None, r.idx) for r in rows],
			[("REF-MRG-A", None, 1), ("REF-MRG-B", b, 2)])
		kept = frappe.get_doc("POS Invoice", a)
		card = sum(flt(p.amount) for p in kept.payments if p.mode_of_payment == "Credit Card")
		self.assertEqual(card, 250)
		self.assertEqual((flt(kept.card_charged_amount), kept.card_status, kept.card_unique_reference),
			(250, "CHARGED", "MULTI"))

	def test_the_balance_due_is_the_merged_total_less_the_merged_tender(self):
		a, b = self._gun("MRG-O1"), self._gun("MRG-O2")
		self._clear_tender(a, b)
		self._tender(a, "Credit Card", 100)
		self._charge(a, 100, "REF-MRG-O1")
		self._tender(b, "Credit Card", 150)
		self._charge(b, 150, "REF-MRG-O2")
		# The register's figure from before the merge, as a draft keeps it.
		self._stamp(a, outstanding_amount=12345)
		merge_tickets([a, b])
		kept = frappe.get_doc("POS Invoice", a)
		total = flt(kept.rounded_total) or flt(kept.grand_total)
		self.assertEqual(flt(kept.paid_amount), 250)
		self.assertAlmostEqual(flt(kept.outstanding_amount), flt(total - 250, 2), places=2)

	def test_the_ticket_holding_other_money_is_the_one_kept(self):
		a, b = self._gun("MRG-P1"), self._gun("MRG-P2")
		self._clear_tender(a, b)
		self._tender(b, "Cash", 50)
		self._stamp(b, ffl_cash_taken_at=frappe.utils.now_datetime())
		out = merge_tickets([a, b])
		self.assertEqual(out["name"], b)
		self.assertFalse(frappe.db.exists("POS Invoice", a))

	def test_two_tickets_holding_other_money_refuse(self):
		a, b = self._gun("MRG-P3"), self._gun("MRG-P4")
		self._clear_tender(a, b)
		self._tender(a, "Cash", 50)
		self._tender(b, "Zelle", 20)
		self._stamp(a, ffl_cash_taken_at=frappe.utils.now_datetime())
		self._stamp(b, ffl_cash_taken_at=frappe.utils.now_datetime())
		with self.assertRaisesRegex(frappe.ValidationError, "Only one ticket"):
			merge_tickets([a, b])
		self.assertTrue(frappe.db.exists("POS Invoice", b))

	def test_a_card_tender_without_its_capture_pins_the_ticket(self):
		a, b = self._gun("MRG-P5"), self._gun("MRG-P6")
		self._clear_tender(a, b)
		self._tender(a, "Credit Card", 300)   # run on a standalone terminal, nothing captured here
		self._tender(b, "Cash", 10)
		self._stamp(a, ffl_cash_taken_at=frappe.utils.now_datetime())
		self._stamp(b, ffl_payment_held=1)
		with self.assertRaisesRegex(frappe.ValidationError, "Only one ticket"):
			merge_tickets([a, b])

	def test_a_typed_prefill_is_not_money_and_stays_behind(self):
		a, b = self._gun("MRG-P7"), self._gun("MRG-P8")
		self._clear_tender(a, b)
		self._tender(a, "Cash", 600)   # the payment screen's pre-fill, never taken
		self._tender(b, "Cash", 600)
		out = merge_tickets([a, b])
		self.assertEqual(out["name"], a)
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual(sum(flt(p.amount) for p in kept.payments if p.mode_of_payment == "Cash"), 600)

	def _default_row(self, name: str, amount: float = 0, ref: str = "") -> float:
		"""The default payment row as the register saves it: *amount* typed on it, else the pre-fill of the total."""
		doc = frappe.get_doc("POS Invoice", name)
		total = flt(doc.rounded_total) or flt(doc.grand_total)
		row = next(p for p in doc.payments if p.default)
		row.amount, row.reference_no = amount or total, ref
		doc.outstanding_amount = total - row.amount
		doc.save(ignore_permissions=True)
		return row.amount

	def test_the_kept_tickets_prefill_of_its_old_total_goes(self):
		a, b = self._gun("MRG-Q1"), self._gun("MRG-Q2")
		self._default_row(a)
		self._default_row(b)
		merge_tickets([a, b])
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual((flt(kept.paid_amount), [p.amount for p in kept.payments if p.amount]), (0, []))
		self.assertAlmostEqual(flt(kept.outstanding_amount), flt(kept.rounded_total) or flt(kept.grand_total), places=2)
		# The picker lists the buyer's oldest 30 tickets, and this class's tests share one buyer.
		frappe.delete_doc("POS Invoice", a, ignore_permissions=True)

	def test_an_amount_on_the_default_row_that_is_no_prefill_stays(self):
		for i, (typed, stamps) in enumerate((
				({"amount": 200}, {}),
				({"ref": "APPROVAL-1"}, {}),
				({}, {"ffl_cash_taken_at": frappe.utils.now_datetime()}),
				({}, {"ffl_payment_held": 1}))):
			a, b = self._gun(f"MRG-Q{3 + 2 * i}"), self._gun(f"MRG-Q{4 + 2 * i}")
			self._default_row(b)
			amount = self._default_row(a, **typed)
			if stamps:
				self._stamp(a, **stamps)
			merge_tickets([a, b])
			self.assertEqual(flt(frappe.db.get_value("POS Invoice", a, "paid_amount")), amount, (typed, stamps))
			frappe.delete_doc("POS Invoice", a, ignore_permissions=True)

	def test_an_unstamped_payment_with_a_reference_is_money(self):
		a, b = self._gun("MRG-R1"), self._gun("MRG-R2")
		self._clear_tender(a, b)
		self._tender(b, "Zelle", 75, ref="ZL-1")
		out = merge_tickets([a, b])
		self.assertEqual(out["name"], b)
		c, d = self._gun("MRG-R3"), self._gun("MRG-R4")
		self._clear_tender(c, d)
		self._tender(c, "Zelle", 75, ref="ZL-2")
		self._tender(d, "Cash", 40, ref="1001")
		with self.assertRaisesRegex(frappe.ValidationError, "Only one ticket"):
			merge_tickets([c, d])

	def test_a_line_changed_without_touching_the_ticket_is_caught(self):
		from ffl_core.api.merge_tickets import _lock_children
		a = self._gun("MRG-L1")
		doc = frappe.get_doc("POS Invoice", a)
		frappe.db.delete("Sales Invoice Payment", {"parent": a})
		with self.assertRaisesRegex(frappe.ValidationError, "just changed"):
			_lock_children(doc)

	def test_a_capture_without_a_card_tender_row_still_reaches_the_tender(self):
		a, b = self._gun("MRG-C3"), self._gun("MRG-C4")
		self._clear_tender(a, b)
		self._tender(a, "Credit Card", 100)
		self._charge(a, 100, "REF-MRG-C3")
		frappe.db.delete("Sales Invoice Payment", {"parent": b, "mode_of_payment": "Credit Card"})
		self._charge(b, 200, "REF-MRG-C4")
		merge_tickets([a, b])
		kept = frappe.get_doc("POS Invoice", a)
		self.assertEqual(sum(flt(p.amount) for p in kept.payments if p.mode_of_payment == "Credit Card"), 300)
		self.assertEqual(flt(kept.card_charged_amount), 300)

	# ------------------------------------------------------------------ 4473

	def test_a_pending_4473_carries_over(self):
		a = self._gun("MRG-F1")
		b = self._gun("MRG-F2")
		self._clear_tender(a, b)
		self._stamp(b, form_4473_status="Pending", fastbound_url="https://example.test/Form4473s")
		merge_tickets([a, b])
		self.assertEqual(frappe.db.get_value("POS Invoice", a, ["form_4473_status", "fastbound_url"]),
			("Pending", "https://example.test/Form4473s"))

	def test_a_pending_4473_keeps_the_day_it_was_started(self):
		from ffl_core.api.pending_4473 import overdue_pending_4473
		a, b = self._gun("MRG-F5"), self._gun("MRG-F6")
		self._clear_tender(a, b)
		self._stamp(b, form_4473_status="Pending", ffl_4473_started_at=add_days(nowdate(), -15))
		merge_tickets([a, b])
		self.assertIn(a, [r["pos_invoice"] for r in overdue_pending_4473()])
		# The picker lists the buyer's oldest 30 tickets, and this class's tests share one buyer.
		frappe.delete_doc("POS Invoice", a, ignore_permissions=True)

	def test_two_started_4473s_refuse(self):
		a, b = self._gun("MRG-F3"), self._gun("MRG-F4")
		self._clear_tender(a, b)
		self._stamp(a, form_4473_status="Pending")
		self._stamp(b, form_4473_status="Pending")
		with self.assertRaisesRegex(frappe.ValidationError, "each have a 4473 started"):
			merge_tickets([a, b])

	def test_a_completed_4473_or_a_nics_answer_refuses(self):
		for i, stamps in enumerate(({"form_4473_status": "Completed"},
				{"form_4473_status": "Pending", "nics_status": "Delayed"},
				{"form_4473_status": "Pending", "fastbound_disposition_id": "D-1"})):
			a, b = self._gun(f"MRG-F{10 + 2 * i}"), self._gun(f"MRG-F{11 + 2 * i}")
			self._clear_tender(a, b)
			self._stamp(b, **stamps)
			with self.assertRaises(frappe.ValidationError, msg=stamps):
				merge_tickets([a, b])
			self.assertTrue(frappe.db.exists("POS Invoice", a))

	# ------------------------------------------------------------------ refusals

	def test_another_customer_refuses(self):
		a = self._gun("MRG-X1")
		b = self._gun("MRG-X2")
		self._clear_tender(a, b)
		frappe.db.set_value("POS Invoice", b, "customer", self.other_customer, update_modified=False)
		with self.assertRaisesRegex(frappe.ValidationError, "customer"):
			merge_tickets([a, b])

	def test_an_invoice_discount_refuses(self):
		a, b = self._gun("MRG-X3"), self._gun("MRG-X4")
		self._clear_tender(a, b)
		self._stamp(b, discount_amount=25)
		with self.assertRaisesRegex(frappe.ValidationError, "whole ticket"):
			merge_tickets([a, b])

	def test_a_pickup_ticket_and_a_live_charge_refuse(self):
		a, b = self._gun("MRG-X5"), self._gun("MRG-X6")
		self._clear_tender(a, b)
		self._stamp(b, ffl_counter_order="SINV-NOT-REAL")
		with self.assertRaisesRegex(frappe.ValidationError, "pickup"):
			merge_tickets([a, b])
		self._stamp(b, ffl_counter_order=None, card_status="IN_PROGRESS")
		with self.assertRaisesRegex(frappe.ValidationError, "terminal"):
			merge_tickets([a, b])

	def test_one_ticket_is_not_a_merge(self):
		a = self._gun("MRG-X7")
		with self.assertRaises(frappe.ValidationError):
			merge_tickets([a, a])

	# ------------------------------------------------------------------ hold + picker

	def test_payment_held_only_when_every_ticket_was_paid_in_full(self):
		a, b = self._gun("MRG-H1"), self._gun("MRG-H2")
		self._clear_tender(a, b)
		self._stamp(a, ffl_payment_held=1)
		merge_tickets([a, b])
		self.assertEqual(frappe.db.get_value("POS Invoice", a, "ffl_payment_held"), 0)

	def test_the_picker_lists_the_customers_other_tickets_with_reasons(self):
		a, b, c = self._gun("MRG-L1"), self._gun("MRG-L2"), self._gun("MRG-L3")
		self._stamp(c, form_4473_status="Completed")
		rows = {r["name"]: r for r in mergeable_tickets(a)}
		self.assertNotIn(a, rows)
		self.assertIsNone(rows[b]["reason"])
		self.assertIn("4473", rows[c]["reason"])
