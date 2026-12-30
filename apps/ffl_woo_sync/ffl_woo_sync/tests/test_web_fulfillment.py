"""Tests for woocommerce/fulfillment.py — the web-order fulfillment queue.

list_pending_web_orders surfaces paid Woo Online Orders on the POS Pending
Order page; dispose_web_order books one bound-book FFL Disposition per firearm
serial row (stock-out + FastBound via the disposition's own on_submit hooks)
without creating a Sales Invoice (decision: disposition-only — Woo already
collected).
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, flt, now_datetime, nowdate

from ffl_core.tests.narrow_stubs import answer_only, doctype_is
from ffl_core.tests.test_preorder_handover import _gun_in, _serial, _units_in
from ffl_woo_sync.tests.test_preorder_web import PAID_ON, _Web
from ffl_woo_sync.woocommerce import mapping, revenue


def _srow(item_code="GLOCK-19", confirmed_serial="", woo_line_id="7", unit_index=0):
	return frappe._dict({
		"item_code": item_code, "confirmed_serial": confirmed_serial,
		"woo_line_id": woo_line_id, "unit_index": unit_index,
		"stock_hold_serial": "", "reservation_error": "",
	})


def _woo_order(name="WOO-ORD-00001", status="Pending Fulfillment", atf_ffl_record="",
		woo_order_id="101", serials=None, woo_status="completed"):
	o = MagicMock()
	o.name = name
	o.order_status = status
	o.woo_status = woo_status  # live WC/payment status; paid by default
	o.atf_ffl_record = atf_ffl_record
	o.woo_order_id = woo_order_id
	o.ffl_license = "1-99-888-01-2D-09999"
	o.ffl_business_name = "ACME Guns"
	o.ffl_expiration = "2027-04-30"
	o.customer_name = "John Smith"
	o.site = "retail"
	o.serials = serials if serials is not None else []
	o.items_changed = ""
	return o


class TestListPendingWebOrders(FrappeTestCase):

	def test_awaiting_serial_row(self):
		"""A firearm unit with no confirmed serial → awaiting_serial, not dispose-ready."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-1", "woo_status": "completed", "woo_order_id": "101", "customer_name": "John",
			"atf_ffl_record": "", "ffl_license": "1-57-x", "ffl_business_name": "ACME",
			"ffl_expiration": "2027-04-30", "creation": "2026-06-01 10:00:00"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-06-19"):
			rows = list_pending_web_orders()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["source"], "woo")
		self.assertTrue(rows[0]["awaiting_serial"])
		self.assertFalse(rows[0]["needs_disposition"])
		self.assertTrue(rows[0]["paid"])
		self.assertEqual(rows[0]["woo_online_order"], "WOO-ORD-1")

	def test_ready_row_with_pending_serial(self):
		"""A firearm unit with a confirmed serial + valid ATF record → dispose-ready."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-1", "woo_status": "processing", "woo_order_id": "101", "customer_name": "John",
			"atf_ffl_record": "1-57-x", "ffl_license": "1-57-x", "ffl_business_name": "ACME",
			"ffl_expiration": "2027-04-30", "creation": "2026-06-01 10:00:00"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="SN-1")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), return_value="2099-12-31"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item",
				   return_value=False), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-06-19"):
			rows = list_pending_web_orders()
		self.assertEqual(rows[0]["pending_serials"],
			[{"item_code": "GLOCK-19", "serial": "SN-1"}])
		self.assertTrue(rows[0]["needs_disposition"])
		self.assertFalse(rows[0]["awaiting_serial"])
		self.assertFalse(rows[0]["ffl_expired"])

	def test_row_carries_the_orders_site(self):
		"""Each row carries its order's own site."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-D1", "site": "retail", "woo_status": "completed", "woo_order_id": "201",
			"customer_name": "Dealer LLC", "atf_ffl_record": "", "ffl_license": "1-57-x",
			"ffl_business_name": "Dealer LLC", "ffl_expiration": "2027-04-30",
			"creation": "2026-06-01 10:00:00"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="SN-D")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), return_value="2099-12-31"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item",
				   return_value=False), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-06-19"):
			rows = list_pending_web_orders()
		self.assertEqual(rows[0]["site"], "retail")

	def test_atf_expiration_code_does_not_pollute_message_log(self):
		"""Regression: a flat ffl_expiration that's an ATF expiration *code* (e.g.
		"9C", not a date) must yield an unverified row WITHOUT surfacing a
		"9C is not a valid date string." popup. getdate() reports invalid dates via
		frappe.throw, which appends to message_log even when the raise is caught — so
		the message rides back in _server_messages (HTTP 200) and the Pending Order
		page pops it up. The row must be unverified and the message log untouched."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-9C", "woo_status": "completed", "woo_order_id": "1295", "customer_name": "David",
			"atf_ffl_record": "", "ffl_license": "5-99-888-01-00-11762",
			"ffl_business_name": "ALAMO", "ffl_expiration": "9C",
			"creation": "2026-06-23 17:49:10"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="U904472")]
		msgs_before = len(frappe.message_log)
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-06-23"):
			rows = list_pending_web_orders()
		self.assertEqual(len(rows), 1)
		self.assertIsNone(rows[0]["ffl_expiry_date"])
		self.assertNotIn("ffl_unverified", rows[0], "the unresolved state is not a row key")
		self.assertFalse(rows[0]["ffl_expired"])
		self.assertEqual(
			len(frappe.message_log), msgs_before,
			"ATF expiration code must not append a date-parse error to message_log")

	def test_an_expiration_code_is_never_read_as_today(self):
		"""Regression: "9H" (August 2029) parsed as "9 o'clock today", so an unresolved
		web order showed its FFL expiring today. A code is unknown; only a real date
		counts."""
		from ffl_woo_sync.woocommerce.fulfillment import _ffl_status
		for code in ("9H", "9M", "9S", "9C", "9L"):
			order = frappe._dict(atf_ffl_record="", ffl_expiration=code)
			self.assertEqual(_ffl_status(order), (None, False), code)
		order = frappe._dict(atf_ffl_record="", ffl_expiration="2027-04-30")
		with patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-06-23"):
			exp, expired = _ffl_status(order)
		self.assertEqual(str(exp), "2027-04-30")
		self.assertFalse(expired)

	def test_excludes_unpaid_pending_woo_status(self):
		"""The bug: a WooCommerce order in 'pending' (payment not received) reserves
		its serial but must NOT enter the POS Pending Order queue — a gun cannot ship
		for an unpaid order. Repro: WC status pending."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-UP", "woo_status": "pending", "woo_order_id": "1782",
			"customer_name": "Sam Testbuyer", "atf_ffl_record": "1-57-x", "ffl_license": "1-57-x",
			"ffl_business_name": "ACME", "ffl_expiration": "2027-04-30",
			"creation": "2026-07-01 14:40:11"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="SN-UP")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), return_value="2099-12-31"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item",
				   return_value=False), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-07-01"):
			rows = list_pending_web_orders()
		self.assertEqual(rows, [], "an unpaid (WC pending) order must not appear in the queue")

	def test_excludes_cancelled_woo_status(self):
		"""A WooCommerce-cancelled order must auto-drop from the Pending Order queue.
		The cancel webhook already flips order_status to 'Cancelled' (the DB filter
		then excludes it); this asserts the paid-status guard as the second line of
		defense — 'cancelled' is not a shippable status."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-CX", "woo_status": "cancelled", "woo_order_id": "1790",
			"customer_name": "Jane", "atf_ffl_record": "1-57-x", "ffl_license": "1-57-x",
			"ffl_business_name": "ACME", "ffl_expiration": "2027-04-30",
			"creation": "2026-07-01 09:00:00"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="SN-CX")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), return_value="2099-12-31"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item",
				   return_value=False), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-07-01"):
			rows = list_pending_web_orders()
		self.assertEqual(rows, [], "a cancelled order must not appear in the queue")

	def test_includes_processing_woo_status(self):
		"""'processing' (payment received, awaiting fulfillment) IS shippable and
		must appear in the queue — mirror of the exclude tests."""
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"name": "WOO-ORD-PR", "woo_status": "processing", "woo_order_id": "1791",
			"customer_name": "Ann", "atf_ffl_record": "1-57-x", "ffl_license": "1-57-x",
			"ffl_business_name": "ACME", "ffl_expiration": "2027-04-30",
			"creation": "2026-07-01 11:00:00"})]
		doc = MagicMock()
		doc.serials = [_srow(confirmed_serial="SN-PR")]
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), return_value=orders), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), return_value="2099-12-31"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item",
				   return_value=False), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-07-01"):
			rows = list_pending_web_orders()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["woo_online_order"], "WOO-ORD-PR")


class TestPendingWebOrderDistributorLegs(FrappeTestCase):
	"""The card lists the order's distributor orders (with the house's web
	reference) and, for a to_store unit, does not ask WooCommerce for a serial —
	it arrives with the distributor receive."""

	def _rows(self, serials, dos, antique=False, lines=(), dropship_status=""):
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders
		orders = [frappe._dict({
			"dropship_status": dropship_status,
			"name": "WOO-ORD-TS", "woo_status": "awaiting-stock", "woo_order_id": "99353",
			"customer_name": "Test Buyer", "atf_ffl_record": "", "ffl_license": "9-99-999-01-9B-00001",
			"ffl_business_name": "Test Dealer", "ffl_expiration": "2027-04-30",
			"creation": "2026-10-09 22:46:48"})]
		doc = MagicMock()
		doc.serials = serials
		doc.lines = [frappe._dict(ln) for ln in lines]
		doc.items_changed = ""

		def get_all(doctype, *args, **kwargs):
			return [frappe._dict(d) for d in dos] if doctype == "Distributor Order" else orders

		with patch("frappe.only_for"), \
			 answer_only("frappe.get_all", doctype_is("Distributor Order", "Woo Online Order"), side_effect=get_all), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=doc), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.is_antique_item", return_value=antique), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.nowdate", return_value="2026-10-10"):
			return list_pending_web_orders()

	def test_the_row_carries_its_distributor_orders_with_the_web_ref(self):
		row = dict(_srow(confirmed_serial=""), fulfillment="to_store")
		rows = self._rows([frappe._dict(row)], [{
			"source_name": "WOO-ORD-TS", "name": "DO-2610-0002", "distributor": "RSR",
			"status": "Placed", "order_type": "Procure To Store",
			"receive_status": "Not Received", "web_ref": "9203100"}])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["distributor_orders"], [{
			"name": "DO-2610-0002", "distributor": "RSR", "status": "Placed",
			"order_type": "Procure To Store", "receive_status": "Not Received",
			"web_ref": "9203100"}])
		self.assertTrue(rows[0]["to_store"])
		self.assertFalse(rows[0]["arrived"])
		# Awaiting, but the serial is the distributor's to bring — not Woo's.
		self.assertTrue(rows[0]["awaiting_serial"])
		self.assertEqual(rows[0]["awaiting_serial_lanes"], ["to_store"])

	def test_a_local_unit_still_awaits_woocommerce(self):
		rows = self._rows([_srow(confirmed_serial="")], [])
		self.assertEqual(rows[0]["awaiting_serial_lanes"], ["local"])
		self.assertEqual(rows[0]["distributor_orders"], [])

	def test_an_fds_unit_is_not_asked_of_woocommerce(self):
		# Its serial is the distributor's ship-notice echo.
		rows = self._rows([frappe._dict(_srow(confirmed_serial=""), fulfillment="fds")], [])
		self.assertTrue(rows[0]["awaiting_serial"])
		self.assertEqual(rows[0]["awaiting_serial_lanes"], ["fds"])

	def test_a_local_antique_awaits_woocommerce(self):
		rows = self._rows([_srow(confirmed_serial="")], [], antique=True)
		self.assertTrue(rows[0]["awaiting_serial"])
		self.assertEqual(rows[0]["awaiting_serial_lanes"], ["local"])

	def test_a_cancelled_leg_shows_but_does_not_hold_arrived(self):
		# It never arrives; its replacement did.
		row = dict(_srow(confirmed_serial=""), fulfillment="to_store")
		rows = self._rows([frappe._dict(row)], [
			{"source_name": "WOO-ORD-TS", "name": "DO-1", "distributor": "RSR", "status": "Cancelled",
				"order_type": "Procure To Store", "receive_status": "Not Received"},
			{"source_name": "WOO-ORD-TS", "name": "DO-2", "distributor": "RSR", "status": "Complete",
				"order_type": "Procure To Store", "receive_status": "Received"}])
		self.assertEqual([d["name"] for d in rows[0]["distributor_orders"]], ["DO-1", "DO-2"])
		self.assertTrue(rows[0]["arrived"])

	def test_a_to_store_order_whose_only_leg_was_cancelled_stays_queued(self):
		# An accessory parcel is still owed until it is re-ordered — no serial
		# row and no live leg must not drop it out of every staff surface.
		rows = self._rows([], [
			{"source_name": "WOO-ORD-TS", "name": "DO-1", "distributor": "RSR", "status": "Cancelled",
				"order_type": "Procure To Store", "receive_status": "Not Received"}],
			lines=[{"item_code": "ACC-1", "lane": "to_store"}])
		self.assertEqual(len(rows), 1)
		self.assertTrue(rows[0]["to_store"])
		self.assertFalse(rows[0]["arrived"])

	_DROPSHIP_LEG = {"source_name": "WOO-ORD-TS", "name": "DO-1", "distributor": "RSR",
		"order_type": "Dropship Accessory", "receive_status": "Not Received"}

	def _dropship_rows(self, status, dropship_status="Ordered", lane="direct"):
		# A pure accessory order: no serial row, no to_store line.
		dos = [dict(self._DROPSHIP_LEG, status=status)] if status else []
		with patch("ffl_woo_sync.woocommerce.fulfillment._cannot_prove_actionless",
				return_value=""):
			return self._rows([], dos, lines=[{"item_code": "ACC-1", "lane": lane}],
				dropship_status=dropship_status)

	def test_a_drop_ship_order_with_an_unplaced_leg_stays_queued(self):
		# Nobody has sent the distributor order yet — placing it is the action owed.
		rows = self._dropship_rows("Draft")
		self.assertEqual(len(rows), 1)
		self.assertTrue(rows[0]["to_place"])
		self.assertEqual(rows[0]["stage"], "to_place")

	def test_a_drop_ship_order_leaves_the_queue_once_its_leg_is_placed(self):
		# From here the distributor ships it; POS has nothing left to do.
		self.assertEqual(self._dropship_rows("Placed"), [])

	def test_a_drop_ship_order_nobody_has_sourced_stays_queued(self):
		# Never routed, or its only distributor order failed or was cancelled.
		for dropship_status, do_status in (("Pending Route", ""), ("Error", "Cancelled")):
			rows = self._dropship_rows(do_status, dropship_status=dropship_status)
			self.assertEqual([r["stage"] for r in rows], ["to_place"], dropship_status)

	def test_a_failed_placement_needs_attention_not_another_order(self):
		# It may be live at the distributor.
		rows = self._dropship_rows("Error", dropship_status="Error")
		self.assertEqual([(r["stage"], r["to_place"]) for r in rows], [("blocked", False)])
		self.assertIn("DO-1", rows[0]["blocked_reason"])

	def test_only_an_order_with_no_gun_to_transfer_reads_as_shipping_to_the_buyer(self):
		accessory = self._dropship_rows("Draft")[0]
		self.assertTrue(accessory["has_ship_address"])
		gun = self._rows([_srow(confirmed_serial="SN-1")], [])[0]
		self.assertFalse(gun["has_ship_address"])
		self.assertIsNone(gun["ship_to_preview"])

	def test_a_store_shipped_order_is_not_waiting_on_a_distributor(self):
		# Every web order starts at Pending Route; only a distributor line makes
		# that work owed.
		self.assertEqual(
			self._dropship_rows("", dropship_status="Pending Route", lane="local"), [])

	def test_the_lane_and_status_words_are_the_routers(self):
		from ffl_integrations.distributor import router
		from ffl_woo_sync.woocommerce import fulfillment
		self.assertEqual(fulfillment._DISTRIBUTOR_LANES, router.DROPSHIP_LANES)
		self.assertEqual(fulfillment._UNSOURCED_STATUSES,
			{router.DS_PENDING_ROUTE, router.DS_ERROR})

	def test_a_placed_leg_does_not_mark_a_firearm_order_to_place(self):
		row = dict(_srow(confirmed_serial="SN-1"))
		rows = self._rows([frappe._dict(row)], [dict(self._DROPSHIP_LEG, status="Placed")])
		self.assertFalse(rows[0]["to_place"])
		self.assertNotEqual(rows[0]["stage"], "to_place")


class TestDisposeWebOrder(FrappeTestCase):

	def setUp(self):
		super().setUp()
		# These tests exercise the DISPOSITION mechanics; the revenue Sales
		# Invoice dispose now also books is covered by test_web_revenue — stub
		# it out so its real builder doesn't run against these mock orders.
		patcher = patch(
			"ffl_woo_sync.woocommerce.fulfillment.create_sales_invoice_for_web_order",
			return_value={"sales_invoice": None, "status": "stubbed"})
		patcher.start()
		self.addCleanup(patcher.stop)
		# The Transferred stamp reads the module clock; with frappe.get_doc
		# stubbed to mock orders, the real clock's system-settings lookup would
		# cache a mock. Pin it here for every case (explicit per-test stubs nest).
		for target in (
			"ffl_woo_sync.woocommerce.fulfillment.now_datetime",
			# mark_transferred stamps from the doctype module.
			"ffl_woo_sync.ffl_woo_sync.doctype.woo_online_order.woo_online_order."
			"now_datetime",
		):
			clock = patch(target, return_value="2026-06-19 12:00:00")
			clock.start()
			self.addCleanup(clock.stop)

	def _patch_company(self):
		def _gv(doctype, name, field=None, *a, **k):
			if doctype == "Serial No":
				# product_id lookups belong to the post-dispose delist branch; return
				# None there so these disposition-creation tests don't fan out a delist.
				return None if field and "product_id" in field else "WH-Main"
			if doctype == "Warehouse":
				return "Test Store A LLC"
			return None
		return answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), side_effect=_gv)

	def test_delist_disposed_branches_per_serial_vs_item_level(self):
		"""Dispose-time delist: a per-serial firearm delists its own product; an
		item-level (uniform-price) firearm re-pushes its parent Item's stock; an
		unlisted serial enqueues nothing (no guaranteed-failing delist_serial)."""
		from ffl_woo_sync.woocommerce import fulfillment

		def _gv(doctype, name, field=None, *a, **k):
			if doctype == "Serial No":
				return "P-100" if name == "S-PER" else None  # only S-PER is per-serial listed
			if doctype == "Item":
				return "P-200" if name == "ITEM-LEVEL" else None  # only this Item is listed
			return None

		calls = []
		with answer_only("frappe.db.get_value", doctype_is("ATF FFL Record", "Item", "Serial No", "Warehouse"), side_effect=_gv), \
			 patch("frappe.enqueue",
				   side_effect=lambda path, **k: calls.append(
					   (path.split(".")[-1], k.get("serial_no"), k.get("item_code")))):
			fulfillment._delist_disposed(
				[("ANY", "S-PER"), ("ITEM-LEVEL", "S-ITEM"), ("UNLISTED", "S-NONE")], "retail")
		self.assertIn(("delist_serial_task", "S-PER", None), calls)
		self.assertIn(("push_stock_task", None, "ITEM-LEVEL"), calls)
		self.assertEqual(len(calls), 2)  # S-NONE (neither listed) enqueues nothing

	def test_creates_disposition_per_firearm_serial(self):
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(serials=[_srow(confirmed_serial="SN-1")])
		disp = MagicMock()
		disp.name = "DISP-2026-00001"
		created_payload = {}

		def _get_doc(arg, *a, **k):
			if isinstance(arg, dict):
				created_payload.update(arg)
				return disp
			return order

		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), side_effect=_get_doc), \
			 answer_only("frappe.db.exists", doctype_is("FFL Disposition"), return_value=None), \
			 self._patch_company(), \
			 patch("frappe.db.set_value") as mock_sv, \
			 patch("ffl_woo_sync.woocommerce.fulfillment.now_datetime",
				   return_value="2026-06-19 12:00:00"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment._resolve_and_validate_ffl",
				   return_value="1-99-888-01-2D-09999"):
			result = dispose_web_order("WOO-ORD-00001")

		self.assertTrue(result["ok"])
		self.assertEqual(result["disposed_count"], 1)
		disp.insert.assert_called_once()
		disp.submit.assert_called_once()
		self.assertEqual(created_payload["doctype"], "FFL Disposition")
		self.assertEqual(created_payload["disposition_type"], "FFL Transfer")
		self.assertEqual(created_payload["serial"], "SN-1")
		self.assertEqual(created_payload["destination_ffl"], "1-99-888-01-2D-09999")
		self.assertEqual(created_payload["woo_online_order"], "WOO-ORD-00001")
		self.assertEqual(created_payload["company"], "Test Store A LLC")
		st = [c for c in mock_sv.call_args_list
			if c[0][0] == "Woo Online Order" and isinstance(c[0][2], dict)
			and "order_status" in c[0][2]]
		self.assertTrue(any(c[0][2]["order_status"] == "Transferred" for c in st))
		self.assertTrue(all(c[0][2].get("transferred_at") for c in st))  # revenue date stamped

	def test_creates_one_disposition_per_unit_multi_gun(self):
		"""qty=2 uniform firearm → two serial rows → two dispositions."""
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(serials=[
			_srow(confirmed_serial="SN-1", unit_index=0),
			_srow(confirmed_serial="SN-2", unit_index=1),
		])
		disp = MagicMock()
		serials_booked = []

		def _get_doc(arg, *a, **k):
			if isinstance(arg, dict):
				serials_booked.append(arg["serial"])
				return disp
			return order

		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), side_effect=_get_doc), \
			 answer_only("frappe.db.exists", doctype_is("FFL Disposition"), return_value=None), \
			 self._patch_company(), \
			 patch("frappe.db.set_value"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment.now_datetime",
				   return_value="2026-06-19 12:00:00"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment._resolve_and_validate_ffl",
				   return_value="1-99-888-01-2D-09999"):
			result = dispose_web_order("WOO-ORD-00001")
		self.assertEqual(result["disposed_count"], 2)
		self.assertEqual(sorted(serials_booked), ["SN-1", "SN-2"])

	def test_idempotent_skips_existing_disposition(self):
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(serials=[_srow(confirmed_serial="SN-1")])
		disp = MagicMock()

		def _get_doc(arg, *a, **k):
			return disp if isinstance(arg, dict) else order

		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), side_effect=_get_doc), \
			 answer_only("frappe.db.exists", doctype_is("FFL Disposition"), return_value="DISP-2026-00001"), \
			 self._patch_company(), \
			 patch("frappe.db.set_value"), \
			 patch("ffl_woo_sync.woocommerce.fulfillment._resolve_and_validate_ffl",
				   return_value="1-99-888-01-2D-09999"):
			result = dispose_web_order("WOO-ORD-00001")

		self.assertEqual(result["disposed_count"], 0)
		disp.insert.assert_not_called()

	def test_throws_when_awaiting_serial(self):
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(serials=[_srow(confirmed_serial="")])
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=order):
			with self.assertRaises(frappe.ValidationError):
				dispose_web_order("WOO-ORD-00001")

	def test_throws_when_any_unit_awaiting(self):
		"""Mixed (one serial entered, one still awaiting) must not partially dispose."""
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(serials=[
			_srow(confirmed_serial="SN-1", woo_line_id="7", unit_index=0),
			_srow(confirmed_serial="", woo_line_id="7", unit_index=1),
		])
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=order):
			with self.assertRaises(frappe.ValidationError):
				dispose_web_order("WOO-ORD-00001")

	def test_throws_when_not_pending(self):
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(status="Transferred", serials=[_srow(confirmed_serial="SN-1")])
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=order):
			with self.assertRaises(frappe.ValidationError):
				dispose_web_order("WOO-ORD-00001")

	def test_throws_when_unpaid(self):
		"""Defense in depth: even called directly, dispose must refuse an unpaid
		(WC pending) order — a firearm cannot ship for an order not yet paid."""
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order
		order = _woo_order(woo_status="pending", serials=[_srow(confirmed_serial="SN-1")])
		with patch("frappe.only_for"), \
			 answer_only("frappe.get_doc", doctype_is("FFL Disposition", "Woo Online Order"), return_value=order):
			with self.assertRaises(frappe.ValidationError):
				dispose_web_order("WOO-ORD-00001")


_DEALER = "1-99-888-01-2D-09999"
_UNSEEN_DEALER = "1-99-888-01-2D-09996"   # no ATF FFL Record


class _ShelfOrder(_Web):
	"""Paid orders for guns and goods on our own shelf: the real webhook handler, the real Dispose, the
	real invoice. Only WooCommerce's HTTP side and the queue are doubles."""

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("ATF FFL Record", _DEALER):
			frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": _DEALER,
				"licensee_name": "Test Web Dispose Dealer LLC", "street": "1 Test Way", "city": "Austin",
				"state": "TX", "zip": "78701", "expiry_date": add_days(nowdate(), 365)}
				).insert(ignore_permissions=True)

	def _guns(self, n: int, item: str | None = None) -> list[str]:
		guns = [_serial() for _ in range(n)]
		with patch("frappe.enqueue"):
			for gun in guns:
				_gun_in(item or self.web_gun, gun)
		return guns

	@staticmethod
	def _typed(body: dict, serials: list[str], line: int = 0) -> dict:
		"""The body with *serials* saved on the line, one slot per unit, as the storefront plugin does."""
		body["line_items"][line]["meta_data"] = [{"key": "firearm_serials", "value": serials}]
		return body

	def _named(self, order: str) -> list[str]:
		return [(r.confirmed_serial or "") for r in self._row(order).serials]

	def _dispose(self, order: str, **kwargs) -> dict:
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order

		frappe.db.set_value("Woo Online Order", order, "atf_ffl_record", _DEALER)
		with patch("frappe.enqueue"):
			return dispose_web_order(order, **kwargs)

	def _dispositions(self, order: str) -> list[str]:
		return sorted(frappe.get_all("FFL Disposition", filters={"woo_online_order": order, "docstatus": 1},
			pluck="serial"))

	def _card(self, order: str) -> dict:
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders

		return next(r for r in list_pending_web_orders() if r["woo_online_order"] == order)


