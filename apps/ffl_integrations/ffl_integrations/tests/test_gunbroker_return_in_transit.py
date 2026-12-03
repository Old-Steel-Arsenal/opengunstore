"""A returned GunBroker unit stays with its order until re-shipment or refund."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations.gunbroker import orders, return_in_transit


class TestGunBrokerReturnInTransit(FrappeTestCase):
	def setUp(self):
		self.order = frappe._dict(name="GB-RETURN", order_status="Transferred", gb_status=5,
			payment_mode_used="Credit Card", ffl_received=1, atf_ffl_record="FFL-RETURN",
			serials=[frappe._dict(confirmed_serial="SN-RETURN", gb_item_id="item-1"),
				frappe._dict(confirmed_serial="SN-OTHER", gb_item_id="item-2", refunded_on_gb=1)])

	def test_only_an_irreconcilable_or_refunded_unit_is_refused(self):
		with patch.object(return_in_transit, "_refuse_what_must_never_be_booked"):
			return_in_transit.validate_reship("SN-RETURN", self.order)
			with self.assertRaisesRegex(frappe.ValidationError, "no longer expects"):
				return_in_transit.validate_reship("SN-OTHER", self.order)
			self.order.gb_status = orders.REFUND_STATUS
			with self.assertRaisesRegex(frappe.ValidationError, "no longer eligible"):
				return_in_transit.validate_reship("SN-RETURN", self.order)

	def test_holds_only_clear_shelf_stock_for_the_original_order(self):
		row = frappe._dict(item_code="RETURN-ITEM", status="Active", warehouse="Stock",
			gb_reserved=0, gb_order="")
		with (patch.object(frappe.db, "get_value", return_value=row),
				patch.object(frappe.db, "set_value") as write,
				patch.object(return_in_transit, "channel_reserve_columns", return_value=["gb_reserved", "gb_order"]),
				patch.object(return_in_transit, "channel_reservations", return_value=[]) as held,
				patch.object(orders, "_announce_exit") as exit_channel,
				patch.object(return_in_transit, "notify_channel_commitments_changed") as notify):
			return_in_transit.hold("SN-RETURN", self.order)
			write.assert_called_once_with("Serial No", "SN-RETURN",
				{"gb_reserved": 1, "gb_order": "GB-RETURN"}, update_modified=False)
			exit_channel.assert_called_once_with("SN-RETURN")
			notify.assert_called_once_with("RETURN-ITEM", source="gunbroker")
			write.reset_mock()
			held.return_value = [{"field": "woo_reserved", "ref": "WEB-OTHER"}]
			with self.assertRaisesRegex(frappe.ValidationError, "already held"):
				return_in_transit.hold("SN-RETURN", self.order)
			write.assert_not_called()

	def test_refund_release_requires_this_orders_hold(self):
		with (patch.object(orders, "release_serial_if_held_by", return_value=False) as release,
				patch.object(frappe.db, "get_value", return_value="RETURN-ITEM"),
				patch.object(return_in_transit, "notify_channel_commitments_changed") as notify):
			with self.assertRaisesRegex(frappe.ValidationError, "no longer holds"):
				return_in_transit.release("SN-RETURN", self.order)
			notify.assert_not_called()
			release.return_value = True
			return_in_transit.release("SN-RETURN", self.order)
			release.assert_called_with("GB-RETURN", "SN-RETURN")
			notify.assert_called_once_with("RETURN-ITEM", source="gunbroker")


class TestReleaseKeepsUnresolvedReturns(FrappeTestCase):
	"""Every GunBroker release path (unit dropped from a poll, serial swap, cancel)
	goes through release_serial_if_held_by; a returned unit must survive all of them."""

	def _release(self, unresolved):
		held = {"gb_reserved": 1, "gb_order": "GB-RETURN"}
		with (patch.object(frappe.db, "get_value", return_value=held),
				patch.object(frappe.db, "set_value") as write,
				patch("ffl_core.api.return_in_transit.unresolved_return_serials",
					return_value=unresolved) as lookup,
				patch.object(orders, "fire_serial_channel_return")):
			released = orders.release_serial_if_held_by("GB-RETURN", "SN-RETURN")
		lookup.assert_called_once_with("gunbroker_order", "GB-RETURN")
		return released, write

	def test_an_unresolved_return_keeps_its_hold(self):
		released, write = self._release({"SN-RETURN"})
		self.assertFalse(released)
		write.assert_not_called()

	def test_an_ordinary_hold_is_released(self):
		released, write = self._release(set())
		self.assertTrue(released)
		write.assert_called_once_with("Serial No", "SN-RETURN",
			{"gb_reserved": 0, "gb_order": ""}, update_modified=False)
