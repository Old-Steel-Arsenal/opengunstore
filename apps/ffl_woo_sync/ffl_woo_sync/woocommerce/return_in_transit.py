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
	from ffl_core.setup.tax import sales_tax_and_excise_accounts
	from ffl_woo_sync.woocommerce.revenue import _sales_tax_account

	company = credits[0].company
	tax_accounts = {_sales_tax_account(company), *sales_tax_and_excise_accounts(company)[1]}
	ship_account = shipping_account_name(company)
	tax = ship = total = 0.0
	for credit in credits:
		total += abs(flt(credit.grand_total))
		for row in credit.get("taxes") or []:
			if row.account_head in tax_accounts:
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


def refund_plan(order, doc, original, prior: list, entered: dict, reference: str) -> dict:
	"""What WooCommerce refunded and the invoice still books: the gap between the
	invoice (less its credit notes) and the order's net after refunds. A refund the
	automatic reconcile already netted off the invoice is not in the gap, so it is
	never credited twice. Tax and freight come from the refund breakdown; without a
	read breakdown everything is goods, the same rule the automatic reconcile uses.

	When the gap is more than this unit sold for and another returned unit of the
	order is still waiting (two returned guns refunded at once), this credit takes
	the unit's goods and its share of the tax; the rest stays for the next unit's
	credit. Otherwise (the refund also covered another line, or its breakdown was
	not read) the split is unknown and the credit note must be made by hand."""
	from ffl_core.api.return_in_transit import (
		ManualCreditRequired,
		open_posting_date,
		remaining_charges,
		unit_net,
		unresolved_return_serials,
	)
	from ffl_core.setup.shipping_charge import shipping_account_name
	from ffl_woo_sync.woocommerce.refunds import net_excise, target_net
	from ffl_woo_sync.woocommerce.revenue import _sales_tax_account

	if any(v is not None for v in entered.values()) or reference:
		frappe.throw(_("A web order's refund amounts come from WooCommerce and cannot be entered."))
	if has_pending_breakdown(order):
		frappe.throw(_("The refund breakdown for web order {0} has not been read from WooCommerce yet. "
			"Try again after the next sync.").format(order.name), title=_("Refund Not Read Yet"))
	if total_refunded(order) <= 0.005:
		frappe.throw(_("Web order {0} has no refund recorded. Refund it on WooCommerce first.").format(order.name),
			title=_("No Refund Recorded"))
	company = original.company
	tax_account, ship_account = _sales_tax_account(company), shipping_account_name(company)
	booked_total = flt(original.grand_total) - sum(abs(flt(c.grand_total)) for c in prior)
	gap = flt(booked_total - target_net(order), 2)
	left = remaining_charges(original, prior)
	tax = excise = ship = 0.0
	excise_account = None
	breakdown_read = all(r.get("breakdown_status") == "Fetched" for r in (order.refunds or []))
	if breakdown_read:
		tax_refunded, ship_refunded = refund_split(order) or (0.0, 0.0)
		excise_kept, excise_account, unknown = net_excise(order, company)
		if not left.get(excise_account):  # booked whole on the sales tax account
			excise_kept, excise_account = 0.0, None
		elif unknown:
			frappe.throw(unknown, ManualCreditRequired, title=_("Refund Needs a Hand-Made Credit Note"))
		else:
			excise = max(0.0, flt(left[excise_account] - excise_kept, 2))
		if left.get(tax_account):
			tax = max(0.0, flt(left[tax_account] - max(0.0,
				flt(order.total_tax) - tax_refunded - excise_kept), 2))
		if left.get(ship_account):
			ship = max(0.0, flt(left[ship_account] - max(0.0, flt(order.shipping_total) - ship_refunded), 2))
	goods = flt(gap - tax - excise - ship, 2)
	notes = []
	cap = unit_net(original, doc)
	if goods > cap + 0.005:
		others = unresolved_return_serials("woo_online_order", order.name) - {doc.serial}
		if not breakdown_read or not others:
			frappe.throw(_("WooCommerce refunded {0} on web order {1}, more than serial {2} sold for ({3}) with "
				"its tax and freight, and no other returned unit is waiting for the rest. Make the credit note "
				"by hand and select it here.").format(flt(gap, 2), order.name, doc.serial, cap),
				ManualCreditRequired, title=_("Refund Needs a Hand-Made Credit Note"))
		share = cap / goods
		notes.append(_("WooCommerce refunded {0} more than this unit; it stays for the next credit note.").format(
			flt(gap - cap - (tax + excise) * share, 2)))
		goods, tax, excise, ship = cap, flt(tax * share, 2), flt(excise * share, 2), 0.0
	recorded = max((r.recorded_on for r in (order.refunds or []) if r.get("recorded_on")), default=None)
	posting_date = open_posting_date(company, recorded)
	charges = {tax_account: tax, ship_account: ship}
	labels = {tax_account: _("Sales tax"), ship_account: _("Shipping")}
	if excise_account:
		charges[excise_account], labels[excise_account] = excise, _("Excise tax")
	return {
		"goods": goods, "charges": charges, "labels": labels,
		"posting_date": posting_date, "editable": False, "notes": notes,
		"payment": {"mode": _woo_mode(company), "posting_date": posting_date,
			"reference": f"Woo #{order.woo_order_id} refund", "remarks": None},
	}


def _woo_mode(company: str) -> str:
	from ffl_woo_sync.woocommerce.revenue import _ensure_mode_of_payment
	return _ensure_mode_of_payment(company)


def after_refund(order, credit, payment) -> None:
	"""Nothing to stamp: the web order's refunds are its own record."""