class ShippedToTheStoreShort(_ShelfOrder):
	"""A line a distributor ships to the store arrives with less than the buyer paid for."""

	def _order(self, **line) -> str:
		from ffl_integrations.tests.test_distributor_integration import (
			_ensure_distributor, _ensure_supplier, _ensure_supplier_group)

		_ensure_supplier_group("Distributor")
		_ensure_supplier("DC-TEST-SUPPLIER")
		_ensure_distributor("DC-TEST-SUPPLIER")
		order = self._send(self._body([(self.acc, 5, 100, 0)]))
		frappe.db.set_value("Woo Online Order Line", {"parent": order}, "lane", "to_store")
		do = frappe.get_doc({"doctype": "Distributor Order", "distributor": "TEST-DC", "account": "dealer",
			"order_type": "Procure To Store", "source_doctype": "Woo Online Order", "source_name": order,
			"lines": [{"sku": "SKU-1", "item_code": self.acc, "wish_qty": 5, **line}]}).insert(ignore_permissions=True)
		frappe.db.set_value("Distributor Order", do.name, {"status": "Complete", "receive_status": "Received"})
		return order

	def test_the_card_says_what_is_missing(self):
		for status, invoiced, words in (("Shipped", 3, "short-shipped"), ("Killed", 3, "cancelled")):
			with self.subTest(status=status):
				card = self._card(self._order(ack_qty=3, invoiced_qty=invoiced, received_qty=3, line_status=status))
				self.assertEqual((card["stage"], card["blocked_reason"]), ("blocked", f"TEST-DC {words} SKU-1"))

	def test_a_line_that_came_whole_is_ready_to_ship(self):
		card = self._card(self._order(ack_qty=5, invoiced_qty=5, received_qty=5, line_status="Shipped"))
		self.assertEqual((card["stage"], card["blocked_reason"], card["arrived"]), ("ready_ship", "", True))


