"""A GunBroker buyer collects the gun here: real order, ticket, 4473 record, merge and invoice.

Only GunBroker's network is faked. The money must be booked once, on the GunBroker invoice; the
gun must leave once, on the ticket; and the ticket must never be a way to give anything else away.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, nowdate

from ffl_core.api.pos_consolidate import _consolidate_once
from ffl_core.tests.pos_opening import ensure_pos_profile, todays_pos_opening
from ffl_integrations.fastbound.pos_4473 import attest_paper_4473
from ffl_integrations.gunbroker import fulfillment, orders, pickup, revenue
from ffl_integrations.tests.gb_model_fixtures import AMMO, MODEL, SINGLE
from ffl_integrations.tests.test_gunbroker_model_accounting import FFL, _BookedCase

OURS = "1-99-888-01-2D-09997"


class _PickupCase(_BookedCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.db.set_single_value("FFL Settings", {"own_ffl_license": OURS, "paper_4473_mode": 1})
		frappe.clear_document_cache("FFL Settings", "FFL Settings")
		cls.addClassCleanup(frappe.clear_document_cache, "FFL Settings", "FFL Settings")

	def setUp(self):
		super().setUp()
		self._start(patch.object(frappe.db, "commit"))   # the merge at Complete Order commits
		todays_pos_opening(self.company, ensure_pos_profile(self.company))
		self.gun = self.stock("GBP-GUN", item=SINGLE, rate=210)
		self.order = self.pickup_order(f"{SINGLE}::{self.gun}")

	def pickup_order(self, sku, **kw):
		return self.paid_order(**{"qty": 1, "sku": sku, "ffl_number": OURS, **kw})

	def open(self, order=None):
		name = pickup.pickup_gb_order((order or self.order).name)["pos_invoice"]
		return frappe.get_doc("POS Invoice", name) if name else None

	def hand_over(self, ticket):
		attest_paper_4473(ticket.name)
		ticket.reload()
		ticket.submit()
		_consolidate_once(ticket.name)
		self.order.reload()
		return ticket

	def booked(self, ticket):
		"""The ticket after its 4473."""
		attest_paper_4473(ticket.name)
		ticket.reload()
		return ticket

	def void_4473(self, ticket):
		for name in frappe.get_all("FFL Disposition", filters={"linked_pos_invoice": ticket.name, "docstatus": 1}, pluck="name"):
			frappe.get_doc("FFL Disposition", name).cancel()

	def undo(self, ticket):
		"""The bookkeeper's way back: the bound-book entry, the merge, then the ticket."""
		self.void_4473(ticket)
		merge = frappe.db.get_value("POS Invoice Reference", {"pos_invoice": ticket.name, "docstatus": 1}, "parent")
		if merge:
			frappe.get_doc("POS Invoice Merge Log", merge).cancel()
		ticket.reload()
		ticket.cancel()
		self.order.reload()

	def gunbroker_says(self, status, order=None):
		order = order or self.order
		self.ingest(self.detail(qty=1, order_id=order.gb_order_id, sku=f"{SINGLE}::{self.gun}", ffl_number=OURS, status=status))
		order.reload()

	def dealer(self, number="1-99-888-01-3B-44556"):
		if not frappe.db.exists("ATF FFL Record", number):
			frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": number, "licensee_name": "Buyer Dealer",
				"street": "1 A St", "city": "Austin", "state": "TX", "zip": "78701",
				"expiry_date": add_days(nowdate(), 365)}).insert(ignore_permissions=True)
		return {"is_ffl_dealer": 1, "ffl_number": number, "atf_ffl_record": number, "ez_check_status": "Verified",
			"ffl_expiry_date": add_days(nowdate(), 300)}

	def card(self, order=None):
		return next((r for r in fulfillment.list_pending_gb_orders()
			if r["gunbroker_order"] == (order or self.order).name), None)


