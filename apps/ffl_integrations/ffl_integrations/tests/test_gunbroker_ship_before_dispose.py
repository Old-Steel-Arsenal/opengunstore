"""Ship on a GunBroker order before Dispose, as on a counter order.

Before Dispose there is no invoice, so ``push_gb_shipment`` builds the shipment
off the order and keeps its id there; revenue copies it onto the invoice when
Dispose raises one, which is where the queue and the tracking write-back read
it from then on.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe

from ffl_integrations.gunbroker import fulfillment, orders, revenue
from ffl_integrations.shipstation import api as ss_api
from ffl_integrations.shipstation.client import ShipStationError
from ffl_integrations.tests import gunbroker_fixtures as fx
from ffl_integrations.tests.test_gunbroker_fulfillment import _FulfillmentCase
from ffl_integrations.tests.test_gunbroker_model_accounting import FFL, KEY0, _BookedCase

DEALER = "1-99-888-01-2A-34567"
OTHER_DEALER = "1-99-777-01-2A-76543"


class _ShipCase(_FulfillmentCase):
	def setUp(self):
		super().setUp()
		self.locked = frappe._dict(shipstation_order_id=None, shipstation_status=None)
		self.writes: list[tuple] = []
		self._patch_object(fulfillment, "_shipstation_enabled", return_value=True)
		self.resolve = self._patch_object(fulfillment, "_resolve_and_validate_ffl",
			return_value=DEALER)
		self._patch_object(fulfillment, "_require_valid_ffl")
		self._patch("frappe.db.set_value",
			side_effect=lambda *a, **kw: self.writes.append(a))
		real_get_value = frappe.db.get_value

		def _get_value(doctype, filters=None, fieldname="name", *a, **kw):
			if doctype == fulfillment.ORDER_DOCTYPE:
				return self.locked
			if doctype == "ATF FFL Record":
				return frappe._dict(licensee_name="FAR END GUNS LLC", licensee_dba=None,
					street="900 Dealer Row", street2=None, city="Austin", state="TX",
					zip="78701", phone="512-555-0100")
			if doctype == "Item":
				return None if isinstance(fieldname, list) else "Colt Python"
			return real_get_value(doctype, filters, fieldname, *a, **kw)

		self._patch("frappe.db.get_value", side_effect=_get_value)
		self.client = MagicMock()
		self.client.config = MagicMock(default_parcel_weight_oz=16.0,
			ship_from_warehouse_id="se-wh-1", store_id=None)
		self.client.find_shipment_by_external_id.return_value = None
		self.client.create_shipment.return_value = {"shipment_id": "se-777"}
		self._patch("ffl_integrations.shipstation.client.ShipStationClient.from_settings",
			return_value=self.client)

	def _paid(self, **fields):
		fields = {"ffl_number": DEALER, "customer_name": "Dave Collector",
			"ship_cost": 45.0, "sales_tax_total": 100.99, **fields}
		order = self._order(**fields)
		self._patch_order_doc(order)
		return order


class TestShipBeforeDispose(_ShipCase):
	def test_a_paid_order_ships_to_the_dealer_off_the_order_itself(self):
		self._paid()
		result = fulfillment.push_gb_shipment("GB-ORD-00001")
		self.assertEqual(result, {"ok": True, "shipstation_order_id": "se-777"})
		body = self.client.create_shipment.call_args.args[0]
		self.assertEqual(body["external_shipment_id"], "GB-ORD-00001")
		self.assertEqual(body["ship_to"]["name"], "Dave Collector")
		self.assertEqual(body["ship_to"]["company_name"], "FAR END GUNS LLC")
		self.assertEqual(body["ship_to"]["address_line1"], "900 Dealer Row")
		self.assertEqual([i["sku"] for i in body["items"]], ["COLT-PYTHON"])
		self.assertIn("SN-001", body["items"][0]["name"])
		self.assertEqual(body["items"][0]["unit_price"], 1100.0)
		self.assertEqual(body["amount_paid"]["amount"], 1245.99)
		self.assertEqual(body["tax_paid"]["amount"], 100.99)
		self.assertEqual(body["shipping_paid"]["amount"], 45.0)
		self.assertEqual(body["internal_notes"], "Firearm serial(s): SN-001")
		self.assertIn((fulfillment.ORDER_DOCTYPE, "GB-ORD-00001",
			{"shipstation_order_id": "se-777", "shipstation_status": "Pending"}), self.writes)

	def test_an_unpaid_order_is_refused_before_shipstation_is_called(self):
		self._paid(payment_mode_used="")
		with self.assertRaises(frappe.ValidationError):
			fulfillment.push_gb_shipment("GB-ORD-00001")
		self.client.create_shipment.assert_not_called()

	def test_a_second_push_is_a_no_op(self):
		self._paid()
		self.locked.shipstation_order_id = "se-777"
		result = fulfillment.push_gb_shipment("GB-ORD-00001")
		self.assertTrue(result["already"])
		self.client.create_shipment.assert_not_called()

	def test_a_shipment_made_by_a_lost_response_is_adopted(self):
		self._paid()
		self.client.find_shipment_by_external_id.return_value = {"shipment_id": "se-555"}
		result = fulfillment.push_gb_shipment("GB-ORD-00001")
		self.assertEqual(result["shipstation_order_id"], "se-555")
		self.assertTrue(result["already"])
		self.client.create_shipment.assert_not_called()

	def test_an_unverified_cr_order_must_dispose_first(self):
		self._paid(is_cr_transfer=1, atf_ffl_record="")
		with self.assertRaises(frappe.ValidationError):
			fulfillment.push_gb_shipment("GB-ORD-00001")
		self.resolve.assert_not_called()
		self.client.create_shipment.assert_not_called()

	def test_a_disposed_order_pushes_its_invoice(self):
		self._paid(order_status="Transferred", sales_invoice="ACC-SINV-9")
		with patch.object(ss_api, "push_shipment", return_value={"ok": True}) as push:
			fulfillment.push_gb_shipment("GB-ORD-00001")
		push.assert_called_once_with("ACC-SINV-9")
		self.client.create_shipment.assert_not_called()


class TestTheShipmentFollowsTheOrder(_FulfillmentCase):
	def test_the_queue_reads_the_orders_shipment_until_the_invoice_has_one(self):
		order = fx.FakeDoc(shipstation_order_id="se-777", shipstation_status="Pending")
		self.assertEqual(fulfillment._shipment(order, {}), ("se-777", "Pending"))
		self.assertEqual(fulfillment._shipment(order,
			{"shipstation_order_id": "se-888", "shipstation_status": "Pending"}),
			("se-888", "Pending"))

	def test_the_invoice_takes_over_a_shipment_made_before_dispose(self):
		order = self._order(order_status="Transferred", atf_ffl_record=DEALER,
			shipstation_order_id="se-777", shipstation_status="Pending")
		si = fx.FakeDoc("Sales Invoice", shipstation_status="Not Requested")
		with patch.object(revenue, "_tax_rows", return_value=[]), \
				patch.object(revenue, "_licensee_name", return_value="FAR END GUNS LLC"):
			revenue._apply_derived(si, order, "TSA")
		self.assertEqual(si.shipstation_order_id, "se-777")
		self.assertEqual(si.shipstation_status, "Pending")


class TestATrackingNumberStillFindsTheShipment(_FulfillmentCase):
	"""A Ship that landed while Dispose was building the invoice leaves the id
	on the order only; the write-back must still find it."""

	def test_an_order_carrying_the_shipment_is_selected(self):
		from ffl_integrations.gunbroker import shipping

		rows = [frappe._dict({"name": "A", "sales_invoice": "SI-A",
			"shipping_flag_pushed_at": None, "tracking_pushed_at": None,
			"gb_ship_writeback_pending": 0, "shipstation_order_id": "se-777"})]
		with patch("frappe.get_all", return_value=rows), \
				patch.object(shipping, "_invoices_with_a_shipment", return_value=set()):
			self.assertEqual(shipping.pending_writeback_orders(), ["A"])

	def test_the_label_is_read_off_the_orders_shipment(self):
		from ffl_integrations.gunbroker import shipping

		order = fx.FakeDoc(sales_invoice="SI-A", shipstation_order_id="se-777")
		client = MagicMock()
		client.labels_for_shipment.return_value = [
			{"tracking_number": "1Z999", "carrier_code": "ups"}]
		with patch("frappe.db.get_value", return_value=None), \
				patch("ffl_integrations.shipstation.client.ShipStationClient.from_settings",
					return_value=client):
			found = shipping._fetch_label(order)
		client.labels_for_shipment.assert_called_once_with("se-777")
		self.assertEqual(found[0], "1Z999")


class TestThePreviewBeforeDispose(_FulfillmentCase):
	def test_a_known_dealer_is_read_by_the_licence_gunbroker_sent(self):
		order = fx.FakeDoc(atf_ffl_record="", ffl_number=DEALER)
		with patch("frappe.db.get_value",
				return_value=frappe._dict(street="900 Dealer Row")) as get_value:
			self.assertEqual(fulfillment._ffl_record(order)["street"], "900 Dealer Row")
		self.assertEqual(get_value.call_args.args[:2], ("ATF FFL Record", DEALER))


class _RealShipCase(_BookedCase):
	"""A real paid order with a gun assigned; only ShipStation's network is faked."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("ATF FFL Record", OTHER_DEALER):
			frappe.get_doc({
				"doctype": "ATF FFL Record", "ffl_number": OTHER_DEALER,
				"licensee_name": "Second Dealer", "street": "12 Other Road",
				"city": "Waco", "state": "TX", "zip": "76701",
				"expiry_date": frappe.utils.add_days(frappe.utils.nowdate(), 365),
			}).insert(ignore_permissions=True)

	def setUp(self):
		super().setUp()
		self._start(patch.object(fulfillment, "_shipstation_enabled", return_value=True))
		self.shipments = iter(("se-777", "se-888"))
		self.client = MagicMock()
		self.client.config = MagicMock(default_parcel_weight_oz=16.0,
			ship_from_warehouse_id="se-wh-1", store_id=None)
		self.client.find_shipment_by_external_id.return_value = None
		self.client.create_shipment.side_effect = \
			lambda body: {"shipment_id": next(self.shipments)}
		self._start(patch("ffl_integrations.shipstation.client.ShipStationClient.from_settings",
			return_value=self.client))

	def shipped_order(self):
		self.gun = self.stock("GBS-GUN")
		order = self.paid_order(qty=1)
		self.assign(order, KEY0, self.gun)
		fulfillment.push_gb_shipment(order.name)
		order.reload()
		self.assertEqual((order.atf_ffl_record, order.shipstation_order_id), (FFL, "se-777"))
		return order

	def correct_licence(self, order, number):
		order = frappe.get_doc(fulfillment.ORDER_DOCTYPE, order.name)
		order.ffl_number = number
		order.save()
		return order