class OneGunPerUnit(_ShelfOrder):
	"""``firearm_serials`` is one slot per unit, blanks included: a gun is written to its own unit, and
	never to two units of one order."""

	def test_a_gun_typed_for_the_second_unit_stays_off_the_first(self):
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		order = self._send(body)
		self._send(self._typed(body, ["", two]))
		self.assertEqual(self._named(order), ["", two])
		with self.assertRaisesRegex(frappe.ValidationError, "awaiting a serial"):
			self._dispose(order)
		self._send(self._typed(body, [one, two]))
		self.assertEqual(self._dispose(order)["disposed_count"], 2)
		self.assertEqual(self._dispositions(order), sorted([one, two]))

	def test_a_unit_cleared_on_woocommerce_does_not_take_its_neighbour_s_gun(self):
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		order = self._send(self._typed(body, [one, two]))
		self._send(self._typed(body, ["", two]))
		self.assertEqual(self._named(order), [one, two])

	def test_two_units_can_swap_their_guns(self):
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		order = self._send(self._typed(body, [one, two]))
		self._send(self._typed(body, [two, one]))
		self.assertEqual(self._named(order), [two, one])
		for gun in (one, two):
			self.assertEqual(frappe.db.get_value("Serial No", gun, "woo_order"), order)

	def test_one_serial_typed_for_two_units_fills_only_the_first(self):
		for first_seen in (True, False):
			with self.subTest(order_already_on_file=not first_seen):
				one, _two = self._guns(2)
				body = self._body([(self.web_gun, 2, 2000, 0)])
				if not first_seen:
					self._send(body)
				order = self._send(self._typed(body, [one, one]))
				self.assertEqual(self._named(order), [one, ""])
				self.assertIn("another unit", self._row(order).serials[1].reservation_error)

	def test_a_gun_picked_on_the_pos_is_not_typed_onto_another_unit(self):
		from ffl_woo_sync.woocommerce.unit_assign import assign_web_unit_serial

		one, _two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		order = self._send(body)
		with patch("frappe.enqueue"):
			assign_web_unit_serial(order, "100:0", one)
		self._send(self._typed(body, ["", one]))
		self.assertEqual(self._named(order), [one, ""])

	def test_the_last_gun_goes_to_the_unit_it_was_typed_for(self):
		(only,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 2, 2000, 0)]), ["", only]))
		first, second = self._row(order).serials
		self.assertEqual((first.confirmed_serial or "", first.stock_hold_serial or "", second.confirmed_serial),
			("", "", only))

	def test_an_order_that_names_one_gun_twice_is_not_disposed(self):
		one, _two = self._guns(2)
		order = self._send(self._typed(self._body([(self.web_gun, 2, 2000, 0)]), [one, ""]))
		frappe.db.set_value("Woo Online Order Serial", {"parent": order, "unit_index": 1}, "confirmed_serial", one)
		with self.assertRaisesRegex(frappe.ValidationError, f"{one} is on two units"):
			self._dispose(order)
		self.assertEqual(self._dispositions(order), [])
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")


