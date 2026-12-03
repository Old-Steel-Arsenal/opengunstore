"""Woo cancellation and refund behavior for a carrier return."""
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_woo_sync.woocommerce import refunds, return_in_transit, webhook


class TestWooReturnInTransit(FrappeTestCase):
	def test_cancel_webhook_releases_only_ordinary_holds(self):
		order = "WOO-TRANSIT-1"
		reserved = [
			{"name": "RETURNED", "item_code": "ITEM-1", "woo_product_id": "WC-1"},
			{"name": "ORDINARY", "item_code": "ITEM-1", "woo_product_id": "WC-2"},
		]
		with (
			patch("frappe.db.get_value", return_value={"name": order, "site": "retail"}),
			patch("frappe.db.set_value") as update,
			patch("frappe.get_all", return_value=reserved),
			patch("ffl_core.api.return_in_transit.unresolved_return_serials", return_value={"RETURNED"}),
			patch.object(webhook.preorder, "on_order_cancelled"),
			patch("ffl_woo_sync.woocommerce.refunds.alert_if_invoiced"),
			patch.object(webhook, "note_web_order"),
			patch.object(webhook, "crm_after_commit"),
			patch("frappe.get_hooks", return_value=[]),
			patch("frappe.enqueue") as enqueue,
		):
			webhook._handle_order_cancelled({"id": 42, "status": "refunded"})

		released = [call.args[1] for call in update.call_args_list if call.args[0] == "Serial No"]
		self.assertEqual(released, ["ORDINARY"])
		self.assertEqual([call.kwargs["serial_no"] for call in enqueue.call_args_list], ["ORDINARY"])

	def test_a_refund_on_another_line_does_not_block_reshipping(self):
		order = frappe._dict(order_total=300, serials=[
			frappe._dict(confirmed_serial="RETURNED", woo_line_id="1"),
			frappe._dict(confirmed_serial="OTHER", woo_line_id="2"),
		], refunds=[frappe._dict(
			woo_refund_id="10", refund_amount=100, breakdown_status="Fetched",
			returned_lines='[{"line_id": "2", "qty": 1, "total": 100}]')])
		self.assertFalse(refunds._refund_may_cover_serials(order, {"RETURNED"}))
		self.assertTrue(refunds._refund_may_cover_serials(order, {"OTHER"}))
		order.refunds[0].breakdown_status = "Pending"
		self.assertTrue(refunds._refund_may_cover_serials(order, {"RETURNED"}))

	def test_paid_return_must_belong_to_a_locally_fulfilled_line(self):
		order = frappe._dict(name="WOO-TRANSIT-1", order_status="Transferred", woo_status="completed",
			order_total=100, serials=[frappe._dict(confirmed_serial="RETURNED", fulfillment="direct")])
		with self.assertRaisesRegex(frappe.ValidationError, "no longer assigned"):
			return_in_transit.validate_reship("RETURNED", order)
		order.serials[0].fulfillment = "local"
		return_in_transit.validate_reship("RETURNED", order)
		order.order_status = "Cancelled"
		with self.assertRaisesRegex(frappe.ValidationError, "no longer marked Transferred"):
			return_in_transit.validate_reship("RETURNED", order)

	def test_revived_order_does_not_reopen_an_unresolved_return(self):
		order = frappe._dict(name="WOO-TRANSIT-2", order_status="Cancelled", serials=[])
		with (
			patch("frappe.db.exists", return_value=False),
			patch("frappe.db.get_value"),
			patch.object(webhook.preorder, "preorder_lines", return_value=[]),
			patch("ffl_core.api.return_in_transit.unresolved_return_serials", return_value={"RETURNED"}),
		):
			self.assertFalse(webhook._reopen_if_revived(order, {"status": "processing"}))
		self.assertEqual(order.order_status, "Cancelled")

	def test_hold_tells_the_other_channels(self):
		order = frappe._dict(name="WOO-TRANSIT-3", site="retail")
		with (
			patch.object(return_in_transit, "_reserve_serial") as reserve,
			patch.object(return_in_transit, "_enqueue_serial_or_item_push"),
			patch("frappe.db.get_value", return_value="ITEM-1"),
			patch.object(return_in_transit, "notify_channel_commitments_changed") as notify,
		):
			return_in_transit.hold("RETURNED", order)
		reserve.assert_called_once_with("RETURNED", "WOO-TRANSIT-3")
		notify.assert_called_once_with("ITEM-1", source=return_in_transit.CHANNEL_WOO)