class ThePickup(_PickupCase):
	def test_the_card_offers_pickup_then_the_ticket_and_never_dispose_or_ship(self):
		card = self.card()
		self.assertEqual((card["store_pickup"], card["pickup_invoice"], card["pickup_block"]), (True, None, ""))
		self.assertFalse(card["ffl_expired"])
		ticket = self.open()
		self.assertEqual(self.card()["pickup_invoice"], ticket.name)
		self.assertEqual(self.open().name, ticket.name)
		for refused in (fulfillment.dispose_gb_order, fulfillment.push_gb_shipment):
			with self.assertRaisesRegex(frappe.ValidationError, "Click Pickup"), \
					patch.object(fulfillment, "_shipstation_enabled", return_value=True):
				refused(self.order.name)

	def test_the_ticket_is_free_and_stays_free(self):
		ticket = self.open()
		self.assertEqual([(r.item_code, r.serial_no, flt(r.rate)) for r in ticket.items], [(SINGLE, self.gun, 0.0)])
		self.assertEqual((flt(ticket.grand_total), flt(ticket.paid_amount), ticket.taxes), (0.0, 0.0, []))
		ticket.items[0].update({"rate": 499, "price_list_rate": 499})
		ticket.payments[0].amount = 499
		ticket.save()
		self.assertEqual((flt(ticket.grand_total), flt(ticket.payments[0].amount)), (0.0, 0.0))

	def test_nothing_is_booked_until_the_buyer_has_the_gun(self):
		ticket = self.open()
		self.assertIsNone(self.invoice(self.order))
		with self.assertRaisesRegex(frappe.ValidationError, "4473"):
			ticket.submit()
		self.order.reload()
		self.assertEqual((self.order.order_status, self.held_by(self.gun)), ("Pending Fulfillment", (True, self.order.name)))

	def test_the_sale_is_booked_once_and_the_gun_leaves_once(self):
		ticket = self.hand_over(self.open())
		si = self.invoice(self.order)
		self.assertEqual((si.docstatus, flt(si.grand_total), flt(si.outstanding_amount), si.update_stock, si.name),
			(1, 629.0, 0.0, 0, self.order.sales_invoice))
		self.assertFalse(si.ffl_destination_ffl)
		self.assertTrue(self.order.fee_accrual_je and self.order.payment_entry)
		self.assertEqual(frappe.db.get_value("Serial No", self.gun, "status"), "Delivered")
		out = frappe.get_all("Serial and Batch Entry", filters={"serial_no": self.gun, "docstatus": 1, "is_outward": 1},
			pluck="parent")
		self.assertEqual(len(out), 1)
		merged = frappe.db.get_value("POS Invoice", ticket.name, "consolidated_invoice")
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", merged, "grand_total")), 0.0)
		self.assertEqual(frappe.get_all("FFL Disposition", filters={"serial": self.gun, "docstatus": 1},
			fields=["disposition_type", "linked_pos_invoice", "gunbroker_order", "customer"]),
			[{"disposition_type": "Retail Sale", "linked_pos_invoice": ticket.name, "gunbroker_order": self.order.name,
				"customer": si.customer}])
		self.assertEqual((self.order.order_status, bool(self.order.picked_up_at)), ("Transferred", True))
		self.assertEqual(self.held_by(self.gun), (False, ""))
		self.assertIsNone(self.card())

	def test_the_sales_report_shows_one_sale_at_the_guns_cost(self):
		from ffl_core.ffl_core.report.sales_report import sales_report

		ticket = self.hand_over(self.open())
		merged = frappe.db.get_value("POS Invoice", ticket.name, "consolidated_invoice")
		rows = sales_report.execute(frappe._dict(from_date=nowdate(), to_date=nowdate(), view="Order"))[1]
		mine = {r.get("invoice"): r for r in rows if r.get("invoice") in (self.order.sales_invoice, ticket.name, merged)}
		self.assertEqual(list(mine), [self.order.sales_invoice])
		row = mine[self.order.sales_invoice]
		self.assertEqual((flt(row["cost"]), bool(row.get("cost_pending_delivery")), row["channel"]), (210.0, False, "GunBroker"))

	def test_the_invoice_is_dated_the_day_the_gun_left(self):
		ticket = self.open()
		attest_paper_4473(ticket.name)
		frappe.db.set_value("FFL Disposition", {"linked_pos_invoice": ticket.name}, "disposition_date",
			f"{add_days(nowdate(), -3)} 10:00:00")
		ticket.reload()
		ticket.submit()
		self.assertEqual(str(self.invoice(self.order).posting_date), nowdate())

	def test_an_invoice_that_fails_leaves_the_gun_out_and_the_card_up(self):
		with patch("ffl_integrations.gunbroker.revenue.create_sales_invoice_for_gb_order", side_effect=RuntimeError("x")), \
				patch.object(fulfillment, "safe_log_error"):
			self.hand_over(self.open())
		card = self.card()
		self.assertEqual((card["disposed"], card["sales_invoice_posted"]), (True, False))
		from ffl_integrations.gunbroker.revenue import create_gb_invoice_now
		create_gb_invoice_now(self.order.name)
		self.assertEqual(self.invoice(self.order).docstatus, 1)
		self.assertIsNone(self.card())

	def test_loose_stock_on_the_order_leaves_with_the_gun(self):
		receipt = frappe.get_doc({"doctype": "Stock Entry", "company": self.company,
			"stock_entry_type": "Material Receipt",
			"items": [{"item_code": AMMO, "qty": 5, "t_warehouse": self.warehouse, "basic_rate": 1}]})
		receipt.insert(ignore_permissions=True)
		receipt.submit()
		on_hand = lambda: flt(frappe.db.get_value("Bin", {"item_code": AMMO, "warehouse": self.warehouse}, "actual_qty"))
		before = on_hand()
		self.order.append("lines", {"gb_item_id": "77", "sku": AMMO, "item_code": AMMO, "qty": 2, "unit_price": 0})
		self.order.save(ignore_permissions=True)
		ticket = self.hand_over(self.open())
		self.assertEqual((len(ticket.items), on_hand()), (1, before - 2))

	def test_an_order_with_no_gun_is_finished_on_the_spot(self):
		receipt = frappe.get_doc({"doctype": "Stock Entry", "company": self.company,
			"stock_entry_type": "Material Receipt",
			"items": [{"item_code": AMMO, "qty": 5, "t_warehouse": self.warehouse, "basic_rate": 1}]})
		receipt.insert(ignore_permissions=True)
		receipt.submit()
		order = self.pickup_order(AMMO, ffl_required=False)
		self.assertIsNone(self.open(order))
		order.reload()
		self.assertEqual((order.order_status, self.invoice(order).docstatus), ("Transferred", 1))

	def test_gunbroker_is_told_once(self):
		self.hand_over(self.open())
		with patch("ffl_integrations.gunbroker.client.GunBrokerClient.from_settings") as client:
			pickup.tell_gunbroker(self.order.name)
			pickup.tell_gunbroker(self.order.name)
		client.return_value.set_order_flags.assert_called_once_with(self.order.gb_order_id, OrderShipped=True)


	def test_a_lost_transaction_is_not_a_finished_sale(self):
		"""The database drops the request while the buyer's invoice is made: the register must be told, whether the
		error arrives as a deadlock, as the missing savepoint it left, or not at all."""
		ticket = self.booked(self.open())
		frappe.db.savepoint("request")

		def lost(error):
			def lose(*args, **kwargs):
				frappe.db.rollback(save_point="request")   # every savepoint set since is gone, as after a deadlock
				if error:
					raise error
			return lose

		for error in (frappe.QueryDeadlockError(1213, "Deadlock found"), RuntimeError("SAVEPOINT x does not exist"), None):
			with self.subTest(error=error), patch.object(revenue, "_build_invoice", side_effect=lost(error)), \
					self.assertRaises(frappe.QueryDeadlockError):
				frappe.get_doc("POS Invoice", ticket.name).submit()
			frappe.db.savepoint("request")
		order = self.pickup_order(f"{SINGLE}::{self.stock('GBP-LOST', item=SINGLE)}", ffl_number=FFL)
		frappe.db.savepoint("request")
		with patch.object(revenue, "_build_invoice", side_effect=lost(None)), self.assertRaises(frappe.QueryDeadlockError):
			fulfillment.dispose_gb_order(order.name)

	def test_an_invoice_that_fails_half_way_is_a_draft_again(self):
		with patch("ffl_integrations.gunbroker.doc_events.on_invoice_change",
				side_effect=lambda doc, *a, **k: doc.doctype == "Sales Invoice" and doc.gunbroker_order and frappe.throw("x")), \
				patch.object(fulfillment, "safe_log_error"):
			self.hand_over(self.open())
		self.assertEqual(self.invoice(self.order).docstatus, 0)
		revenue.create_gb_invoice_now(self.order.name)
		self.assertEqual((self.invoice(self.order).docstatus, self.card()), (1, None))

	def test_a_counter_clerk_books_the_receipt_too(self):
		"""Sales User and Stock User run the register; neither may make a Payment Entry."""
		clerk = "gb-pickup-clerk@example.com"
		if not frappe.db.exists("User", clerk):
			frappe.get_doc({"doctype": "User", "email": clerk, "first_name": "Clerk", "send_welcome_email": 0,
				"roles": [{"role": "Sales User"}, {"role": "Stock User"}]}).insert(ignore_permissions=True)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(clerk)
		self.assertFalse(frappe.has_permission("Payment Entry", "create"))
		frappe.db.set_value("GunBroker Order", self.order.name, "payment_amount", 679)   # $50 more than the total
		self.booked(self.open()).submit()
		self.assertEqual(frappe.session.user, clerk)
		frappe.set_user("Administrator")
		self.order.reload()
		self.assertEqual(flt(self.invoice(self.order).outstanding_amount), 0.0)
		self.assertEqual([flt(frappe.db.get_value("Payment Entry", name, "paid_amount"))
			for name in (self.order.payment_entry, self.order.gb_overpayment_pe)], [629.0, 50.0])


