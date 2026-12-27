"""Reserved-serial helpers behind the Item-form Pending badge."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.tests.test_build_order import DEST_FFL, INDIV, BuildOrderMixin


class TestSiPendingFirearmSerials(BuildOrderMixin, FrappeTestCase):
	"""BuildOrderMixin (not BuildOrderFixtures) on purpose — the fixture CLASS
	carries commit-heavy test methods unittest would re-run per subclass."""
	def test_shipped_deferred_serial_is_pending_until_disposed(self):
		from ffl_core.api.manual_order import dispose_order
		from ffl_core.reservations import si_pending_firearm_serials
		serial = self._stocked_serial("RSV-S1")
		si = self._ship(serial, customer=INDIV, update_stock=0, buyer_type="Business")
		rows = si_pending_firearm_serials(frappe.get_doc("Sales Invoice", si.name))
		self.assertIn({"item_code": "BO-GUN", "serial": serial}, rows)
		# After disposition the serial drops out (it now has a submitted disposition).
		dispose_order(si.name)
		rows = si_pending_firearm_serials(frappe.get_doc("Sales Invoice", si.name))
		self.assertNotIn(serial, [r["serial"] for r in rows])


class TestReservedCounterSerials(BuildOrderMixin, FrappeTestCase):
	def test_sales_invoice_serial_is_flagged(self):
		from ffl_core.reservations import reserved_counter_serials
		serial = self._stocked_serial("RSV-C1")
		si = self._ship(serial, customer=INDIV, update_stock=0, buyer_type="Business")
		with patch("ffl_core.reservations._draft_pos_serials", return_value=[]):
			out = reserved_counter_serials("BO-GUN")
		self.assertIn(serial, out)
		self.assertEqual(out[serial]["source"], "sales_invoice")
		self.assertEqual(out[serial]["ref"], si.name)
		self.assertEqual(out[serial]["url"], f"/app/sales-invoice/{si.name}")

	def test_web_order_revenue_invoice_is_not_a_counter_hold(self):
		"""A web order's revenue SI carries the buyer's FFL like a counter order,
		but its disposition is booked before the SI exists and links the Woo
		Online Order, not the SI — so the SI can never "see" the gun disposed and
		would flag it Pending forever (real case: every web-sold CZ 75 on the Item
		form). Web holds belong to reserved_web_serials; this side must skip them."""
		from ffl_core.reservations import reserved_counter_serials
		serial = self._stocked_serial("RSV-C4")
		si = self._ship(serial, customer=INDIV, update_stock=0, buyer_type="Business")
		frappe.db.set_value("Sales Invoice", si.name, "woo_online_order", "WOO-ORD-TEST-1",
			update_modified=False)
		with patch("ffl_core.reservations._draft_pos_serials", return_value=[]):
			out = reserved_counter_serials("BO-GUN")
		self.assertNotIn(serial, out)

	def test_consolidated_and_consignment_invoices_are_not_counter_holds(self):
		"""Same shape as the web case — the fulfilment record lives elsewhere, so
		the SI can never see its gun disposed (mirrors list_pending_dispositions)."""
		from ffl_core.reservations import reserved_counter_serials
		s1 = self._stocked_serial("RSV-C5")
		si1 = self._ship(s1, customer=INDIV, update_stock=0, buyer_type="Business")
		frappe.db.set_value("Sales Invoice", si1.name, "is_consolidated", 1, update_modified=False)
		s2 = self._stocked_serial("RSV-C6")
		si2 = self._ship(s2, customer=INDIV, update_stock=0, buyer_type="Business")
		# An extension claims si2 through a declared exclusion field (remarks stands
		# in for the Link field an extension would own).
		frappe.db.set_value("Sales Invoice", si2.name, "remarks", "settled elsewhere",
			update_modified=False)
		from ffl_core.tests.test_extension_hooks import hooks
		with hooks("gunshop_pending_queue_exclusion_fields", ["remarks"]), \
				patch("ffl_core.reservations._draft_pos_serials", return_value=[]):
			out = reserved_counter_serials("BO-GUN")
		self.assertNotIn(s1, out)
		self.assertNotIn(s2, out)

	def test_other_items_serial_not_flagged(self):
		from ffl_core.reservations import reserved_counter_serials
		serial = self._stocked_serial("RSV-C2")
		self._ship(serial, customer=INDIV, update_stock=0, buyer_type="Business")
		with patch("ffl_core.reservations._draft_pos_serials", return_value=[]):
			out = reserved_counter_serials("SOME-OTHER-ITEM")
		self.assertNotIn(serial, out)

	def test_draft_pos_serial_is_flagged(self):
		from ffl_core.reservations import reserved_counter_serials
		# No pending Sales Invoices for this throwaway item; POS half mocked.
		with patch("ffl_core.reservations._draft_pos_serials",
				   return_value=[("POS-SN-9", "POSINV-DRAFT-1")]):
			out = reserved_counter_serials("PARKED-GUN")
		self.assertEqual(out["POS-SN-9"]["source"], "pos")
		self.assertEqual(out["POS-SN-9"]["ref"], "POSINV-DRAFT-1")
		self.assertEqual(out["POS-SN-9"]["url"], "/app/pos-invoice/POSINV-DRAFT-1")

	def test_non_sales_user_gets_empty_no_leak(self):
		"""A user without a shipping role must not enumerate reserved serials."""
		from ffl_core.reservations import reserved_counter_serials
		serial = self._stocked_serial("RSV-C3")
		self._ship(serial, customer=INDIV, update_stock=0, buyer_type="Business")
		with patch("frappe.get_roles", return_value=["Stock User"]):
			out = reserved_counter_serials("BO-GUN")
		self.assertEqual(out, {})


class TestCounterOrderReads(BuildOrderMixin, FrappeTestCase):
	"""counter_holds reads the invoices of an Item in a fixed number of queries, and answers what
	each order's own serial state (the Pending Order queue's) says."""

	def setUp(self) -> None:
		super().setUp()
		self.tag = f"RSV-{frappe.generate_hash(length=6).upper()}-"   # a class rolls back once, at its end

	def _orders(self) -> dict:
		from ffl_core.api.manual_order import dispose_order

		def ship(numbers, update_stock=0):
			serials = [f"{self.tag}{n}" for n in numbers]
			for s in serials:
				self._stocked_serial(s)
			si = frappe.new_doc("Sales Invoice")
			si.update({"company": self.company, "customer": INDIV, "ffl_destination_ffl": DEST_FFL,
				"ffl_buyer_type": "Business"})
			si.append("items", {"item_code": "BO-GUN", "qty": len(serials), "rate": 900,
				"warehouse": self.warehouse, "serial_no": "\n".join(serials), "use_serial_batch_fields": 1})
			si.set_missing_values()
			si.flags.ignore_permissions = True
			si.insert()
			si.update_stock = update_stock
			si.save()
			si.submit()
			return si

		def undispose(si, n):
			frappe.db.delete("FFL Disposition", {"sales_invoice": si.name, "serial": f"{self.tag}{n}"})

		def bundle_only(si):
			row = si.items[0].name
			self.assertTrue(frappe.db.get_value("Sales Invoice Item", row, "serial_and_batch_bundle"))
			frappe.db.set_value("Sales Invoice Item", row, "serial_no", None)

		out = {"open": ship([1]), "shipped": ship([2], update_stock=1)}
		out["half"] = ship([3, 4])
		dispose_order(out["half"].name)
		undispose(out["half"], 4)
		out["bundle"] = ship([5], update_stock=1)
		bundle_only(out["bundle"])
		out["bundle_open"] = ship([6], update_stock=1)
		bundle_only(out["bundle_open"])
		undispose(out["bundle_open"], 6)
		return out

	def test_the_registry_agrees_with_each_orders_own_serial_state(self):
		from ffl_core.reservations import counter_holds, si_pending_firearm_serials

		orders = self._orders()
		expected = {d["serial"]: si.name for si in orders.values()
			for d in si_pending_firearm_serials(frappe.get_doc("Sales Invoice", si.name))}
		self.assertEqual(expected, {f"{self.tag}{n}": orders[key].name
			for n, key in ((1, "open"), (4, "half"), (6, "bundle_open"))})
		del expected[f"{self.tag}6"]   # its invoice took the gun out of stock: to dispose, not on our shelf to hold
		held = {s: h["ref"] for s, h in counter_holds("BO-GUN").items()
			if h["kind"] == "sales_invoice" and s.startswith(self.tag)}
		self.assertEqual(held, expected)

	def test_finished_orders_add_no_queries(self):
		from ffl_core.reservations import counter_holds

		self._orders()
		counter_holds("BO-GUN")   # caches warm
		with self.assertQueryCount(14):
			counter_holds("BO-GUN")

	def test_many_items_at_once_answer_what_each_answers_alone(self):
		from ffl_core.reservations import counter_holds, counter_holds_of

		self._orders()
		codes = ["BO-GUN", "BO-ANTIQUE", "BO-ACC"]
		alone = {code: counter_holds(code) for code in codes}
		self.assertTrue(alone["BO-GUN"])
		self.assertEqual(counter_holds_of(codes), alone)
		self.assertEqual(counter_holds_of(["bo-gun"]), {"bo-gun": alone["BO-GUN"]})   # as the database matches it
		self.assertEqual(counter_holds_of([]), {})

	def test_a_disposition_is_found_by_its_invoice_or_serial_without_a_scan(self):
		keys = {r.Column_name for r in frappe.db.sql("show index from `tabFFL Disposition`", as_dict=True)
			if r.Seq_in_index == 1}
		self.assertLessEqual({"sales_invoice", "serial"}, keys)


class AnAntiqueOnAnOrderIsHeld(BuildOrderMixin, FrappeTestCase):
	"""An antique takes no 4473 and no disposition, so its order holds it until its stock leaves."""

	def _order(self, serial, customer, **over):
		from ffl_core.api.manual_order import create_order

		return create_order({"buyer_type": "individual", "customer": self._indiv(customer),
			"pos_profile": frappe.db.get_value("POS Profile", {"company": self.company, "disabled": 0}, "name"),
			"dispose_now": 0, "payment_received": 0, "pickup_in_store": 1,
			"items": [{"item_code": "BO-ANTIQUE", "qty": 1, "rate": 400, "serials": [serial]}], **over})["sales_invoice"]

	def _held_by(self, serial):
		from ffl_core.reservations import counter_holds
		return (counter_holds("BO-ANTIQUE").get(serial) or {}).get("ref")

	def test_a_sold_antique_is_not_sold_twice(self):
		from ffl_core.reservations import refuse_counter_order_serials, serial_shelf_state

		for serial, over in (("RSV-ANT-1", {}), ("RSV-ANT-2", {"pickup_in_store": 0, "ship_to": {
				"address_line1": "9 Test Ln", "city": "Springfield", "state": "TX", "pincode": "75024"}})):
			with self.subTest(serial):
				self._stocked_serial(serial, "BO-ANTIQUE")
				order = self._order(serial, "RSV Antique Buyer", **over)
				self.assertEqual(self._held_by(serial), order)
				self.assertFalse(serial_shelf_state(serial)["sellable"])
				with self.assertRaisesRegex(frappe.ValidationError, f"already held by {order}"):
					self._order(serial, "RSV Antique Second Buyer")
				ticket = frappe.new_doc("POS Invoice")
				ticket.append("items", {"item_code": "BO-ANTIQUE", "qty": 1, "serial_no": serial})
				with self.assertRaisesRegex(frappe.ValidationError, order):
					refuse_counter_order_serials(ticket)

	def test_the_hold_ends_when_the_antique_leaves_stock_and_does_not_come_back_with_it(self):
		from ffl_core.firearm import issue_antique_serial, transfer_serial

		serial = self._stocked_serial("RSV-ANT-3", "BO-ANTIQUE")
		order = self._order(serial, "RSV Antique Buyer")
		annex = self._make_warehouse("RSV Annex")
		transfer_serial("BO-ANTIQUE", serial, frappe.db.get_value("Serial No", serial, "warehouse"), annex)
		self.assertEqual(self._held_by(serial), order, "moved around the store, still the customer's")
		issue_antique_serial(serial)
		self.assertIsNone(self._held_by(serial))
		self._stocked_serial(serial, "BO-ANTIQUE")   # the store buys it back
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")
		self.assertIsNone(self._held_by(serial))

	def test_an_invoice_made_on_the_desk_does_not_hold_an_antique(self):
		serial = self._stocked_serial("RSV-ANT-4", "BO-ANTIQUE")
		self._ship(serial, item_code="BO-ANTIQUE", destination_ffl=None, update_stock=0)
		self.assertIsNone(self._held_by(serial))



class AnAuctionWithBidsIsAHold(FrappeTestCase):
	"""`gb_bid_locked` sits beside `gb_reserved`: same channel, its own words."""

	def test_the_lock_is_a_gunbroker_hold_that_names_the_listing(self):
		from ffl_core import reservations

		row = {"woo_reserved": 0, "woo_order": "", "gb_reserved": 0, "gb_order": "",
			"gb_bid_locked": 1, "gb_item_id": "16087230"}
		with patch.object(reservations, "_channel_fields_present",
				return_value=reservations.CHANNEL_RESERVE_FIELDS):
			held = reservations.channel_reservation("SN-1", row=row)
		self.assertEqual(held["channel"], reservations.CHANNEL_GUNBROKER)
		self.assertEqual(held["field"], reservations.BID_LOCK_FIELD)
		self.assertEqual(held["ref"], "16087230")
		reason = reservations.channel_hold_reason("SN-1", held)
		self.assertIn("bids in a GunBroker auction", reason)
		self.assertIn("16087230", reason)
		self.assertNotIn("already made", reason, "nothing has been sold yet")

	def test_gunbroker_does_not_see_its_own_promise_as_somebody_elses_hold(self):
		from ffl_core import reservations

		row = {"woo_reserved": 0, "woo_order": "", "gb_reserved": 0, "gb_order": "",
			"gb_bid_locked": 1, "gb_item_id": "16087230"}
		with patch.object(reservations, "_channel_fields_present",
				return_value=reservations.CHANNEL_RESERVE_FIELDS):
			self.assertIsNone(reservations.other_channel_reservation(
				"SN-1", own=reservations.CHANNEL_GUNBROKER, row=row))
			self.assertIsNotNone(reservations.other_channel_reservation(
				"SN-1", own=reservations.CHANNEL_WOO, row=row))