class WhatDisposeWaitsFor(_ShelfOrder):
	"""Dispose refuses an order with no dealer to ship to, and one whose gun WooCommerce wants changed for a
	gun the POS refused. The card says which, so nobody presses a button that only fails."""

	def _set_ffl(self, order: str, number: str = "", record: str = "") -> None:
		frappe.db.set_value("Woo Online Order", order, {"ffl_license": number, "atf_ffl_record": record})

	def test_a_gun_with_no_receiving_ffl(self):
		from ffl_woo_sync.woocommerce.fulfillment import dispose_web_order

		(gun,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		self.assertFalse(self._card(order)["ffl_missing"])
		self._set_ffl(order)
		card = self._card(order)
		self.assertEqual((card["ffl_missing"], card["stage"]), (True, "blocked"))
		self.assertIn("receiving FFL", card["blocked_reason"])
		with self.assertRaisesRegex(frappe.ValidationError, "no receiving FFL"):
			dispose_web_order(order)
		self.assertEqual(self._dispositions(order), [])
		self._set_ffl(order, record=_DEALER)
		card = self._card(order)
		self.assertEqual((card["ffl_missing"], card["stage"]), (False, "ready_ship"))
		self.assertEqual(self._dispose(order)["disposed_count"], 1)

	def test_an_antique_needs_no_ffl(self):
		frappe.db.set_value("Item", self.web_gun, "is_antique", 1)
		self._guns(1)
		order = self._send(self._body([(self.web_gun, 1, 500, 0)]))
		self._set_ffl(order)
		self.assertFalse(self._card(order)["ffl_missing"])

	def test_a_license_with_no_atf_record_is_not_checked_yet(self):
		(gun,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		for expiration in ("9C", add_days(nowdate(), 365)):      # what WooCommerce says is not a check of ours
			frappe.db.set_value("Woo Online Order", order, "ffl_expiration", expiration)
			self._set_ffl(order, number=_UNSEEN_DEALER)
			card = self._card(order)
			self.assertEqual((card["ffl_checked"], card["ffl_expired"], card["stage"]), (False, False, "ready_ship"))
			self._set_ffl(order, number=_DEALER, record=_DEALER)
			self.assertTrue(self._card(order)["ffl_checked"])

	def _record(self, number: str, expiry) -> str:
		frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": number, "licensee_name": "TEST LICENSEE",
			"expiry_date": expiry}).insert(ignore_permissions=True, ignore_if_duplicate=True)
		return number

	def test_a_license_this_store_already_holds_a_record_of_is_read_from_it(self):
		(gun,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		self._set_ffl(order, number=_DEALER)
		card = self._card(order)
		self.assertEqual((card["ffl_checked"], card["ffl_expired"], card["stage"]), (True, False, "ready_ship"))
		self._set_ffl(order, number=self._record("1-99-888-01-2D-09995", add_days(nowdate(), -1)))
		card = self._card(order)
		self.assertEqual((card["ffl_expired"], card["stage"]), (True, "blocked"))

	def test_a_collectors_record_from_an_earlier_order_does_not_check_this_one(self):
		collector = self._record("9-99-888-03-2D-09998", add_days(nowdate(), 365))
		(gun,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		self._set_ffl(order, number=collector)
		self.assertFalse(self._card(order)["ffl_checked"])

	def _looked_up(self, act) -> list[str]:
		with patch("frappe.enqueue") as enqueue:
			act()
		return [c.kwargs["ffl_number"] for c in enqueue.call_args_list if "ffl_number" in c.kwargs]

	def test_a_new_license_on_an_open_order_is_looked_up_once(self):
		(gun,) = self._guns(1)
		name = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))

		def save(number):
			order = frappe.get_doc("Woo Online Order", name)
			order.ffl_license = number
			order.save(ignore_permissions=True)

		self.assertEqual(self._looked_up(lambda: save(_UNSEEN_DEALER)), [_UNSEEN_DEALER])
		self.assertEqual(self._looked_up(lambda: save(_UNSEEN_DEALER)), [], "saved again, same license")
		for number, checked, asked in (
				("1-99-888-01-2D-09994", add_to_date(now_datetime(), hours=-1), False),
				("1-99-888-01-2D-09993", add_to_date(now_datetime(), days=-2), True),
				("1-99-888-01-2D-09992", None, True)):
			frappe.db.set_value("ATF FFL Record", self._record(number, add_days(nowdate(), 365)),
				"live_verified_at", checked)
			self.assertEqual(self._looked_up(lambda n=number: save(n)), [number] if asked else [], checked)
		self.assertEqual(self._looked_up(lambda: save("9-99-888-03-2D-09997")), [], "a collector is never listed")

	def test_the_daily_retry_asks_about_open_orders_not_checked_since_they_last_changed(self):
		from ffl_woo_sync.woocommerce.fulfillment import lookup_missing_dealers

		(gun,) = self._guns(1)
		order = self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		self._set_ffl(order, number=_UNSEEN_DEALER)
		self.assertEqual(self._looked_up(lookup_missing_dealers).count(_UNSEEN_DEALER), 1)
		number = self._record("1-99-888-01-2D-09991", add_days(nowdate(), 365))
		self._set_ffl(order, number=number)
		frappe.db.set_value("Woo Online Order", order, {"creation": add_to_date(now_datetime(), days=-20),
			"modified": add_to_date(now_datetime(), days=-5)}, update_modified=False)
		for days, asked in ((-9, True), (-3, False)):   # before the order's last change; after it
			frappe.db.set_value("ATF FFL Record", number, "live_verified_at", add_to_date(now_datetime(), days=days))
			self.assertEqual(number in self._looked_up(lookup_missing_dealers), asked, days)
		self._set_ffl(order, number=_UNSEEN_DEALER)
		frappe.db.set_value("Woo Online Order", order, "order_status", "Transferred")
		self.assertNotIn(_UNSEEN_DEALER, self._looked_up(lookup_missing_dealers))

	def test_the_gun_on_the_unit_waits_while_woocommerce_names_one_that_was_refused(self):
		from ffl_woo_sync.woocommerce.unit_assign import assign_web_unit_serial

		def back_on_woocommerce(order, body, gun):
			self._send(self._typed(body, [gun]))

		def named_again_on_the_card(order, body, gun):
			with patch("frappe.enqueue"):
				assign_web_unit_serial(order, "100:0", gun)

		for settle in (back_on_woocommerce, named_again_on_the_card):
			with self.subTest(settle.__name__):
				(gun,) = self._guns(1)
				body = self._body([(self.web_gun, 1, 500, 0)])
				order = self._send(self._typed(body, [gun]))
				self._send(self._typed(body, ["NOT-OURS-7"]))
				self.assertEqual(self._named(order), [gun], "a refusal takes nothing off the order")
				card = self._card(order)
				self.assertEqual([s["serial"] for s in card["pending_serials"]], [gun])
				self.assertRegex(card["serial_errors"][0]["error"], f"NOT-OURS-7.* If {gun} ships, save that serial")
				self.assertEqual((card["stage"], card["blocked_reason"]), ("blocked", card["serial_errors"][0]["error"]))
				with self.assertRaisesRegex(frappe.ValidationError, "NOT-OURS-7"):
					self._dispose(order)
				self.assertEqual(self._dispositions(order), [])

				settle(order, body, gun)
				self.assertEqual(self._card(order)["serial_errors"], [])
				self.assertEqual(self._dispose(order)["disposed_count"], 1)
				self.assertEqual(self._dispositions(order), [gun])

	def test_a_revived_order_whose_gun_another_order_took(self):
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun])
		order = self._send(body)
		self._send({**body, "status": "cancelled"})
		self._send(self._typed(self._body([(self.web_gun, 1, 500, 0)]), [gun]))
		self._send(body)
		self.assertEqual(self._named(order), [gun])
		self.assertEqual(self._card(order)["stage"], "blocked")
		with self.assertRaisesRegex(frappe.ValidationError, "another web order"):
			self._dispose(order)
		self.assertEqual(self._dispositions(order), [])

	def test_the_gun_a_distributor_sent_settles_a_serial_typed_before_it_came(self):
		from ffl_woo_sync.woocommerce.fulfillment import assign_procured_serials

		body = self._body([(self.web_gun, 1, 500, 0)])
		order = self._send(body)
		frappe.db.set_value("Woo Online Order Serial", {"parent": order}, "fulfillment", "to_store")
		self._send(self._typed(body, ["ON-ITS-WAY"]))
		self.assertIn("ON-ITS-WAY", self._card(order)["serial_errors"][0]["error"])
		(gun,) = self._guns(1)
		assign_procured_serials(order, {self.web_gun: [gun]})
		self.assertEqual(self._card(order)["serial_errors"], [])
		self.assertEqual(self._dispose(order)["disposed_count"], 1)


