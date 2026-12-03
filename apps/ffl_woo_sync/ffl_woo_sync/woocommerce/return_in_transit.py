"""WooCommerce reservation and shipment checks for a returned serial."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

from ffl_core.api.manual_order import _require_valid_ffl
from ffl_core.firearm import is_own_license
from ffl_core.reservations import CHANNEL_WOO, notify_channel_commitments_changed
from ffl_woo_sync.woocommerce.fulfillment import _is_paid_woo_status, _locally_disposed_rows
from ffl_woo_sync.woocommerce.refunds import (
	_refund_may_cover_serials,
	has_pending_breakdown,
	refund_split,
	total_refunded,
)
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


def validate_credit(order, credits: list) -> None:
	"""The credit notes may take back only what WooCommerce refunded: in total, in
	sales tax and in freight, summed over every credit against the order invoice."""
	if has_pending_breakdown(order):
		frappe.throw(_("The refund breakdown for web order {0} has not been read from WooCommerce yet. "
			"Try again after the next sync.").format(order.name), title=_("Refund Not Read Yet"))
	refunded = total_refunded(order)
	if refunded <= 0.005:
		frappe.throw(_("Web order {0} has no refund recorded. Refund it on WooCommerce first.").format(order.name),
			title=_("No Refund Recorded"))
	# The tax / freight split is known only when every refund's breakdown was read; a
	# rejected or legacy one leaves the total cap and the core per-account check.
	split = refund_split(order) if all(
		r.get("breakdown_status") == "Fetched" for r in (order.refunds or [])) else None
	from ffl_core.setup.shipping_charge import shipping_account_name
	from ffl_woo_sync.woocommerce.revenue import _sales_tax_account

	company = credits[0].company
	tax_account, ship_account = _sales_tax_account(company), shipping_account_name(company)
	tax = ship = total = 0.0
	for credit in credits:
		total += abs(flt(credit.grand_total))
		for row in credit.get("taxes") or []:
			if row.account_head == tax_account:
				tax -= flt(row.tax_amount)
			elif row.account_head == ship_account:
				ship -= flt(row.tax_amount)
	limits = [(_("in total"), total, refunded)]
	if split:
		limits += [(_("sales tax"), tax, split[0]), (_("shipping"), ship, split[1])]
	for label, credited, limit in limits:
		if credited > limit + 0.005:
			frappe.throw(_("Credit notes for web order {0} take back {1} {2}, but WooCommerce refunded {3}. "
				"Enter only what the buyer got back.").format(order.name, flt(credited, 2), label, flt(limit, 2)),
				title=_("Credit Note Charges"))

