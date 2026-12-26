"""Return in transit: a shipped firearm the carrier brought back.

The action undoes the shipment as if the gun never left: the FFL Disposition is
cancelled (bound book; FastBound deletes + undisposes it through the
disposition's own on_cancel hook) and the gun comes back on a Material Receipt
that mirrors the original Material Issue: same warehouse, same value, same
offset (difference) account, remarks naming the disposition. The issue itself is
NOT cancelled, so the shipping month's ledger and GL stay as filed; the receipt
lands today and carries the "FFL Disposition" text the COGS summary keys on.

Real DB, real controllers. The only stub is frappe.enqueue around the cancel, to
see the FastBound delete job without running it against a vendor.
"""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from ffl_core.api import manual_order
from ffl_core.api import return_in_transit as rit
from ffl_core.tests.test_build_order import DEST_FFL, BuildOrderMixin

SALES_USER = "rit-sales-user@example.test"


def _uid() -> str:
	return frappe.generate_hash(length=6).upper()


class ReturnInTransitFixtures(BuildOrderMixin, FrappeTestCase):

	def _manual_transfer(self, serial: str, disposition_type: str = "FFL Transfer") -> "frappe.Document":
		"""A Desk-made transfer disposition: its own on_submit Material-Issues the gun."""
		disp = frappe.get_doc({
			"doctype": "FFL Disposition",
			"disposition_date": frappe.utils.now_datetime(),
			"disposition_type": disposition_type,
			"company": self.company,
			"destination_ffl": DEST_FFL,
			"item": "BO-GUN",
			"serial": serial,
		})
		disp.flags.ignore_permissions = True
		disp.insert()
		disp.submit()
		disp.reload()
		return disp

	def _issue_row(self, se_name: str):
		return frappe.db.get_value("Stock Entry Detail", {"parent": se_name},
			["s_warehouse", "expense_account", "cost_center"], as_dict=True)

	def _stock_value(self, se_name: str) -> float:
		return flt(frappe.db.get_value("Stock Ledger Entry",
			{"voucher_no": se_name, "is_cancelled": 0}, "stock_value_difference"))

	def _gl(self, se_name: str, account: str) -> tuple[float, float]:
		row = frappe.db.sql("""SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0)
			FROM `tabGL Entry` WHERE voucher_no = %s AND account = %s AND is_cancelled = 0""",
			(se_name, account))[0]
		return flt(row[0]), flt(row[1])

	def _channel_shipment(self, link, *, status="Transferred"):
		channel = rit._CHANNELS[link]
		if not frappe.db.has_column("FFL Disposition", link):
			self.skipTest(f"{channel.doctype} is not installed")
		serial = self._stocked_serial(f"RIT-CH-{_uid()}")
		disp = self._manual_transfer(serial)
		order = frappe.get_doc({
			"doctype": channel.doctype, "name": f"RIT-ORDER-{_uid()}", "order_status": status,
		})
		order.db_insert()
		frappe.db.set_value("FFL Disposition", disp.name, link, order.name, update_modified=False)
		return disp, order

	def _run(self, name: str) -> dict:
		with patch("frappe.enqueue") as enq:
			out = rit.return_in_transit(name)
		self.enqueued = enq
		return out


