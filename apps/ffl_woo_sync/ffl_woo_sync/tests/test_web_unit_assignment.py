"""Naming the gun for a uniform-price web unit on the POS (``unit_assign``), and
the rule that keeps WooCommerce's copy from undoing it.

Real Serial Nos and real Woo Online Orders: which gun ends up reserved for which
order is the whole point, and only the database can say. Only outbound effects
are silenced (the queue, store pushes, the WooCommerce note and the HTTP call).
"""
from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.reservations import SuggestionPool
from ffl_woo_sync.woocommerce import unit_assign, webhook
from ffl_woo_sync.woocommerce.client import WooCommerceError

WEBHOOK = "ffl_woo_sync.woocommerce.webhook"
UNIFORM = "QA-UNITPICK-MOSIN"
PER_GUN = "QA-UNITPICK-PERGUN"
LINE = "501"


def _ensure_items():
	group = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
	for code, uniform in ((UNIFORM, 1), (PER_GUN, 0)):
		if not frappe.db.exists("Item", code):
			doc = frappe.get_doc({
				"doctype": "Item", "item_code": code, "item_name": code,
				"item_group": group, "stock_uom": "Nos", "has_serial_no": 1,
				"is_stock_item": 1})
			doc.flags.ignore_permissions = True
			doc.insert()
		frappe.db.set_value("Item", code, "uniform_sell_price", uniform, update_modified=False)
	frappe.db.commit()


def _serial(name, item=UNIFORM, *, reserved_for=""):
	doc = frappe.get_doc({"doctype": "Serial No", "serial_no": name, "item_code": item})
	doc.flags.ignore_permissions = True
	doc.insert()
	frappe.db.set_value("Serial No", name, {"status": "Active",
		"woo_reserved": 1 if reserved_for else 0, "woo_order": reserved_for},
		update_modified=False)
	return name


def _order(units=1, item=UNIFORM, **row):
	doc = frappe.get_doc({
		"doctype": "Woo Online Order", "woo_order_id": f"UP-{frappe.generate_hash(length=8)}",
		"order_status": "Pending Fulfillment", "site": "retail", "customer_name": "QA Unit Pick",
		"serials": [dict({"item_code": item, "woo_line_id": LINE, "unit_index": i,
			"fulfillment": "local"}, **row) for i in range(units)],
	})
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc


def _row(order_name, index=0):
	return frappe.db.get_value("Woo Online Order Serial",
		{"parent": order_name, "unit_index": index},
		["confirmed_serial", "reservation_error", "woo_serial_seen", "woo_serial_unsynced"],
		as_dict=True)


def _held_by(serial):
	return frappe.db.get_value("Serial No", serial, "woo_order") or ""


class UnitAssignCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_ensure_items()

	def setUp(self):
		stack = ExitStack()
		self.enqueued = stack.enter_context(patch("frappe.enqueue"))
		for target in ("_enqueue_serial_or_item_push", "_queue_wc_order_note", "_log_error"):
			stack.enter_context(patch(f"{WEBHOOK}.{target}"))
		self.addCleanup(stack.close)
		self.tag = frappe.generate_hash(length=6).upper()

	def sn(self, n, **kw):
		return _serial(f"UP-{self.tag}-{n}", **kw)

	def assign(self, order, serial, index=0):
		return unit_assign.assign_web_unit_serial(order.name, f"{LINE}:{index}", serial)


