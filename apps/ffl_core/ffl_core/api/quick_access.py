"""Quick access: the register's own tabs of hand-picked tiles, in place of the item grid.

A store keeps its tabs on its POS Profile (``ffl_quick_access``, JSON ``[{"name", "items": [item_code]}]``),
so every register of the store shows the same tiles. The counter reads them (:func:`get`); a manager
changes them (:func:`save`): a price approver signed in, or anyone a price approver unlocks
with their counter PIN (:func:`unlock`, a token good for 15 minutes on that profile).

A tile is an item the register can sell, by the rules of ERPNext's own grid (enabled, a sales item,
not a variants template or fixed asset, in the profile's item groups when it names some), and not a
membership plan or fee (those are sold from the customer's Memberships panel,
``membership.POS_REFUSAL``). The register's own item search and All items list leave the plan and fee
items out too (:func:`get_items`, over ERPNext's).
"""
from __future__ import annotations

import zlib

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, nowdate

from ffl_core.roles import COUNTER_ROLES

FIELD = "ffl_quick_access"
MAX_TABS = 8
MAX_TILES = 48
NAME_LEN = 24
TOP_SELLER_DAYS = 30
# lazy: top sellers rank this many sold codes, then drop the unsellable; raise it if a store's
# 30-day list is mostly plan fees or disabled SKUs.
TOP_SELLER_SCAN = 500
TOKEN_TTL = 15 * 60
_TOKEN_KEY = "ffl-quick-access:"
# Tile tints: a firearm is always purple; every other item takes one by its Item Group.
FIREARM_COLOR = "purple"
GROUP_COLORS = ("amber", "green", "blue", "teal", "pink", "gray")


def _profile(pos_profile: str):
	from erpnext.selling.page.point_of_sale.point_of_sale import check_pos_profile_access

	frappe.only_for(COUNTER_ROLES)
	if not pos_profile or not frappe.db.exists("POS Profile", pos_profile):
		frappe.throw(_("Pick a POS Profile."))
	check_pos_profile_access(pos_profile)
	return frappe.db.get_value("POS Profile", pos_profile,
		["name", "warehouse", "selling_price_list", FIELD], as_dict=True)


def stored_tabs(profile) -> list[dict]:
	"""The profile's tabs as saved; anything unreadable reads as none."""
	try:
		tabs = frappe.parse_json(profile.get(FIELD) or "[]")
	except Exception:
		return []
	return [{"name": str(t.get("name") or ""), "items": [str(c) for c in t.get("items") or [] if c]}
		for t in tabs if isinstance(t, dict)] if isinstance(tabs, list) else []


def blocked_items() -> set[str]:
	"""Items the register never sells: every membership plan and plan fee item."""
	from ffl_core.membership import PLAN, plan_items

	return plan_items() if frappe.db.count(PLAN) else set()


def color_of(item_group: str | None, is_firearm) -> str:
	"""The tile's tint: purple for a firearm, else one per Item Group (the same group, the same tint)."""
	if cint(is_firearm):
		return FIREARM_COLOR
	# lazy: groups share six tints, so two groups may match; a per-group pick would need a setting.
	return GROUP_COLORS[zlib.crc32((item_group or "").encode()) % len(GROUP_COLORS)]


def _item_filters(pos_profile: str | None) -> dict:
	"""Item filters of ERPNext's register grid for this profile (``point_of_sale.get_items``)."""
	from erpnext.accounts.doctype.pos_profile.pos_profile import get_item_groups

	filters = {"disabled": 0, "is_sales_item": 1, "has_variants": 0, "is_fixed_asset": 0}
	groups = get_item_groups(pos_profile) if pos_profile else []
	if groups:
		filters["item_group"] = ("in", groups)
	return filters


