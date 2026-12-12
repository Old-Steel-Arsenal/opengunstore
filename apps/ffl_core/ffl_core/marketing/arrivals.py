"""Featured products: the products of the website a featured-products campaign can show, and the record
of when each was last featured.

**What can be featured** (:func:`browse`). Whatever the website says a featured-products email could
show: published, not sold out, not a drop-ship listing unless staff ask for those too (its
``digest-search`` route, newest first, searchable by name or SKU), each as the website's card says it may be shown (:func:`fetch_cards`).
Any of them can be featured, as often as staff like.

**The record** (Marketing New Arrival, one row per website product). A row is written for every product
the website shows here or reports as listed (``product.listed``, :func:`listed`), with the website's last
answer about it (:func:`remember`), for the page and the campaign's checks to name it by. ``Sent`` and
``campaign``/``closed_at`` say when it was last featured (:func:`close`); a row from before featured
products could be searched may say ``Dropped`` or ``Cleared``, which means only that it was not.

**The cards** (:func:`fetch_cards`). What a product looks like in a mail (name, page, picture, the
price as it may be shown) and whether it can still be featured is the website's answer and nobody
else's: the POS prints no price of its own. An answer is taken whole or not at all
(:class:`WebsiteError`): a card missing, or missing a part, is no answer.
"""
from __future__ import annotations

import json
import re

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing.contacts import plain_text
from ffl_core.marketing.tags import SLUG
from ffl_core.marketing.track import is_web_url

ARRIVAL = "Marketing New Arrival"
KEY = "new-arrivals"   # the automatic email's key in Marketing Settings, and its template
WAITING, SENT, DROPPED, CLEARED = "Waiting", "Sent", "Dropped", "Cleared"
SITE = "retail"
ROUTE, SEARCH, NAMESPACE = "digest-cards", "digest-search", "ffl-core/v1"
MAX_IDS = 50   # products per call, the website's limit
QUERY_CAP = 100
LISTABLE = "listable"
STATES = (LISTABLE, "out_of_stock", "unpublished", "dropship", "missing")
COUPON_ERRORS = ("coupon_not_found", "coupon_expired")
NAME_CAP, LABEL_CAP = 200, 140
_COUPON_CODE = re.compile(r'"code"\s*:\s*"(%s)"' % "|".join(COUPON_ERRORS))
FIELDS = ("name", "web_product_id", "sku", "status", "listed_at", "state", "title", "price_label", "sort_price", "url",
	"image", "hubs", "checked_at", "campaign", "closed_at")


class WebsiteError(Exception):
	"""The website did not answer, or not with everything that was asked. *status* is its HTTP status
	when it answered with an error, *route* the route asked (a 404 from :data:`SEARCH`: its plugin is
	older than the route)."""

	def __init__(self, message: str, status: int | None = None, route: str = ""):
		super().__init__(message)
		self.status, self.route = status, route


