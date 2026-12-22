"""Services sold at a price typed at the counter: an Item with no price.

A non-stock, non-firearm sales Item with no price on the register's price list is *open priced*:
the register asks for the price when the item is added (public/js/pos_open_price.js).

The typed price is that sale's only. ERPNext would store it as the Item's price (Stock Settings
`auto_insert_price_list_rate_if_missing`), so before a price is typed the Item gets the expired
Item Price the locked lines use (setup/locked_lines). A real price set later removes it (``release``).
# lazy: with Stock Settings `update_existing_price_list_rate` on, ERPNext still stores the typed price.
"""
from __future__ import annotations

import frappe
from frappe.utils import cint, nowdate

from ffl_core.roles import COUNTER_ROLES
from ffl_core.setup.locked_lines import TOMBSTONE_DATE, insert_tombstone, locked_items

NOTE = (
	"ffl_core: this item's price is typed at each sale. Keeps ERPNext from storing the first "
	"sale's price. Expired on purpose; add another Item Price to give the item a price."
)


def _is_service(item_code: str) -> bool:
	from ffl_core.firearm import is_firearm_item

	item = frappe.db.get_value("Item", item_code, ["is_stock_item", "is_sales_item"], as_dict=True)
	return bool(item and cint(item.is_sales_item) and not cint(item.is_stock_item)
		and item_code not in locked_items() and not is_firearm_item(item_code))


def _hold(item_code: str, price_list: str) -> None:
	"""Any Item Price, expired or not, already stops ERPNext's insert: such an Item is left alone."""
	if not frappe.db.exists("Item Price", {"item_code": item_code, "price_list": price_list}) \
			and _is_service(item_code):
		insert_tombstone(item_code, price_list, NOTE)


def hold_open_prices(doc, method: str | None = None) -> None:
	"""POS Invoice / Sales Invoice / Sales Order before_validate: a price typed on Create Order or a
	desk form is not stored either."""
	from ffl_core.item_hooks import _default_selling_price_list

	price_list = doc.get("selling_price_list") or _default_selling_price_list()
	if price_list:
		for item_code in {r.item_code for r in doc.get("items") or [] if r.get("item_code")}:
			_hold(item_code, price_list)


def release(item_code: str) -> None:
	"""A real price is about to be set: remove the expired one, so it is not taken for the Item's price."""
	if item_code not in locked_items():
		frappe.db.delete("Item Price", {"item_code": item_code,
			"valid_from": TOMBSTONE_DATE, "valid_upto": TOMBSTONE_DATE})


@frappe.whitelist(methods=["POST"])
def asks_price(item_code: str, price_list: str) -> bool:
	"""Whether the register asks for this Item's price when it is added to the cart.

	Args:
	    item_code: Item code.
	    price_list: The register's selling price list.

	Returns:
	    True for a non-stock, non-firearm sales Item with no price on the list today.
	"""
	from erpnext.stock.get_item_details import get_price_list_rate_for

	frappe.only_for(COUNTER_ROLES)
	if not _is_service(item_code) or not frappe.db.exists("Price List", {"name": price_list, "selling": 1}):
		return False
	uom = frappe.db.get_value("Item", item_code, "stock_uom")
	if get_price_list_rate_for(frappe._dict(price_list=price_list, uom=uom, stock_uom=uom, qty=1,
			conversion_factor=1, transaction_date=nowdate()), item_code) is not None:
		return False   # a live price of 0 too: ERPNext puts the line back to 0 at every re-price
	_hold(item_code, price_list)
	return True
