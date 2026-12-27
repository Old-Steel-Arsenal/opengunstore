"""A gun a sales channel holds (a web order, a GunBroker order or auction bid) is not the counter's to
sell: ``reservations.refuse_channel_reserved_serials`` on POS Invoice / Sales Invoice / Delivery Note.
Nor is one sold on an open counter order: ``reservations.refuse_counter_order_serials`` on POS Invoice /
Sales Invoice.
Real register tickets on the pre-order hand-over fixtures (a register, an open shift, a gun of the
test's own, FastBound off); the channels' own fulfilment is proved in their apps' tests."""
from __future__ import annotations

import threading

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core import reservations
from ffl_core.tests.test_preorder import COMPANY, _checkout, _customer
from ffl_core.tests.test_preorder_handover import SHELF, _cover, _gun_in, _Handover, _serial

GATE = "ffl_core.reservations.refuse_channel_reserved_serials"
ORDER_GATE = "ffl_core.reservations.refuse_counter_order_serials"


def hold(serial: str, **fields) -> None:
	"""What a channel leaves on the gun it holds (each channel writes its own flag and reference)."""
	frappe.db.set_value("Serial No", serial, fields, update_modified=False)


class CounterSale(_Handover):

	def _gun(self) -> str:
		serial = _serial()
		_gun_in(self.gun, serial)
		return serial

	def _ticket(self, serial: str):
		inv = frappe.get_doc({"doctype": "POS Invoice", "company": COMPANY, "pos_profile": self.profile,
			"customer": _customer(), "items": [{"item_code": self.gun, "qty": 1, "rate": 900, "serial_no": serial,
				"use_serial_batch_fields": 1, "warehouse": SHELF}]})
		inv.set_missing_values()
		inv.flags.ignore_permissions = True
		return inv

	def _sell(self, serial: str):
		"""Rung up, the 4473 done, checked out: the submitted ticket."""
		ticket = self._ticket(serial).insert().name
		_cover(ticket, serial)
		return _checkout(ticket)

	def test_a_free_gun_sells(self):
		self.assertEqual(self._sell(self._gun()).docstatus, 1)

	def test_a_gun_a_web_order_holds_is_refused_and_the_order_named(self):
		serial = self._gun()
		hold(serial, woo_reserved=1, woo_order="WEB-ORDER-A")
		with self.assertRaisesRegex(frappe.ValidationError, f"{serial} is reserved by web order WEB-ORDER-A"):
			self._sell(serial)
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active", "still on the shelf")

	def test_a_gun_sold_on_gunbroker_after_the_ticket_was_parked_is_refused_at_checkout(self):
		serial = self._gun()
		ticket = self._ticket(serial).insert().name
		_cover(ticket, serial)
		hold(serial, gb_reserved=1, gb_order="GB-ORDER-A")
		with self.assertRaisesRegex(frappe.ValidationError, "reserved by gunbroker order GB-ORDER-A"):
			_checkout(ticket)

	def test_a_gun_with_bids_in_an_auction_is_refused(self):
		serial = self._gun()
		hold(serial, gb_bid_locked=1, gb_item_id="1234567")
		with self.assertRaisesRegex(frappe.ValidationError, "has bids in a GunBroker auction"):
			self._ticket(serial).insert()

	def test_a_stock_moving_invoice_and_a_delivery_note_are_refused_too(self):
		serial = self._gun()
		hold(serial, woo_reserved=1, woo_order="WEB-ORDER-A")
		for doctype in ("Sales Invoice", "Delivery Note"):
			doc = frappe.new_doc(doctype)
			doc.update({"company": COMPANY, "customer": _customer()})
			doc.append("items", {"item_code": self.gun, "qty": 1, "rate": 900, "serial_no": serial, "warehouse": SHELF})
			with self.assertRaisesRegex(frappe.ValidationError, "reserved by web order WEB-ORDER-A", msg=doctype):
				reservations.refuse_channel_reserved_serials(doc)

	def test_what_passes(self):
		"""A return, a merged invoice and a channel's own invoice (the web pickup ticket and the web /
		GunBroker revenue invoice) are not counter sales; nor is a gun whose hold was let go."""
		serial = self._gun()
		hold(serial, woo_reserved=1, woo_order="WEB-ORDER-A")
		ticket = self._ticket(serial)
		for flag in ({"is_return": 1}, {"is_consolidated": 1}, {"woo_online_order": "WEB-ORDER-A"},
				{"gunbroker_order": "GB-ORDER-A"}):
			probe = frappe.copy_doc(ticket)
			probe.update(flag)
			reservations.refuse_channel_reserved_serials(probe)
		hold(serial, woo_reserved=0, woo_order="")
		reservations.refuse_channel_reserved_serials(ticket)

	# ------------------------------------------------ guns sold on a counter order

	def _counter_order(self, serial: str, **over) -> str:
		"""A paid order for *serial*, waiting on Pending Order to ship to an FFL."""
		from ffl_core.api import manual_order
		from ffl_core.tests.test_build_order import DEST_FFL

		if not frappe.db.exists("ATF FFL Record", DEST_FFL):
			frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": DEST_FFL, "licensee_name": "Test FFL"}
				).insert(ignore_permissions=True)
		frappe.db.set_value("ATF FFL Record", DEST_FFL, {"street": "100 Test Pkwy", "city": "Springfield",
			"state": "TX", "zip": "75024", "expiry_date": frappe.utils.add_days(frappe.utils.nowdate(), 365)},
			update_modified=False)
		return manual_order.create_order({"buyer_type": "individual", "customer": _customer(),
			"pos_profile": self.profile, "destination_ffl": DEST_FFL, "dispose_now": 0, "payment_received": 1,
			"mode_of_payment": "Cash", "items": [{"item_code": self.gun, "qty": 1, "rate": 900,
				"serials": [serial]}], **over})["sales_invoice"]

	def test_a_gun_sold_on_an_open_counter_order_is_refused_and_the_order_named(self):
		from ffl_core.api import pos_ticket

		serial = self._gun()
		order = self._counter_order(serial)
		with self.assertRaisesRegex(frappe.ValidationError, f"{serial} is sold on order {order}"):
			self._ticket(serial).insert()
		with self.assertRaisesRegex(frappe.ValidationError, order):
			pos_ticket.open_ticket(_customer(), [{"item_code": self.gun, "serial_no": serial, "rate": 900}],
				company=COMPANY)
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active", "still on the shelf")

	def test_a_gun_sold_on_a_counter_order_after_the_ticket_was_parked_is_refused_at_checkout(self):
		serial = self._gun()
		other = self._gun()
		ticket = self._ticket(other).insert().name
		order = self._counter_order(serial)
		row = frappe.db.get_value("POS Invoice Item", {"parent": ticket}, "name")
		frappe.db.set_value("POS Invoice Item", row, "serial_no", serial)   # parked before the order took it
		_cover(ticket, serial)
		with self.assertRaisesRegex(frappe.ValidationError, f"{serial} is sold on order {order}"):
			_checkout(ticket)

	def test_an_order_claims_its_gun_as_it_submits(self):
		"""An order that defers its stock writes nothing else on the gun: without the claim a ticket
		submitted at the same moment would not collide with it (OneGunTwoRegisters)."""
		serial = self._gun()
		before = frappe.db.get_value("Serial No", serial, "modified")
		self._counter_order(serial)
		self.assertGreater(frappe.db.get_value("Serial No", serial, "modified"), before)

	def test_the_gun_sells_again_once_its_order_is_cancelled(self):
		from ffl_core.api import manual_order

		serial = self._gun()
		order = self._counter_order(serial)
		manual_order.cancel_order(order, "changed their mind", refund_mode="Cash")
		self.assertEqual(self._sell(serial).docstatus, 1)

	def test_a_gun_back_in_stock_after_its_order_shipped_sells(self):
		from ffl_core.api import manual_order

		serial = self._gun()
		manual_order.dispose_order(self._counter_order(serial))
		self.assertNotEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")
		_gun_in(self.gun, serial)
		self.assertEqual(self._sell(serial).docstatus, 1)

	def test_a_gun_returned_on_a_credit_note_sells_and_is_not_shipped_again(self):
		"""Shipped at once, sent back by the dealer: the credit note puts it in stock, then its disposition is cancelled."""
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		from ffl_core.api import manual_order

		serial = self._gun()
		order = self._counter_order(serial, dispose_now=1)
		disposition = frappe.get_doc("FFL Disposition", {"sales_invoice": order, "docstatus": 1})
		back = make_sales_return(order)
		back.flags.ignore_permissions = True
		back.insert()
		back.submit()
		disposition.flags.ignore_permissions = True
		disposition.cancel()
		self.assertEqual(frappe.db.get_value("Serial No", serial, "status"), "Active")

		self.assertNotIn(order, [r["sales_invoice"] for r in manual_order.list_pending_dispositions()])
		self.assertEqual(manual_order.dispose_order(order)["dispositions"], [], "nobody is shipping it")
		self.assertEqual(self._sell(serial).docstatus, 1)

	def test_a_ship_now_order_whose_disposition_was_cancelled_is_still_to_dispose(self):
		"""No credit note: the gun is gone and the book still owes its exit."""
		from ffl_core.api import manual_order

		serial = self._gun()
		order = self._counter_order(serial, dispose_now=1)
		disposition = frappe.get_doc("FFL Disposition", {"sales_invoice": order, "docstatus": 1})
		disposition.flags.ignore_permissions = True
		disposition.cancel()
		row = next(r for r in manual_order.list_pending_dispositions() if r["sales_invoice"] == order)
		self.assertTrue(row["needs_disposition"])
		self.assertEqual(manual_order.dispose_order(order)["disposed_count"], 1)

	def test_what_the_counter_order_gate_lets_pass(self):
		"""The order itself, its own pickup ticket, a return, a merged invoice and a channel's invoice."""
		serial = self._gun()
		order = self._counter_order(serial)
		reservations.refuse_counter_order_serials(frappe.get_doc("Sales Invoice", order))
		ticket = self._ticket(serial)
		for flag in ({"ffl_counter_order": order}, {"is_return": 1}, {"is_consolidated": 1},
				{"woo_online_order": "WEB-ORDER-A"}, {"gunbroker_order": "GB-ORDER-A"}):
			probe = frappe.copy_doc(ticket)
			probe.update(flag)
			reservations.refuse_counter_order_serials(probe)
		invoice = frappe.new_doc("Sales Invoice")
		invoice.update({"company": COMPANY, "customer": _customer()})
		invoice.append("items", {"item_code": self.gun, "qty": 1, "rate": 900, "serial_no": serial, "warehouse": SHELF})
		with self.assertRaisesRegex(frappe.ValidationError, order):
			reservations.refuse_counter_order_serials(invoice)