class RefundedGunsStay(_ShelfOrder):
	"""A gun the buyer was refunded for on WooCommerce before it shipped stays in the store: off the
	card, off the bound book, off the invoice, and back on sale."""

	def _refund(self, body: dict, refund_id: int, total: float, *, line: int | None = None, qty: int = 1,
			read: bool = True) -> str:
		"""order.updated with a refund on it, then the job that reads its breakdown."""
		lines = [] if line is None else [{"quantity": -qty, "total": f"-{total}", "total_tax": "0",
			"meta_data": [{"key": "_refunded_item_id", "value": str(100 + line)}]}]
		listed = self.client.list_order_refunds.return_value
		listed = listed if isinstance(listed, list) else []
		self.client.list_order_refunds.return_value = [*listed, {"id": refund_id, "line_items": lines}]
		body.setdefault("refunds", []).append({"id": refund_id, "total": f"-{total}"})
		order = self._send(body)
		if read:
			self._read(order)
		return order

	def _read(self, order: str) -> None:
		from ffl_woo_sync.woocommerce import refunds

		with patch("frappe.enqueue"):
			refunds._reconcile(order)

	def _two_guns(self):
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 1, 500, 0), (self.web_gun, 1, 700, 0)])
		self._typed(self._typed(body, [one], 0), [two], 1)
		self._send(body)
		return one, two, body

	def test_a_refunded_gun_is_not_disposed_and_goes_back_on_sale(self):
		one, two, body = self._two_guns()
		order = self._refund(body, 71, 700, line=1)
		card = self._card(order)
		self.assertEqual(([s["serial"] for s in card["pending_serials"]], card["awaiting_serial"]), ([one], False))
		self.assertIn("700.00", card["note"])
		self.assertIn(two, card["note"])
		out = self._dispose(order)
		self.assertEqual(self._dispositions(order), [one])
		self.assertEqual(frappe.db.get_value("Serial No", two, ["status", "woo_reserved", "woo_order"]),
			("Active", 0, ""))
		self.assertEqual(out["invoice_status"], "created", out)
		invoice = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual([(r.serial_no, r.rate) for r in invoice.items], [(one, 500)])
		self.assertEqual((invoice.grand_total, invoice.outstanding_amount), (500, 0))

	def test_a_refunded_unit_without_a_serial_does_not_hold_up_the_rest(self):
		(one,) = self._guns(1)
		body = self._body([(self.web_gun, 1, 500, 0), (self.web_gun, 1, 700, 0)])
		self._send(self._typed(body, [one], 0))
		order = self._refund(body, 72, 700, line=1)
		self.assertFalse(self._card(order)["awaiting_serial"])
		self._dispose(order)
		self.assertEqual(self._dispositions(order), [one])

	def test_part_of_a_line_waits_for_a_person_to_say_which_gun_stays(self):
		from ffl_woo_sync.woocommerce.unit_assign import assign_web_unit_serial

		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		self._send(self._typed(body, [one, two]))
		order = self._refund(body, 73, 1000, line=0)
		self.assertIn("Unassign the gun that stays", self._card(order)["note"])
		with self.assertRaisesRegex(frappe.ValidationError, "Unassign the gun that stays"):
			self._dispose(order)
		self.assertEqual(self._dispositions(order), [])
		with patch("frappe.enqueue"):
			assign_web_unit_serial(order, "100:0", "")
		self.assertEqual([u["serial"] for u in self._card(order)["assign_units"]], [two])
		out = self._dispose(order)
		self.assertEqual(self._dispositions(order), [two])
		self.assertEqual(frappe.db.get_value("Sales Invoice", out["sales_invoice"], ["docstatus", "grand_total"]),
			(1, 1000))
		self.assertEqual(frappe.db.get_value("Serial No", one, ["status", "woo_reserved"]), ("Active", 0))

	def test_money_back_with_no_item_named_asks_a_person_first(self):
		one, two, body = self._two_guns()
		order = self._refund(body, 74, 20)
		self.assertTrue(self._card(order)["refund_unmatched"])
		with self.assertRaisesRegex(frappe.ValidationError, "does not say which item"):
			self._dispose(order)
		out = self._dispose(order, refund_checked=1)
		self.assertEqual(self._dispositions(order), sorted([one, two]))
		self.assertEqual(frappe.db.get_value("Sales Invoice", out["sales_invoice"], "grand_total"), 1180)

	def test_a_gun_s_whole_price_back_with_no_quantity_asks_a_person_first(self):
		_one, _two, body = self._two_guns()
		order = self._refund(body, 75, 700, line=1, qty=0)
		with self.assertRaisesRegex(frappe.ValidationError, "does not say which item"):
			self._dispose(order)

	def test_a_gun_refunded_for_part_of_its_price_may_still_ship(self):
		"""Quantity 1 and 50 of its 500 back: a scratched gun that ships, or a fee kept on one that stays."""
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
		self._send(body)
		order = self._refund(body, 81, 50, line=0)
		card = self._card(order)
		self.assertEqual(([s["serial"] for s in card["pending_serials"]], card["refund_unmatched"]), ([gun], True))
		self.assertIn(f"Check whether {gun} ships", card["note"])
		self._send({**body, "status": "completed"})
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")
		self.assertEqual(frappe.db.get_value("Serial No", gun, "woo_order"), order)
		with self.assertRaisesRegex(frappe.ValidationError, f"refunded {gun}"):
			self._dispose(order)
		self._dispose(order, refund_checked=1)
		self.assertEqual(self._dispositions(order), [gun])

	def test_part_of_the_price_of_one_of_two_guns_leaves_both_on_the_order(self):
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		self._send(self._typed(body, [one, ""]))
		order = self._refund(body, 82, 50, line=0)
		self.assertEqual([u["serial"] for u in self._card(order)["assign_units"]], [one, ""])
		self._send(self._typed(body, [one, two]))
		self._dispose(order, refund_checked=1)
		self.assertEqual(self._dispositions(order), sorted([one, two]))

	def test_a_manager_says_that_a_gun_refunded_less_a_fee_stays(self):
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
		self._send(body)
		order = self._refund(body, 83, 450, line=0)
		self._stays(order, gun)
		self.assertNotIn(order, [r["woo_online_order"] for r in self._queue()])
		with self.assertRaisesRegex(frappe.ValidationError, "nothing to dispose"):
			self._dispose(order)
		self._send({**body, "status": "completed"})
		self.assertEqual((self._row(order).order_status, self._dispositions(order)), ("Transferred", []))
		self.assertEqual(frappe.db.get_value("Serial No", gun, ["status", "woo_reserved", "woo_order"]),
			("Active", 0, ""))

	def test_a_gun_that_ships_with_an_allowance_is_invoiced_less_the_allowance(self):
		from ffl_woo_sync.woocommerce.refunds import _refund_may_cover_serials

		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
		self._send(body)
		order = self._refund(body, 88, 50, line=0)
		self._goes(order, gun)
		card = self._card(order)
		self.assertEqual(([s["serial"] for s in card["pending_serials"]], card["refund_unmatched"]), ([gun], False))
		out = self._dispose(order)
		self.assertEqual((self._dispositions(order), out["invoice_status"]), ([gun], "created"))
		invoice = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual((invoice.items[0].serial_no, invoice.discount_amount, invoice.grand_total), (gun, 50, 470))
		self.assertTrue(_refund_may_cover_serials(self._row(order), {gun}), "a gun that comes back is still reviewed")

	def test_each_gun_of_a_line_is_answered_for(self):
		"""One unit of two refunded less a fee: that one goes to the buyer does not say that the other stays."""
		one, two = self._guns(2)
		body = self._body([(self.web_gun, 2, 2000, 0)])
		self._send(self._typed(body, [one, two]))
		order = self._refund(body, 89, 950, line=0)
		self._goes(order, one)
		self.assertIn(f"Check whether {two} ships", self._card(order)["note"])
		with self.assertRaisesRegex(frappe.ValidationError, f"refunded {two}"):
			self._dispose(order)
		self._stays(order, two)
		self._dispose(order)
		self.assertEqual(self._dispositions(order), [one])
		self.assertEqual(frappe.db.get_value("Serial No", two, ["status", "woo_reserved"]), ("Active", 0))

	def test_a_refund_not_read_yet_is_read_before_anything_is_booked(self):
		one, _two, body = self._two_guns()
		order = self._refund(body, 76, 700, line=1, read=False)
		self._dispose(order)
		self.assertEqual(self._dispositions(order), [one])

	def test_an_order_left_with_loose_goods_only_closes_like_any_other(self):
		(gun,) = self._guns(1)
		with patch("frappe.enqueue"):
			_units_in(self.acc, 5)
		body = self._body([(self.web_gun, 1, 500, 0), (self.acc, 1, 60, 0)])
		self._send(self._typed(body, [gun]))
		order = self._refund(body, 77, 500, line=0)
		self.assertNotIn(order, [r["woo_online_order"] for r in self._queue()])
		with self.assertRaisesRegex(frappe.ValidationError, "nothing to dispose"):
			self._dispose(order)
		self._send({**body, "status": "completed"})
		self._closed_with_the_goods_only(order, gun)

	def test_a_gun_refunded_before_the_order_completed_lets_it_close(self):
		"""The refund is read after the last webhook: the 2-hourly sweep closes the order."""
		gun, body, order = self._gun_and_box()
		self._refund(body, 78, 500, line=0, read=False)
		self._send({**body, "status": "completed"})
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")
		self._read(order)
		self._swept(order)
		self._closed_with_the_goods_only(order, gun)

	def test_a_gun_refunded_once_the_order_completed_may_have_shipped(self):
		"""Completed means the label was used. Refunded a week later or in the same message, the gun is still
		owed its bound book entry and never goes back on sale by itself."""
		from ffl_woo_sync.woocommerce import order_audit

		for later in (True, False):
			with self.subTest(later=later):
				gun, body, order = self._gun_and_box()
				body["status"] = "completed"
				if later:
					self._send(body)
				self._refund(body, 84 + later, 500, line=0)
				with patch("frappe.enqueue"):
					self.assertNotIn(order, order_audit._close_completed_orders())
				self.assertEqual(frappe.db.get_value("Serial No", gun, "woo_order"), order)
				frappe.db.set_value("Woo Online Order", order, "modified", add_days(nowdate(), -7),
					update_modified=False)
				self.assertIn(order, [r["name"] for r in order_audit.shipped_undisposed_orders()])
				self.assertEqual([s["serial"] for s in self._card(order)["pending_serials"]], [gun])
				self._dispose(order, refund_checked=1)
				self.assertEqual(self._dispositions(order), [gun])

	def test_a_completed_order_refunded_in_full_keeps_its_gun_until_a_person_answers(self):
		"""WooCommerce then calls the order refunded, and names no line when staff only set that status."""
		from ffl_woo_sync.woocommerce import order_audit

		for refund_id, line, shipped in ((93, 0, True), (94, None, True), (95, 0, False), (96, None, False)):
			with self.subTest(line=line, shipped=shipped):
				(gun,) = self._guns(1)
				body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
				self._send(body)
				self._send({**body, "status": "completed"})
				body["status"] = "refunded"
				order = self._refund(body, refund_id, 520, line=line)
				doc = self._row(order)
				self.assertEqual((doc.order_status, doc.woo_status), ("Pending Fulfillment", "completed"))
				self.assertEqual(frappe.db.get_value("Serial No", gun, "woo_order"), order)
				self.assertIn(f"Check whether {gun} ships", self._card(order)["note"])
				filed = order_audit._filed_orders("retail", [str(body["id"])])[str(body["id"])]
				self.assertFalse(order_audit._missed_change(body, filed), "nothing for the daily audit to replay")
				if shipped:
					out = self._dispose(order, refund_checked=1)
					self.assertEqual((self._dispositions(order), out["invoice_status"]), ([gun], "refunded_in_full"))
				else:
					self._stays(order, gun)
					self._swept(order)
					self.assertEqual(frappe.db.get_value("Serial No", gun, ["status", "woo_reserved"]), ("Active", 0))
				self._send(body)
				self.assertEqual(self._row(order).order_status, "Cancelled", "settled here, so it follows WooCommerce")

	def test_an_order_refunded_in_full_before_it_shipped_frees_its_gun_at_once(self):
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
		self._send(body)
		body["status"] = "refunded"
		order = self._refund(body, 97, 520, line=0)
		self.assertEqual(self._row(order).order_status, "Cancelled")
		self.assertEqual(frappe.db.get_value("Serial No", gun, ["status", "woo_reserved", "woo_order"]),
			("Active", 0, ""))

	def test_an_order_first_seen_completed_does_not_say_when_its_gun_was_refunded(self):
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20, status="completed"), [gun])
		order = self._refund(body, 86, 500, line=0)
		self.assertEqual([s["serial"] for s in self._card(order)["pending_serials"]], [gun])

	def test_a_manager_says_that_a_gun_never_left_a_completed_order(self):
		gun, body, order = self._gun_and_box()
		self._refund({**body, "status": "completed"}, 87, 500, line=0)
		self._stays(order, gun)
		self._swept(order)
		self._closed_with_the_goods_only(order, gun)

	def test_a_refunded_antique_waits_for_an_answer_before_its_order_closes(self):
		"""No Dispose asks about an antique, so the card does: less a fee before the order completed, or its
		whole price once it had."""
		frappe.db.set_value("Item", self.web_gun, "is_antique", 1)
		for refund_id, total, answer, left in ((90, 450, "Stays in Store", ("Active", False)),
				(91, 50, "Goes to the Buyer", ("Consumed", True)), (92, 500, "Goes to the Buyer", ("Consumed", True))):
			with self.subTest(refunded=total, answer=answer):
				(gun,) = self._guns(1)
				body = self._typed(self._body([(self.web_gun, 1, 500, 0)], shipping=20), [gun])
				if total == 500:
					body["status"] = "completed"
				else:
					self._send(body)
				order = self._refund(body, refund_id, total, line=0)
				self._send({**body, "status": "completed"})
				self.assertEqual(self._row(order).order_status, "Pending Fulfillment")
				self.assertIn(f"Check whether {gun} ships", self._card(order)["note"])
				self._stays(order, gun, answer)
				self._closed(order)
				self.assertEqual((frappe.db.get_value("Serial No", gun, "status"),
					frappe.db.get_value("Sales Invoice", {"woo_online_order": order, "docstatus": 1}, "grand_total")
						== 520 - total), left)

	def _closed(self, order: str) -> None:
		"""The 2-hourly sweep closes the order, then the job it queues."""
		from ffl_woo_sync.woocommerce import order_audit

		with patch("frappe.enqueue"):
			self.assertIn(order, order_audit._close_completed_orders())
			revenue.book_web_order_completion(order)

	def _gun_and_box(self) -> tuple[str, dict, str]:
		(gun,) = self._guns(1)
		with patch("frappe.enqueue"):
			_units_in(self.acc, 5)
		body = self._typed(self._body([(self.web_gun, 1, 500, 0), (self.acc, 1, 60, 0)]), [gun])
		return gun, body, self._send(body)

	def _swept(self, order: str) -> None:
		from ffl_woo_sync.woocommerce import order_audit

		with patch("frappe.enqueue") as queued:
			self.assertIn(order, order_audit._close_completed_orders())
		self.assertIn(revenue.REVENUE_COMPLETION_JOB, [c.args[0] for c in queued.call_args_list if c.args])

	def _stays(self, order: str, gun: str, answer: str = "Stays in Store") -> None:
		"""A manager answers on the gun's row of the order."""
		doc = self._row(order)
		next(sr for sr in doc.serials if sr.confirmed_serial == gun).refunded_gun = answer
		with patch("frappe.enqueue"):
			doc.save()

	def _goes(self, order: str, gun: str) -> None:
		self._stays(order, gun, "Goes to the Buyer")

	def _queue(self) -> list[dict]:
		from ffl_woo_sync.woocommerce.fulfillment import list_pending_web_orders

		return list_pending_web_orders()

	def _closed_with_the_goods_only(self, order: str, gun: str) -> None:
		self.assertEqual(self._row(order).order_status, "Transferred")
		self.assertEqual(frappe.db.get_value("Serial No", gun, ["status", "woo_reserved"]), ("Active", 0))
		with patch("frappe.enqueue"):
			out = revenue.create_sales_invoice_for_web_order(order)
		invoice = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual((out["status"], [r.item_code for r in invoice.items], invoice.grand_total),
			("created", [self.acc], 60))