class NamingAGun(UnitAssignCase):
	def test_the_gun_is_reserved_for_the_order_and_queued_for_woocommerce(self):
		gun = self.sn(1)
		order = _order()
		self.assertEqual(self.assign(order, gun), {"ok": True, "serial": gun})
		row = _row(order.name)
		self.assertEqual(row.confirmed_serial, gun)
		self.assertEqual(row.woo_serial_unsynced, 1)
		self.assertEqual(_held_by(gun), order.name)
		methods = [c.args[0] for c in self.enqueued.call_args_list]
		self.assertIn("ffl_woo_sync.woocommerce.unit_assign.push_unit_serials", methods)

	def test_another_gun_swaps_them(self):
		first, second = self.sn(1), self.sn(2)
		order = _order()
		self.assign(order, first)
		self.assign(order, second)
		self.assertEqual(_row(order.name).confirmed_serial, second)
		self.assertEqual(_held_by(second), order.name)
		self.assertEqual(_held_by(first), "", "the old gun goes back on the shelf")

	def test_unassigning_frees_the_gun_and_reopens_the_unit(self):
		gun = self.sn(1)
		order = _order()
		self.assign(order, gun)
		self.assign(order, "")
		self.assertFalse(_row(order.name).confirmed_serial)
		self.assertEqual(_held_by(gun), "")

	def test_a_sibling_unit_keeps_its_gun_when_one_unit_is_changed(self):
		a, b, c = self.sn(1), self.sn(2), self.sn(3)
		order = _order(units=2)
		self.assign(order, a, 0)
		self.assign(order, b, 1)
		self.assign(order, c, 1)
		self.assertEqual(_held_by(a), order.name)
		self.assertEqual(_held_by(c), order.name)
		self.assertEqual(_held_by(b), "")


class RefusalsChangeNothing(UnitAssignCase):
	def test_one_gun_cannot_fill_two_units_of_the_order(self):
		gun = self.sn(1)
		order = _order(units=2)
		self.assign(order, gun, 0)
		with self.assertRaises(frappe.ValidationError):
			self.assign(order, gun, 1)
		self.assertFalse(_row(order.name, 1).confirmed_serial)

	def test_a_sibling_unit_s_placeholder_is_refused(self):
		hold, other = self.sn(1), self.sn(2)
		order = _order(units=2)
		frappe.db.set_value("Woo Online Order Serial", {"parent": order.name, "unit_index": 0},
			"stock_hold_serial", hold)
		frappe.db.set_value("Serial No", hold, {"woo_reserved": 1, "woo_order": order.name},
			update_modified=False)
		with self.assertRaises(frappe.ValidationError):
			self.assign(order, hold, 1)
		self.assertEqual(_held_by(hold), order.name)
		self.assertEqual(_held_by(other), "")

	def test_the_refusal_does_not_promise_a_woocommerce_retry(self):
		gun = self.sn(1)
		theirs = _order(confirmed_serial=gun)
		frappe.db.set_value("Serial No", gun, {"woo_reserved": 1, "woo_order": theirs.name},
			update_modified=False)
		with self.assertRaises(frappe.ValidationError) as caught:
			self.assign(_order(), gun)
		self.assertNotIn(webhook.WOO_REAPPLY_TAIL.strip(), str(caught.exception))
		self.assertIn("pick another", str(caught.exception))

	def test_a_gun_another_web_order_confirmed_is_refused(self):
		gun = self.sn(1)
		theirs = _order(confirmed_serial=gun)
		frappe.db.set_value("Serial No", gun, {"woo_reserved": 1, "woo_order": theirs.name},
			update_modified=False)
		mine = _order()
		with self.assertRaises(frappe.ValidationError):
			self.assign(mine, gun)
		self.assertEqual(_held_by(gun), theirs.name)
		self.assertFalse(_row(mine.name).confirmed_serial)

	def test_a_gun_of_another_model_is_refused(self):
		gun = self.sn(1, item=PER_GUN)
		order = _order()
		with self.assertRaises(frappe.ValidationError):
			self.assign(order, gun)
		self.assertEqual(_held_by(gun), "")

	def test_a_per_gun_listing_unit_is_not_picked_here(self):
		gun = self.sn(1, item=PER_GUN)
		order = _order(item=PER_GUN)
		with self.assertRaises(frappe.ValidationError):
			self.assign(order, gun)

	def test_a_gun_whose_4473_is_done_on_the_pickup_ticket_stays(self):
		"""The bound-book entry names the ticket until it is submitted, and the web order only then."""
		order, gun, other = _order(), self.sn(1), self.sn(2)
		self.assign(order, gun)
		ticket, entry = f"UP-T-{order.name}", f"UP-D-{order.name}"
		frappe.get_doc({"doctype": "POS Invoice", "name": ticket, "woo_online_order": order.name}).db_insert()
		frappe.get_doc({"doctype": "FFL Disposition", "name": entry, "docstatus": 1, "serial": gun,
			"linked_pos_invoice": ticket}).db_insert()
		for change in (other, ""):
			with self.assertRaisesRegex(frappe.ValidationError, "Redo 4473"):
				self.assign(order, change)
		frappe.db.set_value("FFL Disposition", entry, "docstatus", 2)
		self.assign(order, other)
		self.assertEqual(_held_by(other), order.name)

	def test_an_order_no_longer_pending_is_refused(self):
		gun = self.sn(1)
		order = _order()
		frappe.db.set_value("Woo Online Order", order.name, "order_status", "Transferred")
		with self.assertRaises(frappe.ValidationError):
			self.assign(order, gun)