class CouponError(Exception):
	"""The website knows no such coupon, or it has expired; ``code`` is one of :data:`COUPON_ERRORS`."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


# ── the record ────────────────────────────────────────────────────────────────────────────────────────


def _row(product_id: str, values: dict) -> bool:
	"""Write *values* on *product_id*'s row, making it (``Waiting``, listed now unless *values* say
	when) when there is none; True when it was made."""
	if frappe.db.exists(ARRIVAL, product_id):
		frappe.db.set_value(ARRIVAL, product_id, values, update_modified=False)
		return False
	doc = frappe.get_doc({"doctype": ARRIVAL, "web_product_id": product_id, "status": WAITING,
		"listed_at": now_datetime(), **values})
	frappe.db.savepoint("mkt_arrival")
	try:
		doc.insert(ignore_permissions=True)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):   # made at the same moment elsewhere
		frappe.db.rollback(save_point="mkt_arrival")
		frappe.clear_last_message()
		frappe.db.set_value(ARRIVAL, product_id, values, update_modified=False)
		return False
	return True


def listed(product_id: str, *, sku: str = "", when, event: str = "") -> bool:
	"""The website listed *product_id* at *when* (its event *event*); True when it had no row before.
	The same listing reported again (the website sends an event until it is acknowledged), or an older
	one, changes nothing; a newer one moves ``listed_at``. Whether it was featured stays as it was."""
	when = get_datetime(when)
	row = frappe.db.get_value(ARRIVAL, product_id, ["listed_at", "event_id", "sku"], as_dict=True)
	if row and ((event and event == row.event_id) or when <= get_datetime(row.listed_at)):
		return False
	return _row(product_id, {"listed_at": when, "event_id": event or None, "sku": sku or (row.sku if row else None)})


def remember(cards: list[dict]) -> None:
	"""Keep the website's answer about each listable card of *cards* on its product's row."""
	now = now_datetime()
	for card in cards:
		if card["state"] == LISTABLE:
			_row(str(card["id"]), {"state": LISTABLE, "checked_at": now, "title": card["name"],
				"price_label": card["price_label"], "sort_price": "" if card["sort_price"] is None else str(card["sort_price"]),
				"url": card["url"], "image": card["image"], "hubs": json.dumps(card["hubs"]), **({"sku": card["sku"]} if card["sku"] else {})})


def close(product_ids, campaign: str) -> None:
	"""The products *product_ids* were featured by *campaign*, now."""
	names = [str(pid) for pid in product_ids]
	if names:
		frappe.db.set_value(ARRIVAL, {"name": ("in", names)}, {"status": SENT, "campaign": campaign,
			"closed_at": now_datetime()})


def featured(product_ids) -> dict[int, dict]:
	"""{product id: {at, campaign}} of those of *product_ids* that a campaign featured, the last one."""
	names = [str(pid) for pid in product_ids]
	rows = frappe.get_all(ARRIVAL, filters={"name": ("in", names), "status": SENT},
		fields=["web_product_id", "campaign", "closed_at"]) if names else []
	return {int(row.web_product_id): {"at": row.closed_at, "campaign": row.campaign} for row in rows}


def on_file(product_ids) -> list[dict]:
	"""The website's last answer about each of *product_ids* that has one, as cards, in that order."""
	names = [str(pid) for pid in product_ids]
	rows = {row.name: row for row in frappe.get_all(ARRIVAL, filters={"name": ("in", names)}, fields=list(FIELDS))} if names else {}
	return [card_of(rows[name]) for name in names if name in rows]


# ── the website ───────────────────────────────────────────────────────────────────────────────────────


def browse(query: str = "", page: int = 1, coupon: str = "", dropship: bool = False) -> dict:
	"""The products the website says a featured-products email could show, newest first: page *page*
	of them, only those *query* finds when there is one (name or SKU), drop-ship listings too when
	*dropship*. Returns ``{"cards": [...],
	"more": bool, "coupon": ...}``: the listable cards, kept on file (:func:`remember`), whether there
	is a next page, and *coupon* as the website knows it (:func:`fetch_cards`). Raises
	:class:`WebsiteError` or :class:`CouponError`."""
	answer = _ask(SEARCH, {"q": plain_text(query, QUERY_CAP), "page": int(page), **({"dropship": 1} if dropship else {})})
	try:
		ids, more = list(answer["ids"]), answer["more"]
		if type(more) is not bool or any(type(pid) is not int or pid <= 0 for pid in ids):
			raise ValueError("ids")
	except (KeyError, TypeError, ValueError) as error:
		raise WebsiteError(f"incomplete answer: {type(error).__name__}") from error
	found = fetch_cards(ids, coupon, dropship) if ids else {"cards": {}, "coupon": None}
	cards = [found["cards"][pid] for pid in dict.fromkeys(ids) if found["cards"][pid]["state"] == LISTABLE]
	remember(cards)
	return {"cards": cards, "more": more, "coupon": found["coupon"]}


# ── the website's cards ───────────────────────────────────────────────────────────────────────────────


def by_price(cards: list[dict]) -> list[dict]:
	"""*cards* cheapest first, as the website's own new-arrivals mail orders them: by the price each
	is advertised at, those with no price to show last, ties by product id."""
	return sorted(cards, key=lambda card: (card["sort_price"] is None, card["sort_price"] or 0, card["id"]))


def card_of(row) -> dict:
	"""The website's last answer about *row* (kept by :func:`remember`), as a card."""
	try:
		hubs = json.loads(row.hubs) if row.hubs else []
	except ValueError:
		hubs = []
	return {"id": int(row.web_product_id), "state": row.state or "", "name": row.title or "", "url": row.url or "",
		"image": row.image or "", "price_label": row.price_label or "",
		"sort_price": flt(row.sort_price) if row.sort_price not in (None, "") else None,
		"sku": row.sku or "", "hubs": hubs}