class ADealerCollects(_PickupCase):
	def test_a_dealers_ticket_does_not_let_an_invoice_move_the_gun(self):
		"""The invoice books the money. One that takes the gun out again needs its own 4473."""
		from ffl_core.compliance.firearm import require_4473_and_nics_for_firearm_sale

		frappe.db.set_value("Customer", revenue.resolve_customer(self.order), self.dealer())
		self.open().submit()
		values = dict(doctype="Sales Invoice", docstatus=1, customer=None, gunbroker_order=self.order.name,
			items=[frappe._dict(item_code=SINGLE, serial_no=self.gun)])
		require_4473_and_nics_for_firearm_sale(SimpleNamespace(update_stock=0, **values))
		with self.assertRaisesRegex(frappe.ValidationError, "4473"):
			require_4473_and_nics_for_firearm_sale(SimpleNamespace(update_stock=1, **values))

	def test_a_buyer_who_is_a_dealer_is_booked_once_too(self):
		"""No 4473 for a dealer: the merged invoice books the transfer, the GunBroker invoice only the money."""
		buyer = revenue.resolve_customer(self.order)
		frappe.db.set_value("Customer", buyer, self.dealer())
		ticket = self.open()
		ticket.submit()
		_consolidate_once(ticket.name)
		self.the_dealer_has_it(buyer)

	def test_a_dealer_put_on_the_ticket_does_not_stop_the_invoice(self):
		dealer = frappe.get_doc({"doctype": "Customer", "customer_name": "Buyer Dealer LLC", "customer_type": "Company",
			**self.dealer("1-99-888-01-3B-44557")})
		dealer.insert(ignore_permissions=True)
		frappe.db.set_value("Customer", dealer.name, self.dealer("1-99-888-01-3B-44557"))
		ticket = self.open()
		ticket.update({"customer": dealer.name, "customer_name": None, "contact_person": None, "customer_address": None})
		ticket.save()
		ticket.submit()
		_consolidate_once(ticket.name)
		self.the_dealer_has_it(dealer.name)

	def the_dealer_has_it(self, dealer):
		self.order.reload()
		si = self.invoice(self.order)
		self.assertEqual((si.docstatus, si.update_stock, flt(si.outstanding_amount)), (1, 0, 0.0))
		self.assertFalse(frappe.db.exists("Stock Ledger Entry", {"voucher_no": si.name}))
		self.assertEqual(frappe.get_all("FFL Disposition", filters={"serial": self.gun, "docstatus": 1},
			fields=["disposition_type", "customer"]), [{"disposition_type": "Dealer Transfer", "customer": dealer}])
		self.assertEqual(frappe.db.get_value("Serial No", self.gun, "status"), "Delivered")
		self.assertIsNone(self.card())