class TheCard(UnitAssignCase):
	def test_units_are_offered_the_oldest_free_guns_once_across_orders(self):
		old, new = self.sn(1), self.sn(2)
		pool = SuggestionPool()
		first, _ = unit_assign.assign_units(_order(), pool)
		second, picks = unit_assign.assign_units(_order(), pool)
		mine = [s for s in (old, new)]
		self.assertEqual(first[0]["suggested"], old)
		self.assertEqual(second[0]["suggested"], new)
		self.assertEqual([p["serial"] for p in picks[UNIFORM] if p["serial"] in mine], mine)

	def test_the_placeholder_held_for_the_unit_is_its_suggestion(self):
		hold = self.sn(1)
		order = _order(stock_hold_serial=hold)
		frappe.db.set_value("Serial No", hold, {"woo_reserved": 1, "woo_order": order.name},
			update_modified=False)
		units, picks = unit_assign.assign_units(frappe.get_doc("Woo Online Order", order.name),
			SuggestionPool())
		self.assertEqual(units[0]["suggested"], hold)
		self.assertNotIn(hold, [p["serial"] for p in picks.get(UNIFORM, [])],
			"a placeholder is offered to its own unit only")
		self.assign(order, hold)
		self.assertEqual(_held_by(hold), order.name)

	def test_a_per_gun_listing_has_no_unit_rows(self):
		units, _ = unit_assign.assign_units(_order(item=PER_GUN), SuggestionPool())
		self.assertEqual(units, [])


class LastEditWins(UnitAssignCase):
	"""``_apply_serials_from_woo``: a WooCommerce value is news only once."""

	def _apply(self, order_name, value):
		order = frappe.get_doc("Woo Online Order", order_name)
		lines = [{"id": LINE, "meta_data": [{"key": "firearm_serials", "value": [value]}]}]
		with webhook.woo_site("retail"):
			if webhook._apply_serials_from_woo(order, lines):
				order.flags.ignore_permissions = True
				order.save()

	def test_an_old_woocommerce_value_does_not_undo_a_pos_pick(self):
		typed, picked = self.sn(1), self.sn(2)
		order = _order()
		self._apply(order.name, typed)
		self.assertEqual(_row(order.name).woo_serial_seen, typed)
		self.assign(order, picked)
		self._apply(order.name, typed)  # any later order update re-sends it
		self.assertEqual(_row(order.name).confirmed_serial, picked)
		self.assertEqual(_held_by(picked), order.name)

	def test_a_new_woocommerce_value_wins_over_the_pos_pick(self):
		picked, typed = self.sn(1), self.sn(2)
		order = _order()
		self.assign(order, picked)
		self._apply(order.name, typed)
		self.assertEqual(_row(order.name).confirmed_serial, typed)
		self.assertEqual(_held_by(picked), "")

	def test_an_old_woocommerce_value_does_not_undo_an_unassign(self):
		typed = self.sn(1)
		order = _order()
		self._apply(order.name, typed)
		self.assign(order, "")
		self._apply(order.name, typed)
		self.assertFalse(_row(order.name).confirmed_serial)
		self.assertEqual(_held_by(typed), "")

	def test_a_refused_value_is_still_retried(self):
		gun = self.sn(1)
		other = _order(confirmed_serial=gun)
		frappe.db.set_value("Serial No", gun, {"woo_reserved": 1, "woo_order": other.name},
			update_modified=False)
		order = _order()
		self._apply(order.name, gun)
		self.assertTrue(_row(order.name).reservation_error)
		frappe.db.set_value("Serial No", gun, {"woo_reserved": 0, "woo_order": ""},
			update_modified=False)
		self._apply(order.name, gun)  # the 2-hourly sweep re-sends the same value
		self.assertEqual(_row(order.name).confirmed_serial, gun)