class TestManualTransferComesBack(ReturnInTransitFixtures):

	def test_undoes_disposition_and_receives_gun_at_issue_value_and_account(self):
		serial = self._stocked_serial(f"RIT-M-{_uid()}")
		disp = self._manual_transfer(serial)
		issue = disp.stock_entry
		self.assertTrue(issue)
		self.assertNotEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")
		issued = self._issue_row(issue)

		out = self._run(disp.name)

		self.assertTrue(out["ok"])
		# Bound book: the disposition is cancelled.
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 2)
		# The shipping month's issue stands; the gun comes back on its own receipt.
		self.assertEqual(frappe.db.get_value("Stock Entry", issue, "docstatus"), 1)
		receipt = out["stock_entry"]
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name,
			["stock_entry", "return_stock_entry"]), (issue, receipt))
		se = frappe.get_doc("Stock Entry", receipt)
		self.assertEqual((se.docstatus, se.stock_entry_type), (1, "Material Receipt"))
		self.assertIn(f"FFL Disposition {disp.name}", se.remarks)
		self.assertIn(issue, se.remarks)
		row = se.items[0]
		self.assertEqual((row.t_warehouse, row.expense_account, row.cost_center),
			(issued.s_warehouse, issued.expense_account, issued.cost_center))
		# Same value back in as went out.
		self.assertAlmostEqual(self._stock_value(receipt), -self._stock_value(issue), places=2)
		# Same offset account, the opposite side.
		issue_dr, _ = self._gl(issue, issued.expense_account)
		_, receipt_cr = self._gl(receipt, issued.expense_account)
		self.assertGreater(issue_dr, 0)
		self.assertAlmostEqual(receipt_cr, issue_dr, places=2)
		# The gun is on the shelf it left from.
		self.assertEqual(frappe.db.get_value("Serial No", serial, ["status", "warehouse"]),
			("Active", issued.s_warehouse))
		# An audit line on the disposition: who, and which receipt.
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "FFL Disposition",
			"reference_name": disp.name, "content": ("like", f"%{receipt}%")}))

	def test_return_type_comes_back_too(self):
		serial = self._stocked_serial(f"RIT-R-{_uid()}")
		disp = self._manual_transfer(serial, disposition_type="Return")
		out = self._run(disp.name)
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")
		self.assertIsNone(out["sale"])

	def test_fastbound_record_is_deleted_and_undisposed(self):
		"""A pushed disposition: its cancel queues FastBound's delete (which also
		undisposes the item — test_fastbound_disposition_delete pins that half)."""
		serial = self._stocked_serial(f"RIT-F-{_uid()}")
		disp = self._manual_transfer(serial)
		frappe.db.set_value("FFL Disposition", disp.name, "fastbound_id", "fb-rit-1",
			update_modified=False)
		out = self._run(disp.name)
		jobs = [c for c in self.enqueued.call_args_list
			if c.args and c.args[0].endswith("delete_disposition_from_fastbound")]
		self.assertEqual(len(jobs), 1)
		self.assertEqual(jobs[0].kwargs["fastbound_id"], "fb-rit-1")
		self.assertEqual(jobs[0].kwargs["disposition_name"], disp.name)
		self.assertEqual(out["fastbound"], "undispose_queued")

	def test_fastbound_switched_off_says_so(self):
		serial = self._stocked_serial(f"RIT-D-{_uid()}")
		disp = self._manual_transfer(serial)
		frappe.db.set_value("FFL Disposition", disp.name, "fastbound_id", "fb-rit-2",
			update_modified=False)
		frappe.db.set_single_value("FastBound Settings", "enabled", 0)
		try:
			out = self._run(disp.name)
		finally:
			frappe.db.set_single_value("FastBound Settings", "enabled", 1)
		self.assertEqual(out["fastbound"], "disabled")
		self.assertFalse([c for c in self.enqueued.call_args_list
			if c.args and c.args[0].endswith("delete_disposition_from_fastbound")])

	def test_comment_escapes_what_it_quotes(self):
		serial = self._stocked_serial(f"RIT-<b>{_uid()}")
		disp = self._manual_transfer(serial)
		self._run(disp.name)
		content = frappe.db.get_value("Comment", {"reference_doctype": "FFL Disposition",
			"reference_name": disp.name, "comment_type": "Comment"}, "content")
		self.assertNotIn("<b>", content)
		self.assertIn("&lt;b&gt;", content)

	def test_plain_cancel_still_cancels_the_issue(self):
		"""The ordinary Desk cancel is unchanged: no return receipt, so the
		disposition's own on_cancel cancels its Material Issue."""
		serial = self._stocked_serial(f"RIT-C-{_uid()}")
		disp = self._manual_transfer(serial)
		issue = disp.stock_entry
		with patch("frappe.enqueue"):
			disp.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", issue, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")