class Hooks(FrappeTestCase):

	def test_the_counter_order_gate_is_wired_after_the_serials_are_canonical(self):
		events = frappe.get_hooks("doc_events")
		for doctype in ("POS Invoice", "Sales Invoice"):
			validate = events[doctype]["validate"]
			self.assertIn(ORDER_GATE, validate, doctype)
			self.assertLess(validate.index("ffl_core.compliance.firearm.canonicalize_row_serials"),
				validate.index(ORDER_GATE), doctype)
		self.assertNotIn(ORDER_GATE, events["Delivery Note"]["validate"], "an order's own delivery is not a sale")

	def test_wired_after_the_serials_are_canonical(self):
		events = frappe.get_hooks("doc_events")
		for doctype in ("POS Invoice", "Sales Invoice", "Delivery Note"):
			validate = events[doctype]["validate"]
			self.assertIn(GATE, validate, doctype)
			self.assertLess(validate.index("ffl_core.compliance.firearm.canonicalize_row_serials"),
				validate.index(GATE), doctype)


class OneGunTwoRegisters(FrappeTestCase):
	"""Two sales of one gun submitted at the same moment: neither sees the other's rows, so each writes
	the gun's own row as it submits and the later one is refused."""

	def test_the_second_submit_is_refused(self):
		serial, site, sites = f"_T-CLAIM-{frappe.generate_hash(length=8)}", frappe.local.site, frappe.local.sites_path
		frappe.db.sql("INSERT INTO `tabSerial No` (name, serial_no, modified) VALUES (%s, %s, '2026-01-01')",
			(serial, serial))
		frappe.db.commit()   # the other session must see the gun (deleted in the finally below)
		errors = []

		def other_register():
			frappe.init(site=site, sites_path=sites)
			frappe.connect()
			try:
				reservations.claim_serials([serial])
				frappe.db.commit()
			except Exception as e:
				errors.append(e)
			finally:
				frappe.destroy()

		try:
			frappe.db.get_value("Serial No", serial, "modified")   # this register's snapshot
			thread = threading.Thread(target=other_register)
			thread.start()
			thread.join(timeout=60)
			self.assertEqual(errors, [])
			with self.assertRaisesRegex(frappe.ValidationError, f"{serial} was updated a moment ago by another sale"):
				reservations.claim_serials([serial])
			frappe.db.rollback()
			reservations.claim_serials([serial])   # tried again, it goes through
		finally:
			frappe.db.rollback()
			frappe.db.sql("DELETE FROM `tabSerial No` WHERE name = %s", (serial,))
			frappe.db.commit()   # removes the row committed above