class AfterThePickup(_PickupCase):
	def credit(self, si):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		note = make_sales_return(si.name)
		note.insert(ignore_permissions=True)
		note.submit()
		return note

	def test_a_refund_can_be_credited(self):
		self.hand_over(self.open())
		note = self.credit(self.invoice(self.order))
		self.assertEqual((note.docstatus, note.update_stock), (1, 0))

	def test_and_still_once_the_gun_is_back(self):
		ticket = self.hand_over(self.open())
		self.undo(ticket)
		self.assertEqual(self.credit(self.invoice(self.order)).docstatus, 1)

	def test_a_credit_note_that_moves_the_gun_is_not_let_through(self):
		from ffl_core.compliance.firearm import require_4473_and_nics_for_firearm_sale

		self.hand_over(self.open())
		doc = SimpleNamespace(doctype="Sales Invoice", docstatus=1, is_return=1, update_stock=1, customer=None,
			return_against=self.order.sales_invoice, items=[frappe._dict(item_code=SINGLE, serial_no=self.gun)])
		with self.assertRaisesRegex(frappe.ValidationError, "4473"):
			require_4473_and_nics_for_firearm_sale(doc)

	def test_a_refunded_sale_whose_invoice_was_cancelled_is_finished(self):
		self.hand_over(self.open())
		self.invoice(self.order).cancel()
		self.assertEqual(self.card()["sales_invoice_posted"], False)   # cancelled by mistake: Create Invoice is the way back
		self.gunbroker_says(orders.REFUND_STATUS)
		self.assertIsNone(self.card())
		from ffl_integrations.gunbroker import audit
		frappe.db.set_value("FFL Disposition", {"gunbroker_order": self.order.name}, "creation", add_days(nowdate(), -30))
		mine = lambda: [line for line in audit.disposed_no_si() if self.order.name in line]
		self.assertIn("Refund Handled At", mine()[0])   # and not: make the invoice again
		frappe.db.set_value("GunBroker Order", self.order.name, "refund_handled_at", nowdate())
		self.assertEqual(mine(), [])