class TestCounterOrderComesBack(ReturnInTransitFixtures):

	def test_order_goes_back_on_the_queue_holding_the_gun(self):
		serial = self._stocked_serial(f"RIT-O-{_uid()}")
		si = self._ship(serial, update_stock=0, buyer_type="Business")
		manual_order.dispose_order(si.name)
		disp = frappe.get_all("FFL Disposition",
			filters={"sales_invoice": si.name, "docstatus": 1}, pluck="name")[0]
		# It really shipped: a ShipStation order, then marked shipped.
		frappe.db.set_value("Sales Invoice", si.name, "shipstation_order_id", "se-rit-1",
			update_modified=False)
		self.assertTrue(manual_order.mark_shipped_manually(si.name).get("already"))

		out = self._run(disp)

		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")
		# The sale is untouched and says it still owes this gun's shipment.
		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "docstatus"), 1)
		from ffl_core.reservations import counter_holds, si_pending_firearm_serials
		self.assertEqual([p["serial"] for p in si_pending_firearm_serials(
			frappe.get_doc("Sales Invoice", si.name))], [serial])
		self.assertIn(serial, counter_holds("BO-GUN"))
		self.assertEqual(out["sale"], {"doctype": "Sales Invoice", "name": si.name})
		self.assertIn(si.name, out["next_step"])
		# Not shipped any more: the stamp is cleared, the old shipment named on the invoice.
		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name,
			["shipstation_order_id", "shipstation_status"]), ("", "Not Requested"))
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Sales Invoice",
			"reference_name": si.name, "content": ("like", "%se-rit-1%")}))
		# ...and Dispose + Mark Shipped can ship it again.
		with patch("frappe.enqueue"):
			again = manual_order.dispose_order(si.name)
		self.assertEqual(again["disposed_count"], 1)
		shipped = manual_order.mark_shipped_manually(si.name)
		self.assertTrue(shipped["ok"])
		self.assertFalse(shipped.get("already"))
		self.assertEqual(frappe.db.get_value("Sales Invoice", si.name, "shipstation_status"),
			"Shipped")

	def test_unshipped_order_keeps_its_stamp(self):
		"""Disposed but never pushed or marked: nothing to reset, no comment."""
		serial = self._stocked_serial(f"RIT-U-{_uid()}")
		si = self._ship(serial, update_stock=0, buyer_type="Business")
		manual_order.dispose_order(si.name)
		disp = frappe.get_all("FFL Disposition",
			filters={"sales_invoice": si.name, "docstatus": 1}, pluck="name")[0]
		self._run(disp)
		self.assertFalse(frappe.db.exists("Comment", {"reference_doctype": "Sales Invoice",
			"reference_name": si.name, "content": ("like", "%returned in transit%")}))