class WriteBack(UnitAssignCase):
	def test_the_pick_is_written_by_line_and_unit_then_marked_written(self):
		gun = self.sn(1)
		order = _order(units=2)
		self.assign(order, gun, 1)
		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			self.assertEqual(unit_assign.push_unit_serials(order.name, by="Clerk"), unit_assign.WRITTEN)
		method, path = client.return_value._request.call_args.args
		kwargs = client.return_value._request.call_args.kwargs
		self.assertEqual((method, path), ("PUT", f"orders/{order.woo_order_id}/serials"))
		self.assertEqual(kwargs["namespace"], "ffl-core/v1")
		self.assertEqual(kwargs["json"], {"units": [{"item_id": int(LINE), "index": 1,
			"serial": gun}], "by": "Clerk"})
		row = _row(order.name, 1)
		self.assertEqual((row.woo_serial_unsynced, row.woo_serial_seen), (0, gun))

	def test_a_store_without_the_route_keeps_it_for_the_sweep(self):
		gun = self.sn(1)
		order = _order()
		self.assign(order, gun)
		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			client.return_value._request.side_effect = WooCommerceError('PUT x → 404: {"code":"rest_no_route"}', status_code=404)
			self.assertEqual(unit_assign.push_unit_serials(order.name), unit_assign.NO_ROUTE)
		self.assertEqual(_row(order.name).woo_serial_unsynced, 1)

	def test_a_pick_made_while_a_write_was_out_stays_marked(self):
		first, second = self.sn(1), self.sn(2)
		order = _order()
		self.assign(order, first)

		def _meanwhile(*args, **kwargs):
			self.assign(order, second)  # staff change the gun while the PUT is out

		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			client.return_value._request.side_effect = _meanwhile
			unit_assign.push_unit_serials(order.name)
		row = _row(order.name)
		self.assertEqual((row.confirmed_serial, row.woo_serial_unsynced), (second, 1))

	def test_a_pick_disposed_straight_away_is_still_written(self):
		gun = self.sn(1)
		order = _order()
		self.assign(order, gun)
		frappe.db.set_value("Woo Online Order", order.name, "order_status", "Transferred")
		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			self.assertEqual(unit_assign.push_unit_serials(order.name), unit_assign.WRITTEN)
		client.return_value._request.assert_called_once()

	def test_the_sweep_asks_a_store_without_the_route_once_per_run(self):
		orders = []
		for n in (1, 2):
			order = _order()
			self.assign(order, self.sn(n))
			orders.append(order.name)
		with patch("ffl_woo_sync.woocommerce.tasks._site_sync_enabled", return_value=True), \
				patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client, \
				patch.object(unit_assign, "safe_commit"):
			client.return_value._request.side_effect = WooCommerceError('PUT x → 404: {"code":"rest_no_route"}', status_code=404)
			out = unit_assign.push_unsynced_unit_serials()
		self.assertEqual(client.return_value._request.call_count, 1)
		self.assertEqual(out[unit_assign.NO_ROUTE], 1)
		self.assertGreaterEqual(out["skipped"], 1)

	def test_a_deleted_woocommerce_order_is_that_order_s_failure_only(self):
		order = _order()
		self.assign(order, self.sn(1))
		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client, \
				patch("frappe.log_error"):
			client.return_value._request.side_effect = WooCommerceError(
				'PUT x → 404: {"code":"rest_not_found"}', status_code=404)
			self.assertEqual(unit_assign.push_unit_serials(order.name), unit_assign.FAILED)

	def test_the_sweep_skips_a_store_that_is_switched_off(self):
		order = _order()
		self.assign(order, self.sn(1))
		with patch("ffl_woo_sync.woocommerce.tasks._site_sync_enabled", return_value=False), \
				patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			unit_assign.push_unsynced_unit_serials()
		client.return_value._request.assert_not_called()

	def test_an_unassign_clears_the_unit_on_woocommerce(self):
		gun = self.sn(1)
		order = _order()
		self.assign(order, gun)
		self.assign(order, "")
		with patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings") as client:
			unit_assign.push_unit_serials(order.name)
		units = client.return_value._request.call_args.kwargs["json"]["units"]
		self.assertEqual(units, [{"item_id": int(LINE), "index": 0, "serial": ""}])