class WhatATicketMayCarry(_PickupCase):
	def test_only_the_orders_own_gun(self):
		other = self.stock("GBP-OTHER", item=SINGLE)
		ticket = self.open()
		ticket.append("items", {"item_code": SINGLE, "qty": 1, "rate": 0, "serial_no": other,
			"use_serial_batch_fields": 1, "warehouse": self.warehouse})
		with self.assertRaisesRegex(frappe.ValidationError, "is not on GunBroker order"):
			ticket.save()
		ticket.reload()
		ticket.items[0].serial_no = other
		with self.assertRaisesRegex(frappe.ValidationError, "is not on GunBroker order"):
			ticket.save()

	def test_the_link_does_not_make_any_sale_free(self):
		other = self.stock("GBP-SHELF", item=SINGLE)
		profile = frappe.db.get_value("POS Opening Entry", {"user": frappe.session.user, "status": "Open"}, "pos_profile")
		for order in (self.order.name, self.pickup_order(SINGLE, ffl_number=FFL).name):
			doc = frappe.new_doc("POS Invoice")
			doc.update({"pos_profile": profile, "company": self.company, "gunbroker_order": order,
				"customer": frappe.db.get_value("Customer", {}, "name")})
			doc.append("items", {"item_code": SINGLE, "qty": 1, "rate": 499, "serial_no": other,
				"use_serial_batch_fields": 1, "warehouse": self.warehouse})
			doc.set_missing_values()
			with self.assertRaises(frappe.ValidationError):
				doc.insert(ignore_permissions=True)

	def test_every_gun_on_the_order_goes_on_the_one_ticket(self):
		ticket = self.open()
		attest_paper_4473(ticket.name)
		second = self.stock("GBP-TWO", item=SINGLE)
		self.order.reload()
		self.order.append("serials", {"gb_item_id": "88", "item_code": SINGLE, "confirmed_serial": second})
		self.order.save(ignore_permissions=True)
		ticket.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "Hand over the whole order"):
			ticket.submit()

	def test_an_order_cancelled_while_the_4473_ran_hands_nothing_over(self):
		ticket = self.open()
		attest_paper_4473(ticket.name)
		self.order.reload()
		orders.release_order_serials(self.order, order_status="Cancelled")
		ticket.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "not waiting for a pickup"):
			ticket.submit()

	def test_a_ticket_whose_order_is_gone_can_be_deleted_once_its_4473_is_voided(self):
		from ffl_core.reservations import serial_shelf_state
		from ffl_integrations.fastbound.pos_4473_recovery import manager_redo_4473

		ticket = self.booked(self.open())
		entry = frappe.db.get_value("FFL Disposition", {"linked_pos_invoice": ticket.name}, "name")
		self.gunbroker_says(orders.CANCELLED_STATUS)
		with self.assertRaisesRegex(frappe.ValidationError, "Redo 4473 first"):
			ticket.save()
		with self.assertRaises(frappe.LinkExistsError):   # the entry stands
			frappe.delete_doc("POS Invoice", ticket.name)
		manager_redo_4473(ticket.name, "the buyer backed out")
		frappe.delete_doc("POS Invoice", ticket.name)
		self.assertTrue(serial_shelf_state(self.gun)["sellable"])
		self.assertEqual(frappe.db.get_value("FFL Disposition", entry, ["docstatus", "serial"]), (2, self.gun))
		# The ticket's number and the manager's reason stay with the entry, and no other sale gets the number.
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": entry,
			"content": ("like", f"%{ticket.name}%the buyer backed out%")}))
		self.gun = self.stock("GBP-NEXT", item=SINGLE)
		self.assertNotEqual(self.open(self.pickup_order(f"{SINGLE}::{self.gun}")).name, ticket.name)

	def test_the_gun_is_settled_once_its_4473_is_done(self):
		one, two = self.stock("GBP-ONE", item=MODEL), self.stock("GBP-TWO", item=MODEL)
		order = self.pickup_order(MODEL)
		unit = f"{order.serials[0].gb_item_id}:{order.serials[0].unit_index}"
		self.assign(order, unit, one)
		order.reload()
		ticket = self.booked(self.open(order))
		for change in (lambda: self.assign(order, unit, two), lambda: self.assign(order, unit, ""),
				lambda: fulfillment.mark_gb_unit_refunded(order.name, unit)):
			with self.assertRaisesRegex(frappe.ValidationError, "Redo 4473"):
				change()
		self.void_4473(ticket)
		self.assign(order, unit, two)

	def test_it_cannot_be_merged_with_another_ticket(self):
		from ffl_core.api.merge_tickets import refusal

		self.assertIn("a GunBroker order pickup", refusal(self.open()))