class TestChannelOrderComesBack(ReturnInTransitFixtures):
	def _invoice(self, link, order, serial, *, return_against=None, update_stock=0, pct=None,
			taxes=None, total=0.0):
		"""Use posted invoice snapshots to isolate the return's accounting checks."""
		invoice = frappe.get_doc({
			"doctype": "Sales Invoice", "name": f"RIT-SI-{_uid()}", "docstatus": 1,
			"company": self.company, "is_return": int(bool(return_against)),
			"return_against": return_against, "update_stock": update_stock,
			"posting_date": frappe.utils.today(),
			"items": [{"item_code": "BO-GUN", "qty": -1 if return_against else 1, "serial_no": serial,
				"consignment_commission_pct": pct}],
			"grand_total": total,
			"taxes": [{"charge_type": "Actual", "account_head": a, "description": a, "tax_amount": t}
				for a, t in (taxes or [])],
		})
		if not return_against:
			invoice.set(link, order.name)
		invoice.db_insert()
		for row in [*invoice.items, *invoice.taxes]:
			row.docstatus = 1
			row.db_insert()
		return invoice.name

	def test_reship_one_serial_keeps_the_other_unit_disposed_and_revenue_booked(self):
		link = "woo_online_order"
		disp, order = self._channel_shipment(link)
		other = self._manual_transfer(self._stocked_serial(f"RIT-OTHER-{_uid()}"))
		frappe.db.set_value("FFL Disposition", other.name, link, order.name, update_modified=False)
		invoice = self._invoice(link, order, disp.serial)

		out = self._run(disp.name)
		self.assertEqual(out["sales_invoice"], invoice)
		self.assertEqual(rit.unresolved_return_serials(link, order.name), {disp.serial})
		from ffl_core.reservations import channel_reservation, serial_shelf_state
		self.assertEqual(channel_reservation(disp.serial)["ref"], order.name)
		self.assertFalse(serial_shelf_state(disp.serial)["sellable"])
		from ffl_woo_sync.woocommerce import return_in_transit as woo_return
		with patch("frappe.enqueue"), patch.object(woo_return, "validate_reship"), \
				patch.object(woo_return, "destination", return_value=DEST_FFL):
			result = rit.reship_returned_unit(disp.name, "RIT-TEST-TRACK", "Test Carrier")
			retry = rit.reship_returned_unit(disp.name, "RIT-TEST-TRACK")

		new = frappe.get_doc("FFL Disposition", result["disposition"])
		self.assertEqual(retry["disposition"], new.name)
		self.assertEqual((new.docstatus, new.serial, new.woo_online_order), (1, disp.serial, order.name))
		self.assertEqual(new.reship_tracking_number, "RIT-TEST-TRACK")
		self.assertTrue(new.stock_entry)
		self.assertIsNone(channel_reservation(disp.serial))
		self.assertEqual(rit.unresolved_return_serials(link, order.name), set())
		self.assertEqual(frappe.db.get_value(order.doctype, order.name, "order_status"), "Transferred")
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("FFL Disposition", other.name, "stock_entry"), other.stock_entry)
		with self.assertRaisesRegex(frappe.ValidationError, "already been resolved"):
			rit.resolve_returned_unit_refund(disp.name, "")

	def test_refund_releases_only_after_a_matching_nonstock_credit(self):
		link = "gunbroker_order"
		disp, order = self._channel_shipment(link, status="Cancelled")
		invoice = self._invoice(link, order, disp.serial)
		self._run(disp.name)
		self.assertEqual(rit.unresolved_return_serials(link, order.name), {disp.serial})
		other_credit = self._invoice(link, order, "OTHER-SERIAL", return_against=invoice)
		with self.assertRaisesRegex(frappe.ValidationError, "must both name serial"):
			rit.resolve_returned_unit_refund(disp.name, other_credit)
		stock_credit = self._invoice(link, order, disp.serial, return_against=invoice, update_stock=1)
		with self.assertRaisesRegex(frappe.ValidationError, "Update Stock turned off"):
			rit.resolve_returned_unit_refund(disp.name, stock_credit)

		credit = self._invoice(link, order, disp.serial, return_against=invoice)
		with patch("frappe.enqueue"):
			resolved = rit.resolve_returned_unit_refund(disp.name, credit)
			retry = rit.resolve_returned_unit_refund(disp.name, credit)
		self.assertEqual((resolved["credit_note"], retry["credit_note"]), (credit, credit))
		self.assertEqual(frappe.db.get_value("Serial No", disp.serial, ["gb_reserved", "gb_order"]), (0, ""))
		self.assertEqual(frappe.db.get_value("Serial No", disp.serial, "status"), "Active")
		self.assertEqual(rit.unresolved_return_serials(link, order.name), set())
		with self.assertRaisesRegex(frappe.ValidationError, "already been resolved"):
			rit.reship_returned_unit(disp.name, "RIT-TEST-TRACK")

	def test_refund_refuses_a_credit_that_takes_back_more_tax_than_was_booked(self):
		link = "gunbroker_order"
		disp, order = self._channel_shipment(link, status="Cancelled")
		account = frappe.db.get_value("Account", {"company": self.company, "is_group": 0}, "name")
		invoice = self._invoice(link, order, disp.serial, taxes=[(account, 45.0)], total=1145.0)
		self._run(disp.name)
		credit = self._invoice(link, order, disp.serial, return_against=invoice,
			taxes=[(account, -90.0)], total=-1190.0)
		with self.assertRaisesRegex(frappe.ValidationError, "more than the invoice booked"):
			rit.resolve_returned_unit_refund(disp.name, credit)
		self.assertEqual(rit.unresolved_return_serials(link, order.name), {disp.serial})

	def test_unreconciled_fastbound_error_leaves_the_disposition_submitted(self):
		disp, _order = self._channel_shipment("woo_online_order")
		frappe.db.set_value("FFL Disposition", disp.name, "fastbound_sync_error", "Could not confirm the push")
		with self.assertRaisesRegex(frappe.ValidationError, "Resolve the original disposition"):
			self._run(disp.name)
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)
		self.assertNotEqual(frappe.db.get_value("Serial No", disp.serial, "status"), "Active")

	def test_a_consignment_sale_is_refused_before_anything_moves(self):
		disp, order = self._channel_shipment("woo_online_order")
		self._invoice("woo_online_order", order, disp.serial, pct=20)
		with self.assertRaisesRegex(frappe.ValidationError, "sold on consignment"):
			self._run(disp.name)
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)
		self.assertFalse(frappe.db.get_value("FFL Disposition", disp.name, "return_stock_entry"))

	def test_missing_revenue_leaves_the_disposition_submitted(self):
		disp, _order = self._channel_shipment("woo_online_order")
		with self.assertRaisesRegex(frappe.ValidationError, "no submitted revenue invoice"):
			self._run(disp.name)
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)
		self.assertFalse(frappe.db.get_value("FFL Disposition", disp.name, "return_stock_entry"))


