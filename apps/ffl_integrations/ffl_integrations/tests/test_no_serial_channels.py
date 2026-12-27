"""Two guns with no serial number on the sales channels, the shipping label and FastBound: outsiders read
NSN, the links back to the POS use the gun's own key, and NSN alone never picks a gun when it could be another."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core import serials
from ffl_integrations.fastbound import pos_4473_recovery, reconcile, webhook
from ffl_integrations.fastbound.client import FastBoundClient, FastBoundConfig, FastBoundError
from ffl_integrations.gunbroker import mapping as gb_mapping
from ffl_integrations.gunbroker import orders as gb_orders
from ffl_integrations.shipstation import api as shipstation

ITEM = "NSC-TEST-514"
WOO = "ffl_woo_sync.woocommerce.webhook"


class NoSerialChannels(FrappeTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		from ffl_integrations.tests import test_fastbound_importer as importer_tests
		importer_tests.FastBoundImporter._ensure_masters()
		cls.company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")
		if not frappe.db.exists("Item", ITEM):
			frappe.get_doc({"doctype": "Item", "item_code": ITEM, "item_name": "Remington 514", "item_group": "Used Firearm",
				"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1,
				"firearm_type": "Rifle"}).insert(ignore_permissions=True)

	def setUp(self) -> None:
		super().setUp()
		frappe.db.savepoint("no_serial_channels")
		self.addCleanup(frappe.db.rollback, save_point="no_serial_channels")
		self.a, self.b = serials.mint_no_serial_keys(2, confirmed=1)
		for key in (self.a, self.b):
			serials.register_no_serial_gun(key, ITEM, self.company)
			frappe.db.set_value("Serial No", key, {"status": "Active", "sell_price": 200}, update_modified=False)

	# ---- listings and orders

	def test_woocommerce_payloads(self):
		from ffl_woo_sync.woocommerce.mapping import serial_to_product_payload
		from ffl_woo_sync.woocommerce.webhook import _map_sku_to_pos

		for key in (self.a, self.b):
			payload = serial_to_product_payload(key, attr_ids={})
			self.assertEqual({m["key"]: m["value"] for m in payload["meta_data"]}["_osa_serial"], "NSN")
			self.assertEqual(_map_sku_to_pos(payload["sku"]), (ITEM, key))
			self.assertNotIn("(POS", payload["name"] + payload["description"])

	def test_gunbroker_sku_links_the_gun(self):
		for key in (self.a, self.b):
			line = frappe._dict(sku=gb_mapping.listing_sku(ITEM, key), serial_number="NSN", gb_item_id="1")
			self.assertLessEqual(len(line.sku), gb_mapping.SKU_MAX_LEN)
			self.assertEqual(gb_orders._match_serial(line, {}), (key, ""))
		for sku in ("", ITEM):  # typed on the website: which one is not known
			self.assertIsNone(gb_orders._match_serial(frappe._dict(sku=sku, serial_number="NSN", gb_item_id="1"), {})[0])
		frappe.db.set_value("Serial No", self.b, "status", "Delivered")
		self.assertIsNone(gb_orders._match_serial(frappe._dict(sku=ITEM, serial_number="NSN", gb_item_id="1"), {})[0])

	def test_gunbroker_payload_serial_number(self):
		ctx = {"serial": frappe.get_doc("Serial No", self.a), "item": frappe.get_doc("Item", ITEM)}
		with patch.object(gb_mapping, "listing_context", return_value=ctx), \
				patch.object(gb_mapping, "serial_category", return_value=1):
			try:
				payload = gb_mapping.build_listing_payload(self.a)["payload"]
			except ValueError as exc:
				self.skipTest(f"GunBroker Settings incomplete on this site: {exc}")
		self.assertEqual(payload["SerialNumber"], "NSN")
		self.assertTrue(payload["SKU"].endswith(self.a))

	def _web_order(self, confirmed=""):
		doc = frappe.get_doc({"doctype": "Woo Online Order", "woo_order_id": f"NSC-{frappe.generate_hash(length=8)}",
			"order_status": "Pending Fulfillment", "site": "retail", "customer_name": "Pat Example",
			"serials": [{"item_code": ITEM, "woo_line_id": "1", "unit_index": 0, "fulfillment": "local",
				"confirmed_serial": confirmed}]})
		doc.insert(ignore_permissions=True)
		return doc

	def _type(self, order, text) -> tuple:
		from ffl_woo_sync.woocommerce import webhook as woo

		with patch(f"{WOO}._enqueue_serial_or_item_push"), patch(f"{WOO}._queue_wc_order_note"), \
				patch(f"{WOO}._release_serial"):
			woo._apply_dealer_serial(order, order.serials[0], text)
		return order.serials[0].confirmed_serial or "", order.serials[0].reservation_error or ""

	def test_a_web_order_serial(self):
		self.assertEqual(self._type(self._web_order(), self.b), (self.b, ""))
		got, why = self._type(self._web_order(), "NSN")
		self.assertEqual(got, "")
		self.assertIn("2 guns in stock", why)
		# Staff "correcting" the key to the serial on the gun means the same gun.
		frappe.db.set_value("Serial No", self.b, {"woo_reserved": 0, "woo_order": ""})
		order = self._web_order(self.b)
		self.assertEqual(self._type(order, "nsn"), (self.b, ""))
		frappe.db.set_value("Serial No", self.b, {"status": "Delivered"})
		self.assertEqual(self._type(self._web_order(), "NSN"), (self.a, ""), "the only one left")

	def test_a_pick_on_the_pos_is_exact_and_the_listings_own_serial_means_its_gun(self):
		from ffl_woo_sync.woocommerce import webhook as woo

		for key in ("NSC-W", "NSC-W (POS 9002)"):
			frappe.get_doc({"doctype": "Serial No", "serial_no": key, "item_code": ITEM, "ledger_serial": "NSC-W"}).insert(
				ignore_permissions=True)
			frappe.db.set_value("Serial No", key, "status", "Active")
		order = self._web_order()
		self.assertIn("2 guns in stock", self._type(order, "NSC-W")[1])
		with patch(f"{WOO}._enqueue_serial_or_item_push"):
			woo._apply_dealer_serial(order, order.serials[0], "NSC-W", exact=True)
		self.assertEqual(order.serials[0].confirmed_serial, "NSC-W")

	def test_the_shipping_label(self):
		item = shipstation.parcel_item(ITEM, "Remington 514", [self.a, self.b], 2, 200, 16)
		self.assertEqual(item["name"], "Remington 514 (SN: NSN, NSN)")

	# ---- FastBound

	def _client(self, answers: dict) -> tuple[FastBoundClient, list]:
		client = FastBoundClient(FastBoundConfig(account_num="A", api_key="k", base_url="https://example.invalid",
			api_version="1.0", audit_user="u", timeout=5), session=MagicMock())
		calls = []

		def fake(method, path, *, params=None, json_body=None):
			calls.append((method, path))
			answer = answers.get(path)
			if isinstance(answer, Exception):
				raise answer
			return answer or {}

		client._request = fake
		return client, calls

	def _acq(self, key):
		from ffl_core.acquisition import record_firearm_acquisition

		return frappe.get_doc("FFL Acquisition", record_firearm_acquisition(item_code=ITEM, serial=key,
			source_type="FFL Dealer", source_name="EXAMPLE SUPPLY", source_ffl="9-99-999-99-9X-99997", cost=90,
			company=self.company))

	def test_a_duplicate_refusal_never_links_another_gun(self):
		refusal = FastBoundError("400: Remington 514 Rifle 22 LR NSN has already been acquired.", status_code=400)
		other = {"items": [{"id": "other", "serial": "NSN", "itemNumber": "7"}]}
		client, _calls = self._client({"Acquisitions/CreateAndCommit": refusal, "Items": other})
		with patch.object(client, "_resolve_existing_contact_id", return_value=None), \
				self.assertRaisesRegex(FastBoundError, "Duplicate Item Check") as cm:
			client.post_acquisition(self._acq(self.b))
		self.assertTrue(cm.exception.terminal)
		self.assertFalse(frappe.db.get_value("Serial No", self.b, "fastbound_item_id"))

	def test_only_our_own_lost_push_is_adopted(self):
		client, _calls = self._client({})
		acq = self._acq(self.a)
		ours = {**client._firearm_item_fields(ITEM, self.a), "id": "mine"}
		with patch.object(client, "find_item_by_external_id", return_value=ours):
			self.assertEqual(client._adopt_existing_item(acq)["items"][0]["fbItemId"], "mine")
		for other, message in (({"model": "15"}, "Duplicate Item Check"),  # a rolled-back receive left our key on it
				({"status": {"name": "Disposed"}}, "disposed or deleted")):
			with self.subTest(other), patch.object(client, "find_item_by_external_id", return_value={**ours, **other}), \
					self.assertRaisesRegex(FastBoundError, message):
				client._adopt_existing_item(acq)

	def test_a_twin_is_looked_up_by_its_item(self):
		for key, item in (("NSC-TWIN", "t1"), ("NSC-TWIN (POS 9001)", "t2")):
			frappe.get_doc({"doctype": "Serial No", "serial_no": key, "item_code": ITEM, "ledger_serial": "NSC-TWIN",
				"fastbound_item_id": item}).insert(ignore_permissions=True)
		self.assertFalse(serials.known_by_serial("NSC-TWIN"))
		client, calls = self._client({"Items/t1": {"id": "t1", "disposed": True}, "Items/t2": {"id": "t2", "dispositionId": "D"}})
		self.assertEqual(pos_4473_recovery._own_item(client, "NSC-TWIN")["id"], "t1")
		self.assertNotIn(("GET", "Items"), calls)

	def test_the_import_links_a_lost_push_and_stocks_nothing_twice(self):
		from ffl_integrations.fastbound import importer

		item = {"id": "fb-lost", "itemNumber": "77", "serial": "NSN", "externalId": self.a, "manufacturer": "Remington",
			"model": "514", "caliber": "22 LR", "type": "Rifle", "cost": 90}
		self.assertEqual(importer._upsert_one(item, aggregate_by="model", force_tag=True), "updated")
		self.assertEqual(frappe.db.get_value("Serial No", self.a, "fastbound_item_id"), "fb-lost")
		# Entered in FastBound by hand, so no externalId: the POS's unlinked gun may be the same one.
		if not frappe.db.exists("Brand", "Remington"):
			frappe.get_doc({"doctype": "Brand", "brand": "Remington"}).insert(ignore_permissions=True)
		frappe.db.set_value("Serial No", self.b, {"manufacturer": "Remington", "model_name": "514"})
		with self.assertRaisesRegex(FastBoundError, "not linked to FastBound"):
			importer._upsert_one({**item, "id": "fb-hand", "externalId": None}, aggregate_by="model", force_tag=True)

	def test_a_gun_is_looked_up_by_its_item_never_by_nsn(self):
		frappe.db.set_value("Serial No", self.a, "fastbound_item_id", "fb-a")
		client, calls = self._client({"Items/fb-a": {"id": "fb-a", "dispositionId": "D1"},
			"Items": {"items": [{"id": "x", "serial": "NSN", "dispositionId": "D-OTHER"}]}})
		self.assertIsNone(client._reacquired_item_id("NSN", "old", self.a))
		with patch.object(pos_4473_recovery, "_probe_client", return_value=client):
			rows, error = pos_4473_recovery._probe_fastbound([self.a, self.b])
		self.assertIsNone(error)
		self.assertEqual([r["disposition_id"] for r in rows], ["D1", ""])
		self.assertNotIn(("GET", "Items"), calls)
		with patch.object(reconcile.FastBoundClient, "from_settings", return_value=client):
			self.assertEqual(reconcile.match_serial_to_fastbound(self.b), {"ok": False, "reason": "not_found"})

	def test_a_finished_4473_finds_its_gun(self):
		frappe.db.set_value("Serial No", self.a, "fastbound_item_id", "fb-a")
		resolve = webhook._our_serials_from_fb_items
		self.assertEqual(resolve([{"id": "fb-a", "serial": "NSN"}, {"id": "fb-b", "externalId": self.b, "serial": "NSN"}]),
			[self.a, self.b])
		self.assertEqual(resolve([{"id": "fb-z", "serial": "NSN"}]), [])
		frappe.db.set_value("Serial No", self.b, {"ledger_serial": "NSC-B"})
		frappe.db.sql("update `tabSerial No` set ledger_serial = concat('X', name) where ledger_serial = 'NSN' and name != %s", self.a)
		self.assertEqual(resolve([{"id": "fb-z", "serial": "NSN"}]), [], "our one NSN gun is another bound-book item")
		frappe.db.set_value("Serial No", self.a, "fastbound_item_id", "")
		self.assertEqual(resolve([{"id": "fb-z", "serial": "NSN"}]), [], "nor is one whose push failed a match")

	def test_reconcile_refuses_another_guns_item(self):
		frappe.db.set_value("Serial No", self.a, "fastbound_item_id", "fb-a")
		client, _calls = self._client({"Items/fb-a": {"id": "fb-a", "serial": "NSN", "itemNumber": "7"}})
		with patch.object(reconcile.FastBoundClient, "from_settings", return_value=client), \
				self.assertRaisesRegex(frappe.ValidationError, "belongs to another gun"):
			reconcile.reconcile_record_to_fastbound("FFL Acquisition", self._acq(self.b).name, "fb-a")