class SkuWithoutAnItem(_ShelfOrder):
	"""A line WooCommerce sold that is no Item here (a gift card, a renamed Item) is filed without one:
	the order and its guns are taken, and the sale waits for the Item instead of being lost."""

	def _order(self, *lines, **kwargs):
		self.sku = f"WOO-ONLY-{frappe.generate_hash(length=6).upper()}"
		return self._body([*lines, (self.sku, 1, 25, 2)], total_tax=2, **kwargs)

	def test_the_order_is_filed_and_its_gun_is_held(self):
		(gun,) = self._guns(1)
		order = self._send(self._typed(self._order((self.web_gun, 1, 500, 0)), [gun]))
		self.assertTrue(order, "the order is on file")
		doc = self._row(order)
		self.assertEqual(frappe.db.get_value("Serial No", gun, "woo_order"), order)
		line = doc.lines[1]
		self.assertEqual((line.item_code or "", line.qty, line.line_total, line.line_tax), ("", 1, 25, 2))
		self.assertIn(self.sku, line.reservation_error)
		self.assertEqual(len(doc.serials), 1)
		self.assertIn(self.sku, self._card(order)["note"])

	def test_the_gun_ships_and_the_sale_waits_for_the_item(self):
		(gun,) = self._guns(1)
		order = self._send(self._typed(self._order((self.web_gun, 1, 500, 0)), [gun]))
		out = self._dispose(order)
		self.assertEqual((self._dispositions(order), out["sales_invoice"], out["invoice_status"]),
			([gun], None, "line_without_item"))
		self.assertTrue(frappe.db.exists("ToDo", {"reference_type": "Woo Online Order", "reference_name": order,
			"status": "Open"}))
		self._set_item(order)
		with patch("frappe.enqueue"):
			booked = revenue.create_web_invoice_now(order)
		self.assertEqual((booked["status"], frappe.db.get_value("Sales Invoice", booked["sales_invoice"],
			"grand_total")), ("created", 527))

	def test_a_completed_order_is_not_closed_until_every_line_has_its_item(self):
		from ffl_woo_sync.woocommerce import order_audit

		with patch("frappe.enqueue"):
			_units_in(self.acc, 5)
		order = self._send(self._order((self.acc, 1, 60, 0), status="completed"))
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")
		self.assertIn(self.sku, self._card(order)["note"])
		self._set_item(order)
		with patch("frappe.enqueue"):
			self.assertIn(order, order_audit._close_completed_orders())
		self.assertEqual(self._row(order).order_status, "Transferred")

	def test_a_counter_pickup_says_which_line_is_missing_its_item(self):
		from ffl_woo_sync.woocommerce import pickup

		(gun,) = self._guns(1)
		order = self._send(self._typed(self._order((self.web_gun, 1, 500, 0)), [gun]))
		with patch.object(pickup, "is_own_license", return_value=True), \
				self.assertRaisesRegex(frappe.ValidationError, self.sku):
			pickup._pickup(self._row(order))

	def test_a_gun_sold_under_an_old_sku_is_held_once_a_manager_sets_its_item(self):
		from ffl_woo_sync.woocommerce import order_audit
		from ffl_woo_sync.woocommerce.unit_assign import assign_web_unit_serial

		for guns, qty in ((1, 1), (3, 2)):
			with self.subTest(guns=guns, qty=qty):
				named = self._guns(guns)[:qty]
				body = self._body([(f"OLD-{self.web_gun}", qty, 500 * qty, 0)])
				order = self._send(body)
				self.assertEqual(mapping.stock_for_item(self.web_gun), guns)
				self._set_item(order, 0, self.web_gun)
				self.assertEqual(mapping.stock_for_item(self.web_gun), guns - qty)
				card = self._card(order)
				self.assertEqual((len(card["assign_units"]), card["note"]), (qty, ""))
				self._send({**body, "status": "completed"})
				with patch("frappe.enqueue"):
					self.assertNotIn(order, order_audit._close_completed_orders())
					for i, gun in enumerate(named):
						assign_web_unit_serial(order, f"100:{i}", gun)
				out = self._dispose(order)
				self.assertEqual((self._dispositions(order), out["invoice_status"]), (sorted(named), "created"))
				frappe.db.set_value("Serial No", {"item_code": self.web_gun}, "status", "Inactive")

	def test_a_gun_sold_from_its_own_page_is_held_whatever_its_item_was_called(self):
		"""The page's SKU still has the old Item code; the gun's record knows the Item it is of now."""
		frappe.db.set_value("Item", self.web_gun, "uniform_sell_price", 0)
		first, sold, _third = self._guns(3)
		order = self._send(self._body([(f"OLD-{self.web_gun}::{sold}", 1, 500, 0)]))
		self.assertEqual((self._row(order).lines[0].item_code, self._named(order), self._held(order)),
			(self.web_gun, [sold], [sold]))
		self.assertEqual(self._card(order)["note"], "")
		out = self._dispose(order)
		self.assertEqual((self._dispositions(order), out["invoice_status"]), ([sold], "created"))
		self.assertEqual(frappe.db.get_value("Serial No", first, "status"), "Active")

	def test_a_gun_nobody_knows_is_named_and_no_other_is_held_for_it(self):
		frappe.db.set_value("Item", self.web_gun, "uniform_sell_price", 0)
		self._guns(2)
		order = self._send(self._body([(f"OLD-{self.web_gun}::GONE-7", 1, 500, 0)]))
		self.assertFalse(self._row(order).lines[0].item_code)
		self._set_item(order, 0, self.web_gun)
		(unit,) = self._row(order).serials
		self.assertEqual((unit.confirmed_serial or "", unit.stock_hold_serial or "", self._held(order)), ("", "", []))
		self.assertIn("GONE-7", unit.reservation_error)

	def _held(self, order: str) -> list[str]:
		return frappe.get_all("Serial No", filters={"woo_order": order, "woo_reserved": 1}, pluck="name")

	def test_a_gun_line_with_no_unit_row_is_never_closed(self):
		body = self._body([(f"OLD-{self.web_gun}", 1, 500, 0)])
		order = self._send(body)
		frappe.db.set_value("Woo Online Order Line", {"parent": order}, "item_code", self.web_gun)
		self._send({**body, "status": "completed"})
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")

	def _set_item(self, order: str, line: int = 1, item: str | None = None) -> None:
		doc = self._row(order)
		doc.lines[line].item_code = item or self.acc
		with patch("frappe.enqueue"):
			doc.save(ignore_permissions=True)