class TestRefusals(ReturnInTransitFixtures):

	def _refused(self, name: str, *fragments: str, exc=frappe.ValidationError) -> None:
		with self.assertRaises(exc) as ctx:
			self._run(name)
		for fragment in fragments:
			self.assertIn(fragment, str(ctx.exception))

	def test_counter_role_is_refused(self):
		serial = self._stocked_serial(f"RIT-P-{_uid()}")
		disp = self._manual_transfer(serial)
		if not frappe.db.exists("User", SALES_USER):
			user = frappe.get_doc({"doctype": "User", "email": SALES_USER,
				"first_name": "RIT", "send_welcome_email": 0,
				"roles": [{"role": "Sales User"}]})
			user.flags.ignore_permissions = True
			user.insert()
		frappe.set_user(SALES_USER)
		try:
			self._refused(disp.name, exc=frappe.PermissionError)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)

	def test_cancelled_disposition_is_refused(self):
		serial = self._stocked_serial(f"RIT-X-{_uid()}")
		disp = self._manual_transfer(serial)
		self._run(disp.name)
		self._refused(disp.name, "not a submitted")

	def test_destruction_is_refused(self):
		serial = self._stocked_serial(f"RIT-S-{_uid()}")
		disp = frappe.get_doc({
			"doctype": "FFL Disposition", "disposition_date": frappe.utils.now_datetime(),
			"disposition_type": "Scrap", "company": self.company,
			"item": "BO-GUN", "serial": serial,
			"destroyed_witness1": "A", "destroyed_witness2": "B",
		})
		disp.flags.ignore_permissions = True
		disp.insert()
		with patch("frappe.enqueue"):
			disp.submit()
		self._refused(disp.name, "Scrap")

	def test_a_destroyed_gun_is_booked_out_with_both_witnesses(self):
		serial = self._stocked_serial(f"RIT-D-{_uid()}")
		disp = frappe.get_doc({
			"doctype": "FFL Disposition", "disposition_date": frappe.utils.now_datetime(),
			"disposition_type": "Destroyed", "company": self.company, "item": "BO-GUN", "serial": serial,
			"destroyed_witness1": "A",
		})
		disp.flags.ignore_permissions = True
		disp.insert()
		with patch("frappe.enqueue"):
			self.assertRaises(frappe.ValidationError, disp.submit)
			disp.reload()
			disp.destroyed_witness2 = "B"
			disp.submit()
		self.assertTrue(frappe.db.get_value("FFL Disposition", disp.name, "stock_entry"))
		self.assertNotEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")

	def test_a_new_disposition_has_no_type_until_one_is_picked(self):
		doc = frappe.new_doc("FFL Disposition")
		self.assertFalse(doc.disposition_type)
		doc.update({"disposition_date": frappe.utils.now_datetime(), "company": self.company, "item": "BO-GUN"})
		self.assertRaises(frappe.MandatoryError, doc.insert)

	def test_stock_that_left_on_the_invoice_needs_a_credit_note(self):
		"""Ship-now order: the invoice moved the gun, the disposition issued
		nothing — bringing it back is a return of the sale, not ours to book."""
		serial = self._stocked_serial(f"RIT-I-{_uid()}")
		si = self._ship(serial, update_stock=1)
		disp = frappe.get_all("FFL Disposition",
			filters={"sales_invoice": si.name, "docstatus": 1}, pluck="name")[0]
		self._refused(disp, si.name, "credit note")
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp, "docstatus"), 1)

	def test_gun_already_back_in_stock_is_refused(self):
		"""A manual receipt (the old workaround) already brought it back."""
		serial = self._stocked_serial(f"RIT-B-{_uid()}")
		disp = self._manual_transfer(serial)
		self._stocked_serial(serial)  # Material Receipt by hand
		self._refused(disp.name, serial, "already back in stock")
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)

	def test_later_bound_book_entry_is_refused(self):
		"""The gun was booked again after this disposition (received back from the
		dealer as an acquisition, or sold on): undoing this one would rewrite a
		history the book has moved past."""
		serial = self._stocked_serial(f"RIT-L-{_uid()}")
		disp = self._manual_transfer(serial)
		later = frappe.get_doc({
			"doctype": "FFL Acquisition", "acquisition_date": frappe.utils.now_datetime(),
			"source_type": "FFL Dealer", "company": self.company, "source_name": "Test Dealer",
			"source_ffl": DEST_FFL, "item": "BO-GUN", "serial": serial,
		})
		later.db_insert()
		frappe.db.set_value("FFL Acquisition", later.name, {"docstatus": 1,
			"creation": frappe.utils.add_to_date(disp.creation, seconds=5)}, update_modified=False)
		self._refused(disp.name, later.name)

	def test_missing_web_order_is_refused(self):
		serial = self._stocked_serial(f"RIT-W-{_uid()}")
		disp = self._manual_transfer(serial)
		if not frappe.db.has_column("FFL Disposition", "woo_online_order"):
			self.skipTest("ffl_woo_sync not installed")
		frappe.db.set_value("FFL Disposition", disp.name, "woo_online_order", "WOO-RIT-1",
			update_modified=False)
		self._refused(disp.name, "WOO-RIT-1", exc=frappe.DoesNotExistError)
		self.assertEqual(frappe.db.get_value("FFL Disposition", disp.name, "docstatus"), 1)