class WhenItMayOpen(_PickupCase):
	def refused(self, message, **values):
		frappe.db.set_value("GunBroker Order", self.order.name, values)
		with self.assertRaisesRegex(frappe.ValidationError, message):
			self.open()

	def test_only_once_paid(self):
		self.refused("No payment has been recorded", payment_mode_used="")
		self.assertIn("payment", self.card()["pickup_block"])

	def test_not_on_layaway(self):
		self.refused("layaway", gb_status=orders.LAYAWAY_STATUS)

	def test_not_for_another_dealer(self):
		self.refused("not an in-store pickup", ffl_number=FFL)

	def test_a_gun_that_was_not_free_is_looked_at_again(self):
		profile = frappe.db.get_value("POS Opening Entry", {"user": frappe.session.user, "status": "Open"}, "pos_profile")
		gun = self.stock("GBP-PARKED", item=SINGLE)
		parked = frappe.new_doc("POS Invoice")
		parked.update({"pos_profile": profile, "company": self.company, "customer": revenue.resolve_customer(self.order)})
		parked.append("items", {"item_code": SINGLE, "qty": 1, "rate": 499, "serial_no": gun,
			"use_serial_batch_fields": 1, "warehouse": self.warehouse})
		parked.set_missing_values()
		parked.insert(ignore_permissions=True)
		order = self.pickup_order(f"{SINGLE}::{gun}")
		card = self.card(order)
		self.assertTrue(card["serial_errors"])
		self.assertEqual(card["pickup_block"], "")
		with self.assertRaisesRegex(frappe.ValidationError, "unresolved lines|no gun matched"):
			self.open(order)
		parked.delete()
		self.assertEqual(self.open(order).items[0].serial_no, gun)

	def test_our_own_licence_is_not_waited_for(self):
		frappe.db.set_value("GunBroker Order", self.order.name, "ffl_received", 0)
		self.assertTrue(self.open())


