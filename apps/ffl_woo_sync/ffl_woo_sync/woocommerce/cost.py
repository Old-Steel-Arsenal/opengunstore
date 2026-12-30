"""The unit cost of a listed product → WooCommerce's Cost of Goods Sold field.

What each product carries is what the ledger is expected to book when it sells:

* a gun with its own page: its ledger value in the stock it is in now;
* a uniform-price gun: the average ledger value of its free guns;
* anything else the store ships: stock value / quantity over the store's own warehouses;
* a product a distributor ships: that house's unit price (``distributor_unit_costs`` hook).

WooCommerce copies the product's cost onto an order at checkout, and again whenever the
order is refunded or recalculated. So this writes the cost and nothing else (never a full
product push), and a product that sold out or came down keeps the last cost it had.

Every cost here is a float or None. None = not known: the product is left as it is, never
written as 0. 0.0 = known to carry none (a gun consigned to the store, whose cost depends on
the sale; a gun confirmed free): WooCommerce stores that as an empty field.

A reference figure on the shop only: the POS ledger is the book.
"""
from __future__ import annotations

import frappe
import requests
from frappe.utils import cint, flt
from rq.timeouts import JobTimeoutException

from ffl_core.api.cost_correction import serial_book_value
from ffl_core.firearm import _is_firearm_row, is_per_serial_priced
from ffl_core.warehouses import consignment_warehouse_names, custody_warehouse_names
from ffl_woo_sync.woocommerce import mapping
from ffl_woo_sync.woocommerce.client import WooCommerceClient, WooCommerceError, store_entry

FIELD = "sync_product_cost"
HOUSE_COST_HOOK = "distributor_unit_costs"
# A gun at or under this was received with a placeholder cost ($0, $0.01), as in
# ffl_core.api.cost_correction.
GUN_PLACEHOLDER_MAX = 1.0
UNIT_PLACEHOLDER_MAX = 0.01
BATCH_SIZE = 100
_ROLES = ("Stock Manager", "System Manager")
_SERIAL_FIELDS = ["name", "item_code", "warehouse", "company", "purchase_rate", "is_consignment",
	"is_transfer_gun", "zero_cost_confirmed"]


def enabled(site: str = "retail") -> bool:
	settings = store_entry(site)["settings"]
	return bool(cint(frappe.db.get_single_value(settings, FIELD)))


# ---------------------------------------------------------------- what it cost


def _gun_cost(row) -> float | None:
	"""One gun's cost, from its Serial No row (``_SERIAL_FIELDS``)."""
	if row.is_consignment:
		return 0.0
	if row.is_transfer_gun or not row.warehouse or row.warehouse in custody_warehouse_names():
		return None
	value = serial_book_value(row.item_code, row.warehouse, row.name, row.company)
	if value > GUN_PLACEHOLDER_MAX:
		return value
	free = row.zero_cost_confirmed and flt(row.purchase_rate) <= GUN_PLACEHOLDER_MAX
	return 0.0 if free else None


def serial_costs(serials) -> dict[str, float | None]:
	"""``{serial: cost}`` for guns that each have their own product."""
	rows = frappe.get_all("Serial No", filters={"name": ["in", list(serials)]},
		fields=_SERIAL_FIELDS) if serials else []
	return {row.name: _gun_cost(row) for row in rows}


def _shelf_cost(item) -> float | None:
	"""What the store's own sellable stock of an item-level product cost, per unit."""
	if _is_firearm_row(item):
		rows = frappe.get_all("Serial No", filters={"name": ["in", mapping.free_serials(item.name) or [""]]},
			fields=_SERIAL_FIELDS)
		if not rows:
			return None
		owned = [_gun_cost(row) for row in rows if not row.is_consignment]
		if not owned:
			return 0.0
		# One gun without a cost, a free one included, and the average says nothing.
		return flt(sum(owned) / len(owned), 2) if all(owned) else None
	skip = custody_warehouse_names() | consignment_warehouse_names()
	bins = [b for b in frappe.get_all("Bin", filters={"item_code": item.name, "actual_qty": [">", 0]},
		fields=["warehouse", "actual_qty", "stock_value"]) if b.warehouse not in skip]
	if not bins or any(flt(b.stock_value) / b.actual_qty <= UNIT_PLACEHOLDER_MAX for b in bins):
		return None
	return flt(sum(b.stock_value for b in bins) / sum(b.actual_qty for b in bins), 2)


def item_costs(item_codes) -> dict[str, float | None]:
	"""``{item_code: cost}`` for item-level products (a variant's own, never a template's)."""
	rows = frappe.get_all("Item", filters={"name": ["in", list(item_codes)], "has_variants": 0},
		fields=["name", "is_firearm", "item_group", "uniform_sell_price"]) if item_codes else []
	rows = [row for row in rows if not is_per_serial_priced(row)]
	house: dict = {}
	for path in frappe.get_hooks(HOUSE_COST_HOOK) or []:
		house.update(frappe.get_attr(path)([row.name for row in rows]) or {})
	return {row.name: (flt(house[row.name], 2) or None) if row.name in house else _shelf_cost(row)
		for row in rows}


# ---------------------------------------------------------------- the store


def payload(cost: float) -> dict:
	return {"cost_of_goods_sold": {"values": [{"defined_value": cost}]}}


