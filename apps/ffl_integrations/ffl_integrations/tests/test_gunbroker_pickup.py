"""A GunBroker buyer collects the gun here: real order, ticket, 4473 record, merge and invoice.

Only GunBroker's network is faked. The money must be booked once, on the GunBroker invoice; the
gun must leave once, on the ticket; and the ticket must never be a way to give anything else away.
"""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, nowdate

from ffl_core.api.pos_consolidate import _consolidate_once
from ffl_core.tests.pos_opening import ensure_pos_profile, todays_pos_opening
from ffl_integrations.fastbound.pos_4473 import attest_paper_4473
from ffl_integrations.gunbroker import fulfillment, orders, pickup
from ffl_integrations.tests.gb_model_fixtures import AMMO, SINGLE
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