class ACancelledTicket(_PickupCase):
	def test_the_order_is_pending_again_and_the_second_pickup_books_no_second_sale(self):
		ticket = self.open()
		attest_paper_4473(ticket.name)
		ticket.reload()
		ticket.submit()
		self.order.reload()
		invoice = self.order.sales_invoice
		for name in frappe.get_all("FFL Disposition", filters={"linked_pos_invoice": ticket.name, "docstatus": 1}, pluck="name"):
			frappe.get_doc("FFL Disposition", name).cancel()
		ticket.reload()
		ticket.cancel()
		self.order.reload()
		self.assertEqual((self.order.order_status, self.order.picked_up_at, self.held_by(self.gun)),
			("Pending Fulfillment", None, (True, self.order.name)))
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoice, "docstatus"), 1)
		self.assertTrue(self.card()["store_pickup"])
		self.hand_over(self.open())
		self.assertEqual(self.order.sales_invoice, invoice)
		self.assertEqual(frappe.db.count("Sales Invoice", {"gunbroker_order": self.order.name, "docstatus": 1}), 1)

	def test_a_refunded_order_does_not_come_back(self):
		ticket = self.hand_over(self.open())
		self.gunbroker_says(orders.REFUND_STATUS)
		self.undo(ticket)
		self.finished_and_free()

	def test_nor_one_refunded_after_the_ticket_was_cancelled(self):
		self.undo(self.hand_over(self.open()))
		self.assertEqual(self.held_by(self.gun), (True, self.order.name))
		self.gunbroker_says(orders.REFUND_STATUS)
		self.finished_and_free()

	def test_the_books_are_asked_for_the_refund_once(self):
		from ffl_integrations.gunbroker import audit

		ticket = self.hand_over(self.open())
		self.gunbroker_says(orders.REFUND_STATUS)
		self.undo(ticket)
		frappe.db.set_value("GunBroker Order", self.order.name, "payment_received_on", add_days(nowdate(), -30))
		mine = lambda lines: [line for line in lines if self.order.name in line]
		self.assertEqual((len(mine(audit.status_conflict())), mine(audit.paid_not_disposed())), (1, []))

	def test_a_shipment_made_since_is_voided_when_gunbroker_cancels(self):
		self.undo(self.hand_over(self.open()))
		frappe.db.set_value("GunBroker Order", self.order.name, {"ffl_number": FFL, "shipstation_order_id": "SE-9",
			"shipstation_status": "Pending"})
		with patch("frappe.enqueue") as enqueue:
			self.gunbroker_says(orders.CANCELLED_STATUS)
		self.assertIn("ffl_integrations.gunbroker.orders.void_cancelled_shipment", [c.args[0] for c in enqueue.call_args_list if c.args])
		self.assertEqual((self.order.order_status, self.held_by(self.gun)), ("Cancelled", (False, "")))

	def test_loose_stock_leaves_once_however_the_order_goes_out(self):
		receipt = frappe.get_doc({"doctype": "Stock Entry", "company": self.company, "stock_entry_type": "Material Receipt",
			"items": [{"item_code": AMMO, "qty": 9, "t_warehouse": self.warehouse, "basic_rate": 1}]})
		receipt.insert(ignore_permissions=True)
		receipt.submit()
		on_hand = lambda: flt(frappe.db.get_value("Bin", {"item_code": AMMO, "warehouse": self.warehouse}, "actual_qty"))
		self.order.append("lines", {"gb_item_id": "77", "sku": AMMO, "item_code": AMMO, "qty": 3, "unit_price": 0})
		self.order.save(ignore_permissions=True)
		before = on_hand()
		self.undo(self.hand_over(self.open()))
		frappe.db.set_value("GunBroker Order", self.order.name, {"ffl_number": FFL, "ffl_received": 1})
		fulfillment.dispose_gb_order(self.order.name)
		self.assertEqual(on_hand(), before - 3)

	def finished_and_free(self):
		self.assertEqual((self.order.order_status, self.held_by(self.gun), self.card()), ("Cancelled", (False, ""), None))
		with self.assertRaisesRegex(frappe.ValidationError, "not pending fulfillment"):
			self.open()

	def test_the_buyer_has_it_sent_to_another_dealer_after_all(self):
		"""The invoice was posted for a pickup: the label and the invoice must follow the order's new dealer."""
		from ffl_integrations.shipstation import api as ss_api

		self.undo(self.hand_over(self.open()))
		frappe.db.set_value("GunBroker Order", self.order.name, {"ffl_number": FFL, "atf_ffl_record": FFL, "ffl_received": 1})
		sent = {}

		def create(doctype, name, build):
			sent.update(on=doctype, to=build(frappe._dict(config=frappe._dict(default_parcel_weight_oz=16)))["ship_to"])
			frappe.db.set_value(doctype, name, {"shipstation_order_id": "SE-7", "shipstation_status": "Pending"})
			return {"ok": True}

		with patch.object(fulfillment, "_shipstation_enabled", return_value=True), \
				patch.object(ss_api, "shipment_body", side_effect=lambda envelope, config: envelope), \
				patch.object(ss_api, "_create_or_adopt_and_stamp", side_effect=create):
			fulfillment.push_gb_shipment(self.order.name)
		self.assertEqual((sent["on"], sent["to"]["address_line1"]), ("GunBroker Order", "900 Dealer Row"))
		fulfillment.dispose_gb_order(self.order.name)
		si = self.invoice(self.order)
		self.assertEqual((si.name, si.ffl_destination_ffl, si.shipstation_order_id), (self.order.sales_invoice, FFL, "SE-7"))
		self.assertIn("Ships to FFL", si.remarks)