def for_new_product(doctype: str, name: str, site: str = "retail") -> dict:
	"""What a create adds to its payload. A cost that cannot be read never holds a listing
	back: the next :func:`sync_costs` writes it."""
	try:
		if not enabled(site):
			return {}
		cost = (serial_costs if doctype == "Serial No" else item_costs)([name]).get(name)
		return payload(cost) if cost else {}
	except JobTimeoutException:
		raise
	except Exception:
		frappe.log_error(title=f"Woo product cost not read ({name})", message=frappe.get_traceback())
		return {}


def _listed(site: str) -> list[dict]:
	"""Every product on sale: ``{doctype, name, product_id, parent, cost}``."""
	from ffl_woo_sync.woocommerce.sync import _f
	from ffl_woo_sync.woocommerce.tasks import listed_item_filters, listed_serial_filters

	pid = _f(site, "product_id")
	items = frappe.get_all("Item", filters={**listed_item_filters(site), "disabled": 0, "has_variants": 0},
		fields=["name", pid, "variant_of"])
	parents = dict(frappe.get_all("Item", filters={"name": ["in", list({i.variant_of for i in items if i.variant_of}) or [""]]},
		fields=["name", pid], as_list=True))
	guns = frappe.get_all("Serial No", filters=listed_serial_filters(site), fields=["name", pid])
	rows = []
	for doctype, found, costs in (("Item", items, item_costs([i.name for i in items])),
			("Serial No", guns, serial_costs([g.name for g in guns]))):
		for row in found:
			if row.name not in costs or (row.get("variant_of") and not parents.get(row.variant_of)):
				continue
			rows.append({"doctype": doctype, "name": row.name, "product_id": str(row[pid]).strip(),
				"parent": str(parents.get(row.get("variant_of")) or ""), "cost": costs[row.name]})
	return rows


@frappe.whitelist()
def preview_product_costs(site: str = "retail") -> dict:
	"""The cost each listed product would carry on the website. Writes nothing and asks the
	website nothing.

	Args:
	    site: "retail" (default; the only store).

	Returns:
	    {"enabled": bool, "products": [{doctype, name, product_id, parent, cost}]}; cost null =
	    not known, the product is left as it is; 0 = left empty on the website.
	"""
	frappe.only_for(_ROLES)
	return {"enabled": enabled(site), "products": _listed(site)}


def scheduled_cost_sync() -> None:
	from ffl_woo_sync.woocommerce.tasks import RECONCILE_QUEUE, RECONCILE_TIMEOUT, _site_sync_enabled

	if _site_sync_enabled("retail") and enabled("retail"):
		frappe.enqueue("ffl_woo_sync.woocommerce.cost.sync_costs", queue=RECONCILE_QUEUE,
			timeout=RECONCILE_TIMEOUT, job_id="woo-product-costs::retail", deduplicate=True)


def sync_costs(site: str = "retail") -> dict:
	"""Write the cost of every listed product whose cost on the store differs.
	Returns ``{"written": n, "errors": [...]}``."""
	from ffl_woo_sync.woocommerce.sync import _push_with_retry

	if not enabled(site):  # switched off while the job waited
		return {"written": 0, "errors": []}
	rows = [row for row in _listed(site) if row["cost"] is not None]
	client = WooCommerceClient.from_settings(site)
	on_store = client.get_products([row["product_id"] for row in rows if not row["parent"]])
	written, errors = 0, []

	def differs(row, product) -> bool:
		if product is None:  # not answered this time: the next run reads it again
			return False
		if "cost_of_goods_sold" not in product:
			frappe.throw("Cost of Goods Sold is off on the website. Turn it on under WooCommerce, "
				"Settings, Advanced, Features.")
		return flt((product["cost_of_goods_sold"] or {}).get("total_value"), 2) != row["cost"]

	due = [row for row in rows if not row["parent"] and differs(row, on_store.get(row["product_id"]))]
	for start in range(0, len(due), BATCH_SIZE):
		chunk = due[start:start + BATCH_SIZE]
		updates = [{"id": int(row["product_id"]), **payload(row["cost"])} for row in chunk]
		try:
			answer = _push_with_retry(lambda: client.batch_update_products(updates), resend=True)
		except (WooCommerceError, requests.RequestException) as exc:
			errors.append(str(exc)[:200])
			continue
		failed = [e for e in answer.get("update") or [] if e.get("error")]
		errors += [f"{e.get('id')}: {e['error'].get('message')}" for e in failed]
		written += len(chunk) - len(failed)
	# lazy: one read per variable product and one write per variation;
	# upgrade path: variations/batch if a store lists hundreds of them.
	for parent in dict.fromkeys(row["parent"] for row in rows if row["parent"]):
		try:
			variations = client.list_variations(parent)
		except (WooCommerceError, requests.RequestException) as exc:
			errors.append(f"{parent}: {str(exc)[:200]}")
			continue
		for row in rows:
			if row["parent"] != parent or not differs(row, variations.get(row["product_id"])):
				continue
			body = payload(row["cost"])
			# Its own cost is the whole cost, never added to the parent's.
			body["cost_of_goods_sold"]["defined_value_is_additive"] = False
			try:
				_push_with_retry(lambda: client.update_variation(parent, row["product_id"], body), resend=True)
				written += 1
			except (WooCommerceError, requests.RequestException) as exc:
				errors.append(f"{row['product_id']}: {str(exc)[:200]}")
	if errors:
		frappe.log_error(title="Woo product cost sync: some products failed", message="\n".join(errors[:50]))
	return {"written": written, "errors": errors}
