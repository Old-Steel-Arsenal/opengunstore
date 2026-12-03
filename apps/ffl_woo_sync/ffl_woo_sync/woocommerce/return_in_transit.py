"""WooCommerce reservation and shipment checks for a returned serial."""
from __future__ import annotations

import frappe
from frappe import _

from ffl_core.api.manual_order import _require_valid_ffl
from ffl_core.firearm import is_own_license
from ffl_core.reservations import CHANNEL_WOO, notify_channel_commitments_changed
from ffl_woo_sync.woocommerce.fulfillment import _is_paid_woo_status, _locally_disposed_rows
from ffl_woo_sync.woocommerce.refunds import _refund_may_cover_serials
from ffl_woo_sync.woocommerce.webhook import (
	_enqueue_serial_or_item_push,
	_release_serial,
	_reserve_serial,
)


def hold(serial: str, order) -> None:
	"""Restore the order's hold on its returned serial."""
	_reserve_serial(serial, order.name)
	_enqueue_serial_or_item_push(serial, site=order.site or "retail")
	# The receipt put the gun back on the shelf; GunBroker's item-level quantity is
	# the shelf less the web's commitments, so it must hear about this one.
	notify_channel_commitments_changed(
		frappe.db.get_value("Serial No", serial, "item_code"), source=CHANNEL_WOO)


def release(serial: str, order) -> None:
	"""Release a refunded return only when this Woo order still owns the hold."""
	owner = frappe.db.get_value("Serial No", serial, "woo_order", for_update=True)
	if owner != order.name:
		frappe.throw(_("Serial {0} is no longer reserved for web order {1}.").format(serial, order.name))
	_release_serial(serial, site=order.site or "retail")
	notify_channel_commitments_changed(
		frappe.db.get_value("Serial No", serial, "item_code"), source=CHANNEL_WOO)


def validate_reship(serial: str, order) -> None:
	"""Refuse an unpaid order or a refund that may include this unit."""
	if order.order_status != "Transferred":
		frappe.throw(_("Web order {0} is no longer marked Transferred.").format(order.name))
	if not _is_paid_woo_status(order.woo_status):
		frappe.throw(_("Web order {0} is no longer paid on WooCommerce.").format(order.name))
	if not any(row.confirmed_serial == serial for row in _locally_disposed_rows(order.serials)):
		frappe.throw(_("Serial {0} is no longer assigned to a local line on web order {1}.").format(
			serial, order.name))
	if _refund_may_cover_serials(order, {serial}):
		frappe.throw(_("Review the refund on web order {0} before re-shipping {1}.").format(
			order.name, serial), title=_("Refund Review Required"))


def destination(order) -> str:
	"""Revalidate the receiving FFL already linked to the order.

	The original shipment resolved the license, including collector licenses.
	Reverification and address changes belong before the stock transaction.
	"""
	dest = (order.atf_ffl_record or "").strip()
	if is_own_license(order.ffl_license or dest):
		frappe.throw(_("Web order {0} is for in-store pickup.").format(order.name),
			title=_("In-Store Pickup"))
	_require_valid_ffl(dest)
	return dest