class TestFormButtonMatchesServer(FrappeTestCase):

	def test_button_types_and_roles_match_the_endpoint(self):
		"""The JS only decides whether the button is drawn; a drifted copy draws it
		for people the server refuses, or hides it from people it accepts."""
		import re
		from pathlib import Path

		from ffl_core.roles import RETURN_IN_TRANSIT_ROLES

		js = Path(frappe.get_app_path("ffl_core", "ffl_core", "doctype",
			"ffl_disposition", "ffl_disposition.js")).read_text()
		types = re.search(r"FFL_DISPOSITION_DESTINATION_TYPES = new Set\(\[(.*?)\]\)", js, re.S)
		roles = re.search(r"FFL_DISPOSITION_RETURN_ROLES = \[(.*?)\]", js, re.S)
		self.assertIsNotNone(types)
		self.assertIsNotNone(roles)
		self.assertEqual(set(re.findall(r"'([^']+)'", types.group(1))), set(rit.SHIPPED_TYPES))
		self.assertEqual(set(re.findall(r"'([^']+)'", roles.group(1))), set(RETURN_IN_TRANSIT_ROLES))
		self.assertIn("ffl_core.api.return_in_transit.return_in_transit", js)


def _si(name, total, rows):
	return frappe._dict(name=name, grand_total=total, taxes=[
		frappe._dict(account_head=a, tax_amount=t) for a, t in rows])


class TestCreditChargesStayWithinTheInvoice(FrappeTestCase):
	"""CPA M2: Create > Return negates every tax / freight row whole."""

	original = _si("SI-1", 1153.0, [("Sales Tax - T", 8.0), ("Shipping - T", 45.0)])

	def test_a_full_credit_passes(self):
		rit._check_credit_charges(self.original,
			[_si("CN-1", -1153.0, [("Sales Tax - T", -8.0), ("Shipping - T", -45.0)])])

	def test_two_credits_together_may_not_exceed_the_tax_booked(self):
		with self.assertRaisesRegex(frappe.ValidationError, "more than the invoice booked"):
			rit._check_credit_charges(self.original, [
				_si("CN-1", -500.0, [("Sales Tax - T", -8.0)]),
				_si("CN-2", -500.0, [("Sales Tax - T", -8.0)])])

	def test_an_account_the_invoice_never_carried_is_refused(self):
		# A GunBroker sale books no store sales tax; its credit may not invent one.
		with self.assertRaisesRegex(frappe.ValidationError, "does not carry"):
			rit._check_credit_charges(self.original, [_si("CN-1", -100.0, [("Other Tax - T", -5.0)])])

	def test_more_than_the_invoice_total_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "add up to more"):
			rit._check_credit_charges(self.original, [_si("CN-1", -1200.0, [])])

	def test_a_credit_may_not_add_to_a_charge(self):
		with self.assertRaisesRegex(frappe.ValidationError, "only take charges back"):
			rit._check_credit_charges(self.original, [_si("CN-1", -100.0, [("Sales Tax - T", 8.0)])])