# lazy: the website client's own timeout and retries (up to 30 s a try); upgrade path: a shorter one here.
def fetch_cards(ids: list[int], coupon: str = "", dropship: bool = False) -> dict:
	"""The website's cards for the products *ids*, and *coupon* as the website knows it. With
	*dropship* a drop-ship listing that is otherwise for sale is ``listable``.

	Returns ``{"shop_url", "cards": {id: card}, "coupon": {...} or None}``. A card is ``{"id",
	"state"}`` plus, when its state is ``listable``, ``name``, ``url``, ``image``, ``price_label``
	(what the website may show as its price), ``sort_price`` (None: no price to show), ``sku`` and
	``hubs`` (the model pages it belongs to, ``[{"slug", "label"}]``). The coupon is ``{"code",
	"label", "minimum", "expires_at", "excluded_ids"}``.

	Raises :class:`CouponError` when the website refuses *coupon*, and :class:`WebsiteError` when it
	cannot be asked, answers with an error, or its answer is not whole: every id asked for must come
	back once, every listable card with every part, and the coupon when one was asked about. Without
	*ids* nothing is asked (the coupon neither: the website answers about products)."""
	ids = list(dict.fromkeys(int(i) for i in ids))
	coupon = (coupon or "").strip()
	out = {"shop_url": "", "cards": {}, "coupon": None}
	excluded: list[int] = []
	for start in range(0, len(ids), MAX_IDS):
		chunk = ids[start:start + MAX_IDS]
		answer = _ask(ROUTE, {"ids": ",".join(str(i) for i in chunk), **({"coupon": coupon} if coupon else {}),
			**({"dropship": 1} if dropship else {})})
		try:
			out["shop_url"] = _web(answer["shop_url"])
			found = {card["id"]: _card(card) for card in answer["cards"]}
			if sorted(found) != sorted(chunk) or len(answer["cards"]) != len(chunk):
				raise ValueError("cards")
			out["cards"].update(found)
			if coupon:
				out["coupon"] = _coupon(answer["coupon"])
				excluded += out["coupon"]["excluded_ids"]
		except (KeyError, TypeError, ValueError) as error:
			raise WebsiteError(f"incomplete answer: {type(error).__name__}") from error
	if out["coupon"]:
		out["coupon"]["excluded_ids"] = sorted(set(excluded))
	return out


def _ask(route: str, params: dict):
	"""One call of the website's *route*."""
	try:
		from ffl_woo_sync.woocommerce.client import WooCommerceClient, WooCommerceError
	except ImportError as error:
		raise WebsiteError("no website") from error
	try:
		return WooCommerceClient.from_settings(SITE).get(route, namespace=NAMESPACE, params=params)
	except WooCommerceError as error:
		refused = _COUPON_CODE.search(str(error)) if error.status_code == 400 else None
		if refused:
			raise CouponError(refused.group(1)) from error
		raise WebsiteError(f"HTTP {error.status_code}", error.status_code, route) from error
	except Exception as error:   # no connection, a timeout, settings that cannot be read
		raise WebsiteError(type(error).__name__) from error


def _web(value) -> str:
	if not is_web_url(value):
		raise ValueError("url")
	return value


def _text(value, cap: int) -> str:
	text = plain_text(value, cap) if isinstance(value, str) else ""
	if not text:
		raise ValueError("text")
	return text


def _card(raw: dict) -> dict:
	"""One card of the website's answer, checked (module docstring); ValueError and friends when it is not whole."""
	if type(raw["id"]) is not int or raw["state"] not in STATES:
		raise ValueError("card")
	if raw["state"] != LISTABLE:
		return {"id": raw["id"], "state": raw["state"]}
	price = raw["sort_price"]
	if price is not None and (isinstance(price, bool) or not isinstance(price, (int, float)) or price < 0):
		raise ValueError("price")
	hubs = []
	for hub in raw["hubs"]:
		if not SLUG.match(hub["slug"]):
			raise ValueError("hub")
		hubs.append({"slug": hub["slug"], "label": _text(hub["label"], LABEL_CAP)})
	return {"id": raw["id"], "state": LISTABLE, "name": _text(raw["name"], NAME_CAP), "url": _web(raw["url"]),
		"image": _web(raw["image"]), "price_label": _text(raw["price_label"], LABEL_CAP),
		"sort_price": None if price is None else flt(price), "sku": plain_text(raw.get("sku") or "", LABEL_CAP), "hubs": hubs}


def _coupon(raw: dict) -> dict:
	expires = raw["expires_at"]
	if expires is not None and not get_datetime(_text(expires, 40)):
		raise ValueError("expires")
	if any(type(i) is not int for i in raw["excluded_ids"]):
		raise ValueError("excluded")
	return {"code": _text(raw["code"], 60), "label": _text(raw["label"], 60), "minimum": f"{flt(raw['minimum']):.2f}",
		"expires_at": expires, "excluded_ids": list(raw["excluded_ids"])}