def _sellable(codes, pos_profile: str | None = None) -> dict:
	"""{item_code: Item row} of *codes* the register may sell (see the module docstring)."""
	codes = [c for c in dict.fromkeys(codes) if c]
	if not codes:
		return {}
	blocked = blocked_items()
	rows = frappe.get_all("Item", filters={"name": ("in", codes), **_item_filters(pos_profile)},
		fields=["name", "item_name", "item_group", "stock_uom", "sales_uom", "is_stock_item", "is_firearm"])
	return {r.name: r for r in rows if r.name not in blocked}


def _price(item, prices: list) -> tuple[str, float]:
	"""(uom, rate) the way ERPNext's grid prices a card: the stock UOM's price, else the sales UOM's,
	else the first price there is, in that price's UOM."""
	chosen = None
	if item.sales_uom and item.sales_uom != item.stock_uom:
		chosen = next((p for p in prices if p.uom == item.sales_uom), None)
	chosen = chosen or next((p for p in prices if p.uom in (None, "", item.stock_uom)), None)
	chosen = chosen or (prices[0] if prices else None)
	if not chosen:
		return item.stock_uom, 0.0
	return chosen.uom or item.stock_uom, flt(chosen.price_list_rate)


def tiles(profile, codes) -> list[dict]:
	"""Each sellable code as a tile, in order: name, UOM and price on the profile's price list (as
	ERPNext's grid picks them), stock in the profile's warehouse less open tickets (None for a non-stock
	item), tint."""
	from erpnext.accounts.doctype.pos_invoice.pos_invoice import get_available_stock_qty
	from erpnext.stock.get_item_details import get_conversion_factor

	items = _sellable(codes, profile.name)
	if not items:
		return []
	prices = {}
	if profile.selling_price_list:
		today = nowdate()
		for p in frappe.get_all("Item Price", filters={"item_code": ("in", list(items)), "price_list":
				profile.selling_price_list, "selling": 1}, fields=["item_code", "uom", "price_list_rate", "valid_from",
				"valid_upto"], order_by="valid_from desc"):
			if (p.valid_from and str(p.valid_from) > today) or (p.valid_upto and str(p.valid_upto) < today):
				continue
			prices.setdefault(p.item_code, []).append(p)
	# lazy: open tickets are found among every register line ever sold of these items; start from the
	# unconsolidated tickets once a store's volume makes a tab slow.
	stock = {(c, profile.warehouse): 0 for c, it in items.items() if cint(it.is_stock_item)} if profile.warehouse else {}
	available = get_available_stock_qty(stock)[0] if stock else {}
	out = []
	for code in dict.fromkeys(codes):
		it = items.get(code)
		if not it:
			continue
		uom, rate = _price(it, prices.get(code, []))
		qty = None
		if cint(it.is_stock_item):
			qty = flt(available.get((code, profile.warehouse)))
			if qty and uom != it.stock_uom:
				qty = qty // (flt(get_conversion_factor(code, uom).get("conversion_factor")) or 1)
		out.append({"item_code": code, "item_name": it.item_name or code, "uom": uom, "rate": rate,
			"is_firearm": cint(it.is_firearm), "actual_qty": qty, "color": color_of(it.item_group, it.is_firearm)})
	return out


def can_edit(pos_profile: str, token: str | None = None) -> bool:
	"""A manager signed in, or a live unlock token this user took for this profile."""
	from ffl_core.price_approval import is_approver

	if is_approver():
		return True
	if not token:
		return False
	held = frappe.cache.get_value(_TOKEN_KEY + token)
	return bool(held and held.get("user") == frappe.session.user and held.get("pos_profile") == pos_profile)