class TestRefundBookedForTheManager(ReturnInTransitFixtures):
	"""Resolve Refund without a credit note builds it, and pays the buyer back."""

	def _sale(self, link, order, serial, *, rate=1000.0, charges=(), shipping=0.0):
		from ffl_core.tests.test_build_order import INDIV

		si = frappe.get_doc({
			"doctype": "Sales Invoice", "company": self.company, "customer": INDIV,
			"posting_date": frappe.utils.add_days(frappe.utils.today(), -10), "set_posting_time": 1,
			"update_stock": 0, "ignore_pricing_rule": 1, "disable_rounded_total": 1,
			"ffl_destination_ffl": DEST_FFL, "ffl_shipping_amount": shipping,
			"items": [{"item_code": "BO-GUN", "qty": 1, "rate": rate, "serial_no": serial,
				"use_serial_batch_fields": 1}],
			"taxes": [{"charge_type": "Actual", "account_head": a, "description": a, "tax_amount": t}
				for a, t in charges],
		})
		si.set(link, order.name)
		si.flags.ignore_permissions = True
		si.insert()
		si.submit()
		return si

	def _accounts(self):
		from ffl_core.setup.shipping_charge import ensure_shipping_account
		from ffl_woo_sync.woocommerce.revenue import _sales_tax_account

		return _sales_tax_account(self.company), ensure_shipping_account(self.company)

	def _check_mode(self):
		"""GunBroker Settings points this mode at the check deposit account; any bank account will do here."""
		mode = "GunBroker Check"
		bank = frappe.db.get_value("Account", {"company": self.company, "account_type": "Bank", "is_group": 0}, "name")
		if not frappe.db.exists("Mode of Payment", mode):
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": mode, "type": "Bank"}).insert(
				ignore_permissions=True)
		doc = frappe.get_doc("Mode of Payment", mode)
		if not any(a.company == self.company for a in doc.accounts):
			doc.append("accounts", {"company": self.company, "default_account": bank})
			doc.save(ignore_permissions=True)

	def _woo_refund(self, order, amount, tax, ship, status="Fetched"):
		frappe.db.set_value("Woo Online Order", order.name, {
			"order_total": 1131.21, "total_tax": 86.21, "shipping_total": 45.0,
			"woo_order_id": "RIT-" + _uid()}, update_modified=False)
		row = frappe.get_doc({"doctype": "Woo Online Order Refund", "parent": order.name,
			"parenttype": "Woo Online Order", "parentfield": "refunds", "idx": 1,
			"woo_refund_id": _uid(), "refund_amount": amount, "tax_refunded": tax,
			"shipping_refunded": ship, "breakdown_status": status,
			"recorded_on": frappe.utils.now_datetime()})
		row.db_insert()

	def test_a_full_web_refund_books_credit_and_payment(self):
		link = "woo_online_order"
		disp, order = self._channel_shipment(link)
		tax_account, ship_account = self._accounts()
		sale = self._sale(link, order, disp.serial, charges=[(tax_account, 86.21)], shipping=45.0)
		self._run(disp.name)
		self._woo_refund(order, 1131.21, 86.21, 45.0)

		preview = rit.preview_returned_unit_refund(disp.name)
		self.assertEqual(preview["total"], 1131.21)
		self.assertFalse(preview["editable"])
		with patch("frappe.enqueue"):
			out = rit.resolve_returned_unit_refund(disp.name)

		credit = frappe.get_doc("Sales Invoice", out["credit_note"])
		self.assertEqual((credit.is_return, credit.return_against, credit.update_stock), (1, sale.name, 0))
		self.assertEqual(flt(credit.grand_total), -1131.21)
		self.assertEqual({t.account_head: flt(t.tax_amount) for t in credit.taxes},
			{tax_account: -86.21, ship_account: -45.0})
		self.assertEqual([(r.item_code, flt(r.qty), r.serial_no) for r in credit.items],
			[("BO-GUN", -1.0, disp.serial)])
		self.assertTrue(out["payment_entry"])
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", credit.name, "outstanding_amount")), 0.0)
		pe = frappe.get_doc("Payment Entry", out["payment_entry"])
		self.assertEqual((pe.payment_type, flt(pe.paid_amount)), ("Pay", 1131.21))
		self.assertEqual(rit.unresolved_return_serials(link, order.name), set())

	def test_a_web_refund_recorded_on_a_closed_day_is_booked_today(self):
		link = "woo_online_order"
		day = frappe.utils.add_days(frappe.utils.today(), -5)
		tax_account, _ship = self._accounts()
		# Only the row of the voucher: submitting a real one wants the whole year's stock reconciled.
		closings = ({"doctype": "Period Closing Voucher", "name": "RIT-PCV", "docstatus": 1, "period_end_date": day},
			{"doctype": "Accounting Period", "name": "RIT-AP", "period_name": "RIT-AP", "start_date": day,
				"end_date": day, "closed_documents": [{"document_type": "Payment Entry", "closed": 1}]})
		for closing in closings:
			with self.subTest(closing["doctype"]):
				disp, order = self._channel_shipment(link)
				self._sale(link, order, disp.serial, charges=[(tax_account, 86.21)], shipping=45.0)
				self._run(disp.name)
				self._woo_refund(order, 1131.21, 86.21, 45.0)
				frappe.db.set_value("Woo Online Order Refund", {"parent": order.name}, "recorded_on", day)
				doc = frappe.get_doc({**closing, "company": self.company})
				doc.db_insert()
				self.addCleanup(frappe.db.delete, doc.doctype, doc.name)
				for row in doc.get("closed_documents") or []:
					row.parent = doc.name
					row.db_insert()
				with patch("frappe.enqueue"):
					out = rit.resolve_returned_unit_refund(disp.name)
				self.assertEqual([str(frappe.db.get_value(dt, out[key], "posting_date")) for dt, key in
					(("Sales Invoice", "credit_note"), ("Payment Entry", "payment_entry"))], [frappe.utils.today()] * 2)
				frappe.db.delete(doc.doctype, doc.name)

	def test_a_web_refund_that_kept_the_freight_credits_no_freight(self):
		link = "woo_online_order"
		disp, order = self._channel_shipment(link)
		tax_account, ship_account = self._accounts()
		self._sale(link, order, disp.serial, charges=[(tax_account, 86.21)], shipping=45.0)
		self._run(disp.name)
		self._woo_refund(order, 1082.50, 82.50, 0.0)
		preview = rit.preview_returned_unit_refund(disp.name)
		self.assertEqual({l["account"]: l["amount"] for l in preview["lines"]},
			{None: 1000.0, tax_account: 82.5})

	def test_a_web_refund_with_an_unread_breakdown_asks_for_a_hand_made_credit(self):
		link = "woo_online_order"
		disp, order = self._channel_shipment(link)
		tax_account, _ship = self._accounts()
		self._sale(link, order, disp.serial, charges=[(tax_account, 86.21)], shipping=45.0)
		self._run(disp.name)
		self._woo_refund(order, 1131.21, 0.0, 0.0, status="Rejected")

		preview = rit.preview_returned_unit_refund(disp.name)
		self.assertTrue(preview["manual"])
		self.assertIn("by hand", preview["notes"][0])
		with patch("frappe.enqueue"), self.assertRaises(rit.ManualCreditRequired):
			rit.resolve_returned_unit_refund(disp.name)
		self.assertEqual(rit.unresolved_return_serials(link, order.name), {disp.serial})

	def test_no_web_refund_yet_is_refused(self):
		link = "woo_online_order"
		disp, order = self._channel_shipment(link)
		self._sale(link, order, disp.serial)
		self._run(disp.name)
		with self.assertRaisesRegex(frappe.ValidationError, "no refund recorded"):
			rit.resolve_returned_unit_refund(disp.name)

	def test_a_gunbroker_refund_takes_the_entered_amounts_and_the_check(self):
		link = "gunbroker_order"
		disp, order = self._channel_shipment(link, status="Cancelled")
		_tax, ship_account = self._accounts()
		self._sale(link, order, disp.serial, rate=1100.0, shipping=45.0)
		self._run(disp.name)

		self._check_mode()
		preview = rit.preview_returned_unit_refund(disp.name)
		self.assertTrue(preview["editable"])
		self.assertEqual(preview["total"], 1145.0)
		self.assertIsNone(preview["payment"])
		with self.assertRaisesRegex(frappe.ValidationError, "more than the invoice booked"):
			rit.resolve_returned_unit_refund(disp.name, shipping=50)
		with patch("frappe.enqueue"):
			out = rit.resolve_returned_unit_refund(disp.name, shipping=0, refund_reference="CHK-77")
		credit = frappe.get_doc("Sales Invoice", out["credit_note"])
		self.assertEqual(flt(credit.grand_total), -1100.0)
		self.assertFalse(credit.taxes)
		pe = frappe.get_doc("Payment Entry", out["payment_entry"])
		self.assertIn("GunBroker Order #", pe.remarks)
		self.assertEqual(pe.reference_no, "CHK-77")
		self.assertTrue(frappe.db.get_value("GunBroker Order", order.name, "refund_handled_at"))

	def test_goods_above_what_the_unit_sold_for_are_refused(self):
		link = "gunbroker_order"
		disp, order = self._channel_shipment(link, status="Cancelled")
		self._sale(link, order, disp.serial, rate=1100.0)
		self._run(disp.name)
		with self.assertRaisesRegex(frappe.ValidationError, "exceed what serial"):
			rit.preview_returned_unit_refund(disp.name, goods=1200)