class TestALicenceCorrectedAfterShip(_RealShipCase):
	def test_dispose_books_the_corrected_dealer(self):
		order = self.correct_licence(self.shipped_order(), OTHER_DEALER)
		self.assertEqual(fulfillment._pending_row(order, ss_enabled=True)["destination_ffl_name"],
			"Second Dealer")
		self.dispose(order)
		self.assertEqual(frappe.db.get_value("FFL Disposition",
			{"gunbroker_order": order.name, "docstatus": 1}, "destination_ffl"), OTHER_DEALER)
		self.assertEqual(self.invoice(order).ffl_destination_ffl, OTHER_DEALER)

	def test_the_shipment_to_the_old_dealer_is_voided_and_ship_makes_a_new_one(self):
		order = self.correct_licence(self.shipped_order(), OTHER_DEALER)
		self.client.cancel_shipment.assert_called_once_with("se-777")
		order.reload()
		self.assertFalse(order.shipstation_order_id)
		fulfillment.push_gb_shipment(order.name)
		order.reload()
		self.assertEqual(order.shipstation_order_id, "se-888")
		self.assertEqual(self.client.create_shipment.call_args.args[0]["ship_to"]["address_line1"],
			"12 Other Road")

	def test_a_label_that_cannot_be_voided_keeps_the_order_as_it_was(self):
		"""Bound book and label must name one dealer, so the correction waits for the void."""
		order = self.shipped_order()
		self.client.cancel_shipment.side_effect = ShipStationError("label exists", status_code=400)
		self.client.find_shipment_by_external_id.return_value = {"shipment_id": "se-777"}
		with self.assertRaises(frappe.ValidationError):
			self.correct_licence(order, OTHER_DEALER)
		order.reload()
		self.assertEqual((order.ffl_number, order.atf_ffl_record, order.shipstation_order_id),
			(FFL, FFL, "se-777"))

	def test_a_shipment_already_voided_by_hand_does_not_block_the_correction(self):
		order = self.shipped_order()
		self.client.cancel_shipment.side_effect = ShipStationError("cancelled", status_code=400)
		order = self.correct_licence(order, OTHER_DEALER)
		self.assertFalse(order.atf_ffl_record)
		self.assertFalse(order.shipstation_order_id)

	def test_the_same_licence_typed_without_hyphens_changes_nothing(self):
		order = self.correct_licence(self.shipped_order(), FFL.replace("-", ""))
		self.client.cancel_shipment.assert_not_called()
		self.assertEqual((order.atf_ffl_record, order.shipstation_order_id), (FFL, "se-777"))

	def test_an_edit_after_dispose_leaves_the_booked_dealer(self):
		order = self.shipped_order()
		self.dispose(order)
		order = self.correct_licence(order, OTHER_DEALER)
		self.assertEqual(order.atf_ffl_record, FFL)
		self.client.cancel_shipment.assert_not_called()


