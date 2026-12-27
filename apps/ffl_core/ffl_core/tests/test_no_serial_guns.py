"""Guns made without a serial number, taken in on the receiving screens.

The clerk ticks No serial number (and answers the pre-1968 question): the server names the gun
("NSN (POS 0001)") and the bound book records NSN. Two such guns of one model stay two guns from
the receipt to the sale. All data here is made up.
"""
from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import flt

from ffl_core import serials
from ffl_core.api.receive_goods import create_receive
from ffl_core.tests.test_receive_goods import ReceiveGoodsFixtures
from ffl_core.tests.test_trade_in_accessories import TradeInFixtures

KEY = r"^NSN \(POS \d{4}\)$"
GUN = {"manufacturer": "Remington", "model_name": "514", "firearm_type": "Rifle", "caliber": "22 LR"}


class ReceiveNoSerial(ReceiveGoodsFixtures):
	def _line(self, **over) -> dict:
		return {"item_code": "RG-FIREARM", "qty": 1, "rate": 100, "sell_price": 200, "serials": [],
			"no_serial_qty": 1, "no_serial_confirmed": 1, **GUN, **over}

	def _receive(self, **over) -> dict:
		return create_receive(self._payload(items=[self._line(**over)]))

	def test_two_on_one_line_are_two_guns(self):
		res = self._receive(qty=3, no_serial_qty=2, serials=["RNS-REAL-1"])
		self.assertEqual(len(set(res["no_serial"])), 2)
		for key in res["no_serial"]:
			self.assertRegex(key, KEY)
			sn = frappe.db.get_value("Serial No", key, ["status", "warehouse", "ledger_serial", "no_serial",
				"manufacturer", "model_name", "purchase_rate", "sell_price", "item_code"], as_dict=True)
			self.assertEqual((sn.status, sn.warehouse, sn.item_code), ("Active", self.warehouse, "RG-FIREARM"))
			self.assertEqual((sn.ledger_serial, sn.no_serial), ("NSN", 1))
			self.assertEqual((sn.manufacturer, sn.model_name, flt(sn.purchase_rate), flt(sn.sell_price)),
				("Remington", "514", 100.0, 200.0))
			self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Serial No", "reference_name": key,
				"content": ("like", "%Confirmed by%")}), "who confirmed it is on the gun's record")
		acqs = frappe.get_all("FFL Acquisition", {"purchase_receipt": res["name"], "docstatus": 1},
			["serial", "ledger_serial"])
		self.assertEqual(sorted((a.serial, a.ledger_serial) for a in acqs),
			sorted([("RNS-REAL-1", "RNS-REAL-1"), *((k, "NSN") for k in res["no_serial"])]))
		self.assertEqual(frappe.db.get_value("Serial No", "RNS-REAL-1", ["ledger_serial", "no_serial"]), ("RNS-REAL-1", 0))

	def test_the_bound_book_push_sends_nsn_and_the_key_as_external_id(self):
		from ffl_integrations.fastbound.client import FastBoundClient

		res = self._receive()
		acq = frappe.get_doc("FFL Acquisition", {"purchase_receipt": res["name"]})
		item = FastBoundClient._acquisition_payload(acq)["items"][0]
		self.assertEqual((item["serial"], item["externalId"]), ("NSN", res["no_serial"][0]))

	def test_refusals(self):
		for over, message in (
			({"no_serial_confirmed": 0}, "Confirm the gun was made without"),
			({"year_made": 1975}, "must have a serial number"),
			({"qty": 2}, "do not match"),
			({"no_serial_qty": 2}, "do not match"),
			({"serials": ["RNS-X"]}, "do not match"),
			({"no_serial_qty": -1, "qty": 1, "serials": ["RNS-Y", "RNS-Z"]}, "do not match"),
			({"no_serial_qty": 0, "serials": ["NSN"]}, "tick No serial number"),
			({"no_serial_qty": 0, "serials": ["NSN (POS 7777)"]}, "tick No serial number"),
		):
			with self.subTest(over), self.assertRaisesRegex(frappe.ValidationError, message):
				self._receive(**over)

	def test_a_made_up_serial_is_asked_about(self):
		over = {"no_serial_qty": 0, "serials": ["NSN88"]}
		with self.assertRaisesRegex(frappe.ValidationError, "tick No serial number"):
			self._receive(**over)
		res = self._receive(**over, confirmed_serials=["NSN88"])
		self.assertEqual(frappe.db.get_value("FFL Acquisition", {"purchase_receipt": res["name"]}, "ledger_serial"), "NSN88")
		self.assertEqual(frappe.db.get_value("Serial No", "NSN88", "no_serial"), 0)

	def test_only_a_serialized_firearm(self):
		with self.assertRaisesRegex(frappe.ValidationError, "do not match"):
			self._receive(item_code="RG-AMMO")

	def test_an_antique_is_named_too_and_stays_off_the_book(self):
		if not frappe.db.exists("Item", "RNS-ANTIQUE"):
			frappe.get_doc({"doctype": "Item", "item_code": "RNS-ANTIQUE", "item_name": "RNS-ANTIQUE", "item_group": "Rifle",
				"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1}).insert(ignore_permissions=True)
		res = self._receive(item_code="RNS-ANTIQUE", is_antique=1)
		self.assertEqual(serials.ledger_serial(res["no_serial"][0]), "NSN")
		self.assertFalse(frappe.db.exists("FFL Acquisition", {"purchase_receipt": res["name"]}))

	def test_a_transfer_and_a_consignment(self):
		customer = self._ensure_customer("RNS Consignor")
		res = create_receive(self._payload(is_ffl_transfer=1, transfer_for_customer=customer,
			items=[self._line(rate=0)]))
		self.assertEqual(frappe.db.get_value("Serial No", res["no_serial"][0], ["is_transfer_gun", "ledger_serial"]), (1, "NSN"))
		indiv = json.loads(self._indiv_payload("RNSC", acquisition_type="Consignment", seller_customer=customer))
		indiv["items"] = [self._line(rate=0)]
		res = create_receive(json.dumps(indiv))
		self.assertEqual(frappe.db.get_value("Serial No", res["no_serial"][0], ["is_consignment", "ledger_serial"]), (1, "NSN"))

	def test_storage_slot_and_cancel(self):
		res = self._receive(qty=2, no_serial_qty=2)
		pr = frappe.get_doc("Purchase Receipt", res["name"])
		with patch("frappe.enqueue"):
			pr.cancel()
		for key in res["no_serial"]:
			self.assertFalse(frappe.db.get_value("Serial No", key, "warehouse"))
			self.assertEqual(serials.ledger_serial(key), "NSN")


class TradeInNoSerial(TradeInFixtures):
	def _gun(self, suffix: str, **over) -> dict:
		return self._payload(suffix, **{"accessories": [], "serial_no": "", "no_serial": 1, "no_serial_confirmed": 1,
			"manufacturer": "Remington", "model_name": "514", "caliber": "22 LR", "firearm_type": "Rifle",
			"condition_grade": "Good", "acquisition_cost": 90, **over})

	def _draft(self, res) -> tuple:
		return frappe.db.get_value("FFL Acquisition", res["acquisition"], ["serial", "ledger_serial", "docstatus"])

	def test_credit_waits_for_checkout_and_keeps_its_name(self):
		res = self._as_counter(self._gun("nsa", apply_credit=1))
		key, ledger, docstatus = self._draft(res)
		self.assertRegex(key, KEY)
		self.assertEqual((ledger, docstatus), ("NSN", 0))
		self.assertRegex(res["item_code"], r"^UF-\d{8}-NSN")
		self.assertFalse(frappe.db.exists("Serial No", key))

		self._credit_invoice(res["credits"]).submit()
		self.assertEqual(self._draft(res), (key, "NSN", 1))
		sn = frappe.db.get_value("Serial No", key, ["status", "ledger_serial", "no_serial", "condition_grade",
			"purchase_rate", "item_code"], as_dict=True)
		self.assertEqual((sn.status, sn.ledger_serial, sn.no_serial, sn.condition_grade, flt(sn.purchase_rate), sn.item_code),
			("Active", "NSN", 1, "Good", 90.0, res["item_code"]))

	def test_rerun_takes_the_abandoned_draft(self):
		first = self._as_counter(self._gun("nsb", apply_credit=1, model_name="514-B"))
		second = self._as_counter(self._gun("nsb", apply_credit=1, model_name="514-B", acquisition_cost=120))
		self.assertEqual(first["acquisition"], second["acquisition"])
		self.assertEqual(flt(second["credit"]["rate"]), -120.0)
		self.assertEqual(self._draft(second)[1], "NSN")

	def test_a_second_gun_like_the_one_in_the_cart_is_another_gun(self):
		first = self._as_counter(self._gun("nsc", apply_credit=1, model_name="514-C"))
		second = self._as_counter(self._gun("nsc", apply_credit=1, model_name="514-C", cart_trade_ins=[first["acquisition"]]))
		self.assertNotEqual(first["acquisition"], second["acquisition"])
		self.assertNotEqual(self._draft(first)[0], self._draft(second)[0])
		self._credit_invoice(first["credits"] + second["credits"]).submit()
		for res in (first, second):
			self.assertEqual(frappe.db.get_value("Serial No", self._draft(res)[0], ["status", "ledger_serial"]), ("Active", "NSN"))

	def test_a_draft_on_a_held_sale_is_another_gun(self):
		first = self._as_counter(self._gun("nsd", apply_credit=1, model_name="514-D"))
		self._credit_invoice(first["credits"])
		second = self._as_counter(self._gun("nsd", apply_credit=1, model_name="514-D"))
		self.assertNotEqual(first["acquisition"], second["acquisition"])

	def test_redoing_the_amount_on_a_saved_ticket_keeps_the_gun(self):
		first = self._as_counter(self._gun("nsi", apply_credit=1, model_name="514-I"))
		ticket = self._credit_invoice(first["credits"])
		second = self._as_counter(self._gun("nsi", apply_credit=1, model_name="514-I", acquisition_cost=120,
			cart_trade_ins=[], cart_invoice=ticket.name))
		self.assertEqual(first["acquisition"], second["acquisition"])

	def test_pay_now(self):
		draft = self._as_counter(self._gun("nse", apply_credit=1, model_name="514-E"))
		key = self._draft(draft)[0]
		res = self._as_counter(self._gun("nse", payout_method="Cash", model_name="514-E"))
		self.assertEqual(frappe.db.get_value("Serial No", key, ["status", "ledger_serial", "no_serial", "condition_grade"]),
			("Active", "NSN", 1, "Good"))
		self.assertEqual(self._draft(res), (key, "NSN", 1))

	def test_a_made_up_serial_is_asked_about(self):
		over = {"no_serial": 0, "serial_no": "NONE-89", "apply_credit": 1}
		with self.assertRaisesRegex(frappe.ValidationError, "tick No serial number"):
			self._as_counter(self._gun("nsh", **over))
		res = self._as_counter(self._gun("nsh", **over, confirmed_serials=["NONE-89"]))
		self.assertEqual(self._draft(res)[:2], ("NONE-89", "NONE-89"))

	def test_antique_on_credit(self):
		over = {"is_antique": 1, "year_made": 1880, "model_name": "Rolling Block", "apply_credit": 1}
		first = self._as_counter(self._gun("nsf", **over))
		second = self._as_counter(self._gun("nsf", **over, acquisition_cost=95))
		key = frappe.db.get_value("Stock Entry Detail", {"parent": second["antique_receipt"]}, "serial_no")
		self.assertRegex(key, KEY)
		self.assertEqual(frappe.db.count("Stock Entry Detail", {"serial_no": key}), 1, "the re-run replaced the first receipt")
		self.assertTrue(first["antique_receipt"])
		self._credit_invoice(second["credits"]).submit()
		self.assertEqual(frappe.db.get_value("Serial No", key, ["status", "ledger_serial", "no_serial"]), ("Active", "NSN", 1))
		self.assertFalse(frappe.db.exists("FFL Acquisition", {"serial": key}))

	def test_refusals(self):
		for over, message in (({"no_serial_confirmed": 0}, "Confirm the gun was made without"),
				({"serial_no": "A1"}, "Do not do both"), ({"no_serial": 0}, "Missing required"),
				({"no_serial": 0, "serial_no": "NSN"}, "tick No serial number"),
				({"no_serial": 0, "serial_no": "NSN (POS 7777)"}, "tick No serial number")):
			with self.subTest(over), self.assertRaisesRegex(frappe.ValidationError, message):
				self._as_counter(self._gun("nsg", apply_credit=1, **over))


class SellNoSerial(TradeInFixtures):
	"""Two no-serial guns of one model, bought and sold one at a time at the register."""

	ITEM = "NSS-514"

	def setUp(self) -> None:
		super().setUp()
		if not frappe.db.exists("Item", self.ITEM):
			frappe.get_doc({"doctype": "Item", "item_code": self.ITEM, "item_name": "Remington 514", "item_group": "Rifle",
				"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1, "firearm_type": "Rifle",
				}).insert(ignore_permissions=True)

	def _buy(self) -> str:
		res = self._as_counter(self._payload("nss", accessories=[], serial_no="", no_serial=1, no_serial_confirmed=1,
			item_code=self.ITEM, firearm_type="Rifle", acquisition_cost=90, retail_price=200, payout_method="Cash"))
		return res["no_serial"][0]

	def _sell(self, key: str):
		from ffl_core.tests.test_trade_in_accessories import SELLER

		inv = frappe.new_doc("POS Invoice")
		inv.update({"pos_profile": "FFL Test", "customer": SELLER})
		inv.append("items", {"item_code": self.ITEM, "qty": 1, "rate": 200, "price_list_rate": 200, "serial_no": key,
			"use_serial_batch_fields": 1, "warehouse": self.warehouse})
		inv.set_missing_values()
		inv.items[0].rate = inv.items[0].price_list_rate = 200
		inv.flags.ignore_permissions = True
		inv.save()
		inv.payments = []
		inv.append("payments", {"mode_of_payment": "Cash", "amount": inv.grand_total})
		inv.update({"form_4473_status": "Completed", "nics_status": "Proceed"})
		inv.save()
		return inv

	def test_each_sale_takes_its_own_gun(self):
		from ffl_core.tests.test_trade_in_accessories import SELLER

		first, second = self._buy(), self._buy()
		self.assertNotEqual(first, second)
		inv = self._sell(first)
		with self.assertRaisesRegex(frappe.ValidationError, "no completed 4473"):
			frappe.get_doc("POS Invoice", inv.name).submit()
		frappe.db.savepoint("after_refusal")
		disp = frappe.get_doc({"doctype": "FFL Disposition", "disposition_date": frappe.utils.now_datetime(),
			"disposition_type": "Retail Sale", "customer": SELLER, "company": self.company, "item": self.ITEM,
			"serial": first, "linked_pos_invoice": inv.name, "form_4473_status": "Completed", "nics_status": "Proceed",
			"fastbound_id": "FB-NSS-1"})
		disp.insert(ignore_permissions=True)
		disp.submit()
		self.assertEqual(disp.ledger_serial, "NSN")
		# The other gun's 4473 is not this one's.
		other = self._sell(second)
		with self.assertRaisesRegex(frappe.ValidationError, "no completed 4473"):
			frappe.get_doc("POS Invoice", other.name).submit()
		with patch("frappe.enqueue"):
			frappe.get_doc("POS Invoice", inv.name).submit()
		self.assertEqual(frappe.db.get_value("POS Invoice", inv.name, "docstatus"), 1)

		html = frappe.get_print("POS Invoice", inv.name, print_format="POS Receipt", no_letterhead=1)
		self.assertIn("SN: NSN<", html)
		self.assertNotIn("(POS", html)
		self.assertEqual(frappe.db.get_value("POS Invoice Item", {"parent": inv.name}, "serial_no"), first,
			"printing changes no record")