@frappe.whitelist()
def get(pos_profile: str, token: str | None = None) -> dict:
	"""The register's quick access tabs, each tile priced and stocked for this profile.

	Args:
	    pos_profile: The register's POS Profile.
	    token: An unlock token from :func:`unlock`, when the caller holds one.

	Returns:
	    {"tabs": [{"name", "items": [{"item_code", "item_name", "uom", "rate", "is_firearm",
	    "actual_qty" (None: not a stock item), "color"}]}], "can_edit": bool,
	    "approvers": [{"user", "full_name", "has_pin", "pin_off"}] when the caller cannot edit}.
	"""
	from ffl_core.price_approval import approvers

	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	tabs = stored_tabs(profile)
	every = [c for t in tabs for c in t["items"]]
	by_code = {t["item_code"]: t for t in tiles(profile, every)}
	editable = can_edit(profile.name, token)
	return {"tabs": [{"name": t["name"], "items": [by_code[c] for c in t["items"] if c in by_code]} for t in tabs],
		"can_edit": editable, "approvers": [] if editable else approvers()}


@frappe.whitelist(methods=["POST"])
def unlock(pos_profile: str, approver: str, pin: str | None = None, password: str | None = None) -> dict:
	"""A manager lets the signed-in person change this profile's quick access, with their counter PIN
	(or password) — staff_switch's checks and lockouts, as a price approval.

	Args:
	    pos_profile: The register's POS Profile.
	    approver: The manager's user id (from :func:`get`'s approvers).
	    pin: The manager's counter PIN.
	    password: Or their password.

	Returns:
	    {"token", "expires_in": seconds}.
	"""
	from ffl_core.price_approval import _check_approver

	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	_check_approver(approver, pin, password)
	token = frappe.generate_hash(length=32)
	frappe.cache.set_value(_TOKEN_KEY + token, {"user": frappe.session.user, "pos_profile": profile.name,
		"approver": approver}, expires_in_sec=TOKEN_TTL)
	return {"token": token, "expires_in": TOKEN_TTL}


def clean_tabs(tabs, pos_profile: str | None = None) -> list[dict]:
	"""*tabs* as they may be stored: named (trimmed, ≤ NAME_LEN, unique), at most MAX_TABS, each
	with at most MAX_TILES distinct sellable items. Refuses what a person must fix; drops an item
	that cannot be sold (the screen offers none)."""
	tabs = frappe.parse_json(tabs) if isinstance(tabs, str) else tabs
	if not isinstance(tabs, list):
		frappe.throw(_("Quick access tabs are a list."))
	if len(tabs) > MAX_TABS:
		frappe.throw(_("At most {0} tabs.").format(MAX_TABS))
	seen, out = set(), []
	for t in tabs:
		if not isinstance(t, dict):
			frappe.throw(_("Quick access tabs are a list."))
		name = " ".join(str(t.get("name") or "").split())[:NAME_LEN]
		if not name:
			frappe.throw(_("Every tab needs a name."))
		if name.lower() in seen:
			frappe.throw(_("Two tabs are named {0}.").format(frappe.bold(name)))
		seen.add(name.lower())
		codes = [str(c) for c in dict.fromkeys(t.get("items") or []) if c]
		if len(codes) > MAX_TILES:
			frappe.throw(_("At most {0} items on a tab.").format(MAX_TILES))
		ok = _sellable(codes, pos_profile)
		out.append({"name": name, "items": [c for c in codes if c in ok]})
	return out


@frappe.whitelist(methods=["POST"])
def save(pos_profile: str, tabs, token: str | None = None) -> dict:
	"""Store this profile's quick access tabs (every register of the store shows them).

	Args:
	    pos_profile: The register's POS Profile.
	    tabs: [{"name", "items": [item_code]}], in order.
	    token: An unlock token from :func:`unlock`; a signed-in manager needs none.

	Returns:
	    The tabs as :func:`get` gives them.
	"""
	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	if not can_edit(profile.name, token):
		frappe.throw(_("A manager unlocks quick access with their PIN."), frappe.PermissionError)
	frappe.db.set_value("POS Profile", profile.name, FIELD, frappe.as_json(clean_tabs(tabs, profile.name), indent=None))
	return get(profile.name, token)