class TestAnOrderCancelledAfterShip(_RealShipCase):
	"""Cancelled on GunBroker with the shipment already in ShipStation: the gun goes
	back on sale, so nobody may buy that label any more."""

	def setUp(self):
		super().setUp()
		self._start(patch.object(orders, "fire_serial_channel_return"))
		self.queued = []
		self._start(patch("frappe.enqueue",
			side_effect=lambda method, **kw: self.queued.append((method, kw))))
		self.sent = []
		self._start(patch.object(orders, "notify_admins",
			side_effect=lambda subject, message, **kw: self.sent.append((subject, message))))

	def cancelled(self, order):
		return self.ingest(self.detail(qty=1, order_id=order.gb_order_id, status=6))

	def voids(self):
		return [kw for method, kw in self.queued if method.endswith("void_cancelled_shipment")]

	def test_the_shipment_is_voided_once_the_poll_has_committed(self):
		order = self.cancelled(self.shipped_order())
		self.assertEqual(order.order_status, "Cancelled")
		self.client.cancel_shipment.assert_not_called()  # the poll holds the order's lock
		self.assertEqual(self.voids(), [{"queue": "short", "enqueue_after_commit": True,
			"gunbroker_order": order.name}])
		orders.void_cancelled_shipment(order.name)
		self.client.cancel_shipment.assert_called_once_with("se-777")
		order.reload()
		self.assertEqual(order.shipstation_status, "Cancelled")
		self.assertEqual(len(self.sent), 1)
		self.assertIn("se-777", self.sent[0][1])

	def test_a_shipment_that_cannot_be_voided_is_reported(self):
		order = self.cancelled(self.shipped_order())
		self.client.cancel_shipment.side_effect = ShipStationError("label exists", status_code=400)
		self.client.find_shipment_by_external_id.return_value = {"shipment_id": "se-777"}
		orders.void_cancelled_shipment(order.name)
		subject, message = self.sent[-1]
		self.assertIn("still open", subject)
		self.assertIn("se-777", message)
		self.assertIn("do not ship", message)

	def test_an_order_that_is_not_cancelled_keeps_its_shipment(self):
		order = self.shipped_order()
		orders.void_cancelled_shipment(order.name)
		self.client.cancel_shipment.assert_not_called()

	def test_an_order_that_never_shipped_has_nothing_to_void(self):
		order = self.paid_order(qty=1)
		self.cancelled(order)
		self.assertEqual(self.voids(), [])
		self.assertNotIn("ShipStation", self.sent[0][1])

	def test_a_refund_after_dispose_names_the_shipment_still_open(self):
		order = self.shipped_order()
		self.dispose(order)
		self.ingest(self.detail(qty=1, order_id=order.gb_order_id, status=13))
		self.assertIn("se-777", self.sent[-1][1])
		self.assertEqual(self.voids(), [])

	def test_a_refund_after_the_parcel_left_does_not(self):
		order = self.shipped_order()
		self.dispose(order)
		frappe.db.set_value("GunBroker Order", order.name, "tracking_pushed_at",
			frappe.utils.now_datetime())
		self.ingest(self.detail(qty=1, order_id=order.gb_order_id, status=13))
		self.assertNotIn("se-777", self.sent[-1][1])