class ItemsEditedOnWooCommerce(_ShelfOrder):
	"""An order edited on WooCommerce after it was filed: a line added, removed or given another quantity.
	What the shelf can follow is followed; anything else holds the order until a person puts it right."""

	def _edit(self, body: dict, lines: list, **kwargs) -> str:
		"""order.updated with these lines ``(id, sku, qty, total)`` in place of the old ones."""
		items = [{"id": i, "sku": sku, "quantity": qty, "price": flt(total) / qty, "subtotal": str(total),
			"total": str(total), "total_tax": "0", "name": sku} for i, sku, qty, total in lines]
		return self._send({**body, "line_items": items, "total": str(sum(l[3] for l in lines)), **kwargs})

	def _loose(self, qty: int = 10) -> None:
		with patch("frappe.enqueue"):
			_units_in(self.acc, qty)

	def test_an_added_gun_is_held_and_disposed(self):
		self._loose()
		one, _two = self._guns(2)
		body = self._body([(self.acc, 1, 20, 0)], status="pending")
		order = self._send(body)
		self._edit(body, [(100, self.acc, 3, 60), (101, self.web_gun, 1, 700)], status="processing",
			date_paid=PAID_ON)
		doc = self._row(order)
		self.assertEqual([(l.item_code, l.qty, l.line_total) for l in doc.lines],
			[(self.acc, 3, 60), (self.web_gun, 1, 700)])
		self.assertEqual((len(doc.serials), doc.items_changed or ""), (1, ""))
		from ffl_woo_sync.woocommerce.unit_assign import assign_web_unit_serial
		with patch("frappe.enqueue"):
			assign_web_unit_serial(order, "101:0", one)
		out = self._dispose(order)
		self.assertEqual((self._dispositions(order), out["invoice_status"]), ([one], "created"))
		invoice = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual([(r.item_code, r.qty, r.rate) for r in invoice.items],
			[(self.acc, 3, 20), (self.web_gun, 1, 700)])

	def test_an_added_gun_takes_its_unit_off_sale(self):
		self._loose()
		(gun,) = self._guns(1)
		body = self._body([(self.acc, 1, 20, 0)], status="pending")
		order = self._send(body)
		self.assertEqual(mapping.stock_for_item(self.web_gun), 1)
		self._edit(body, [(100, self.acc, 1, 20), (101, self.web_gun, 1, 700)])
		self.assertEqual(mapping.stock_for_item(self.web_gun), 0)
		self.assertEqual(frappe.db.get_value("Serial No", gun, ["woo_reserved", "woo_order"]), (1, order))

	def test_a_removed_gun_goes_back_on_sale(self):
		self._loose()
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 700, 0), (self.acc, 1, 60, 0)], status="on-hold"), [gun])
		order = self._send(body)
		self._edit(body, [(101, self.acc, 1, 60)], status="processing")
		doc = self._row(order)
		self.assertEqual(([l.item_code for l in doc.lines], doc.serials), ([self.acc], []))
		self.assertEqual(frappe.db.get_value("Serial No", gun, ["woo_reserved", "woo_order"]), (0, ""))
		self.assertEqual(mapping.stock_for_item(self.web_gun), 1)

	def test_a_gun_line_grows_and_shrinks_by_its_unnamed_units(self):
		one, _two, _three = self._guns(3)
		body = self._typed(self._body([(self.web_gun, 1, 700, 0)], status="on-hold"), [one])
		order = self._send(body)
		self._edit(body, [(100, self.web_gun, 3, 2100)])
		self.assertEqual(self._named(order), [one, "", ""])
		self.assertEqual(mapping.stock_for_item(self.web_gun), 0)
		self._edit(body, [(100, self.web_gun, 1, 700)])
		self.assertEqual((self._named(order), self._row(order).lines[0].qty), ([one], 1))
		self.assertEqual(mapping.stock_for_item(self.web_gun), 2)

	def test_which_named_gun_leaves_is_a_person_s_call(self):
		one, two = self._guns(2)
		body = self._typed(self._body([(self.web_gun, 2, 1400, 0)]), [one, two])
		order = self._send(body)
		self._edit(body, [(100, self.web_gun, 1, 700)])
		self.assertEqual((self._named(order), self._row(order).lines[0].qty), ([one, two], 2))
		self.assertIn(self.web_gun, self._card(order)["note"])
		with self.assertRaisesRegex(frappe.ValidationError, "changed on WooCommerce"):
			self._dispose(order)
		self.assertEqual(self._dispositions(order), [])
		self.assertTrue(frappe.db.exists("ToDo", {"reference_type": "Woo Online Order", "reference_name": order,
			"status": "Open"}))
		# Put back on WooCommerce: the order is in step again and ships.
		self._edit(body, [(100, self.web_gun, 2, 1400)])
		self.assertFalse(self._row(order).items_changed)
		self.assertEqual(self._dispose(order)["disposed_count"], 2)

	def test_a_line_a_distributor_ships_is_left_to_a_person(self):
		self._loose()
		body = self._body([(self.acc, 1, 20, 0)])
		order = self._send(body)
		frappe.db.set_value("Woo Online Order Line", {"parent": order}, "lane", "direct")
		self._edit(body, [(100, self.acc, 3, 60)])
		doc = self._row(order)
		self.assertEqual(doc.lines[0].qty, 1)
		self.assertIn(self.acc, doc.items_changed)
		self._edit(body, [(100, self.acc, 3, 60)], status="completed")
		self.assertEqual(self._row(order).order_status, "Pending Fulfillment")

	def test_a_loose_quantity_change_reaches_the_shelf(self):
		self._loose(10)
		body = self._body([(self.acc, 1, 20, 0)], status="on-hold")
		order = self._send(body)
		self._edit(body, [(100, self.acc, 3, 60)], status="completed")
		self.assertEqual(self._row(order).order_status, "Transferred")
		with patch("frappe.enqueue"):
			out = revenue.create_sales_invoice_for_web_order(order)
		invoice = frappe.get_doc("Sales Invoice", out["sales_invoice"])
		self.assertEqual([(r.qty, r.rate) for r in invoice.items], [(3, 20)])
		self.assertEqual(frappe.db.get_value("Delivery Note Item", {"parent": out["delivery_notes"][0]}, "qty"), 3)

	def test_a_body_without_lines_changes_nothing(self):
		(gun,) = self._guns(1)
		body = self._typed(self._body([(self.web_gun, 1, 700, 0)]), [gun])
		order = self._send(body)
		for lines in ({}, {"line_items": []}):
			self._send({**{k: v for k, v in body.items() if k != "line_items"}, **lines})
			doc = self._row(order)
			self.assertEqual((len(doc.lines), doc.items_changed or "", self._named(order)), (1, "", [gun]))

	def test_a_line_without_an_item_is_taken_once_its_sku_is_one(self):
		(gun,) = self._guns(1)
		body = self._body([(f"OLD-{self.web_gun}", 1, 700, 0)])
		order = self._send(body)
		self.assertEqual(self._row(order).serials, [])
		self._edit(body, [(100, self.web_gun, 1, 700)])
		doc = self._row(order)
		self.assertEqual([(l.item_code, l.qty) for l in doc.lines], [(self.web_gun, 1)])
		self.assertEqual((len(doc.serials), frappe.db.get_value("Serial No", gun, "woo_order")), (1, order))