@frappe.whitelist()
def search(pos_profile: str, txt: str = "") -> list[dict]:
	"""Items to add to a tab: sales items by code or name (20 at most), membership plan and fee items
	marked ``blocked``.

	Args:
	    pos_profile: The register's POS Profile.
	    txt: Part of the item code or name.

	Returns:
	    [{"item_code", "item_name", "rate", "is_firearm", "color", "blocked"}].
	"""
	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	txt = (txt or "").strip()
	like = f"%{txt}%"
	rows = frappe.get_all("Item", filters=_item_filters(profile.name),
		or_filters=[["name", "like", like], ["item_name", "like", like]] if txt else None,
		fields=["name", "item_name", "item_group", "is_firearm"], order_by="item_name asc", limit=20)
	blocked = blocked_items()
	priced = {t["item_code"]: t for t in tiles(profile, [r.name for r in rows])}
	return [{"item_code": r.name, "item_name": r.item_name or r.name,
		"rate": priced[r.name]["rate"] if r.name in priced else None, "is_firearm": cint(r.is_firearm),
		"color": color_of(r.item_group, r.is_firearm), "blocked": r.name in blocked} for r in rows]


@frappe.whitelist()
def get_tiles(pos_profile: str, item_codes) -> list[dict]:
	"""Items as tiles for this profile (what a tab shows); one that cannot be sold is left out.

	Args:
	    pos_profile: The register's POS Profile.
	    item_codes: Item codes, a list or JSON.

	Returns:
	    Tiles as :func:`get` gives them, in the order asked.
	"""
	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	codes = frappe.parse_json(item_codes) if isinstance(item_codes, str) else item_codes
	if not isinstance(codes, list) or len(codes) > MAX_TILES:
		frappe.throw(_("At most {0} items.").format(MAX_TILES))
	return tiles(profile, [str(c) for c in codes])


@frappe.whitelist()
def top_sellers(pos_profile: str, limit: int = 24) -> list[dict]:
	"""The items this profile's register sold most in the last 30 days (by quantity), as tiles.

	Args:
	    pos_profile: The register's POS Profile.
	    limit: How many (at most MAX_TILES).

	Returns:
	    Tiles as :func:`get` gives them, best seller first.
	"""
	frappe.only_for(COUNTER_ROLES)
	profile = _profile(pos_profile)
	limit = max(1, min(cint(limit) or 24, MAX_TILES))
	codes = frappe.db.sql("""
		select i.item_code from `tabPOS Invoice Item` i
		join `tabPOS Invoice` p on p.name = i.parent
		where p.docstatus = 1 and p.is_return = 0 and p.pos_profile = %(profile)s
			and p.posting_date >= %(since)s and i.qty > 0 and i.rate >= 0
		group by i.item_code order by sum(i.qty) desc, i.item_code limit %(n)s
	""", {"profile": profile.name, "since": add_days(nowdate(), -TOP_SELLER_DAYS), "n": TOP_SELLER_SCAN}, pluck=True)
	ok = _sellable(codes, profile.name)
	codes = [c for c in codes if c in ok][:limit]
	return tiles(profile, codes)


@frappe.whitelist()
def get_items(start, page_length, price_list, item_group, pos_profile, search_term=""):
	"""ERPNext's register item list and search (``point_of_sale.get_items``), less the membership plan
	and fee items, which the register refuses at checkout.

	Args:
	    start: Offset.
	    page_length: Page size.
	    price_list: The price list to price from.
	    item_group: The Item Group to list.
	    pos_profile: The register's POS Profile.
	    search_term: Code, name, serial or barcode.

	Returns:
	    ERPNext's answer: {"items": [...]} (a search may answer with more keys).
	"""
	from erpnext.selling.page.point_of_sale import point_of_sale

	result = point_of_sale.get_items(start, page_length, price_list, item_group, pos_profile, search_term)
	blocked = blocked_items()
	if blocked and isinstance(result, dict) and isinstance(result.get("items"), list):
		# lazy: a page can come back short by the plan items it held; the register asks for 40.
		result["items"] = [i for i in result["items"] if i.get("item_code") not in blocked]
	return result
