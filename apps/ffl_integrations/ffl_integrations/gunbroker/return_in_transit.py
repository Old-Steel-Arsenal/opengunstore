"""GunBroker's order and hold rules for a serial returned by a carrier."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from ffl_core.api.manual_order import require_valid_ffl
from ffl_core.reservations import (
	CHANNEL_GUNBROKER,
	channel_reserve_columns,
	channel_reservations,
	notify_channel_commitments_changed,
)
from ffl_integrations.gunbroker import orders
from ffl_integrations.gunbroker.fulfillment import _refuse_what_must_never_be_booked


def validate_reship(serial: str, order) -> None:
	"""Verify the order still expects this specific paid unit."""
	status = cint(order.gb_status)
	if ((order.order_status or "") != "Transferred" or status in orders.UNWOUND_STATUSES
			or status == orders.LAYAWAY_STATUS or cint(order.is_chargeback)):
		frappe.throw(_("GunBroker order {0} is no longer eligible for re-shipment.").format(order.name))
	_refuse_what_must_never_be_booked(order)
	if not (order.payment_mode_used or "").strip():
		frappe.throw(_("No payment is recorded for GunBroker order {0}.").format(order.name))
	units = [row for row in order.serials if row.confirmed_serial == serial]
	if len(units) != 1 or cint(units[0].refunded_on_gb):
		frappe.throw(_("GunBroker order {0} no longer expects serial {1}.").format(order.name, serial))
	if not cint(order.ffl_received) and any(
			line.gb_item_id == units[0].gb_item_id and cint(line.is_ffl_required)
			for line in order.lines):
		frappe.throw(_("GunBroker order {0} is still waiting for the receiving licence.").format(order.name))


def destination(order) -> str:
	"""Revalidate the existing destination without another order-wide fulfillment."""
	# A collector's verification was recorded on the first shipment. Reusing the
	# linked record avoids the initial verification path, which commits on its own.
	destination_ffl = (order.atf_ffl_record or "").strip()
	if not destination_ffl:
		frappe.throw(_("GunBroker order {0} has no verified receiving FFL.").format(order.name))
	require_valid_ffl(destination_ffl)
	return destination_ffl


def hold(serial: str, order) -> None:
	"""Hold the returned serial without replacing another channel's reservation."""
	row = frappe.db.get_value("Serial No", serial,
		["item_code", "status", "warehouse", *channel_reserve_columns()],
		as_dict=True, for_update=True)
	if not row or row.status != "Active" or not row.warehouse:
		frappe.throw(_("Serial {0} is not back in stock.").format(serial))
	reservations = channel_reservations(serial, row=row)
	if any(r["field"] != "gb_reserved" or r["ref"] != order.name for r in reservations):
		frappe.throw(_("Serial {0} is already held for another sale.").format(serial))
	frappe.db.set_value("Serial No", serial,
		{"gb_reserved": 1, "gb_order": order.name}, update_modified=False)
	orders._announce_exit(serial)
	notify_channel_commitments_changed(row.item_code, source=CHANNEL_GUNBROKER)


def release(serial: str, order) -> None:
	"""Release the refunded unit and update the model listing's available stock."""
	if not orders.release_serial_if_held_by(order.name, serial):
		frappe.throw(_("GunBroker order {0} no longer holds serial {1}.").format(order.name, serial))
	item = frappe.db.get_value("Serial No", serial, "item_code")
	notify_channel_commitments_changed(item, source=CHANNEL_GUNBROKER)


def validate_credit(order, credits: list) -> None:
	"""Nothing to check against: GunBroker's refund breakdown is not in POS. The core
	check already refuses the store's own sales tax on a GunBroker credit (the invoice
	carries none); the rest follows the GunBroker refund procedure."""

