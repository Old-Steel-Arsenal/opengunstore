"""New arrivals: the products listed on the website that no new-arrivals campaign has announced yet.

The website reports every product it publishes (``product.listed``, ``events.product_listed``). Each
is one Marketing New Arrival, ``Waiting`` until a campaign announces it (``Sent``), a campaign goes out
while it is no longer for sale (``Dropped``), or staff clear the list (``Cleared``). A product the
website lists again later waits again; the same listing reported twice does not (:func:`listed`).

**What counts** (:func:`waiting`). Only a product listed at or after the moment the New arrivals email
was last switched in Marketing Settings › Automatic emails (``automations.since``), and only while that
email is in Dry run or Live. Whatever was listed before the switch, or while the email was Off, never
counts: the website was still announcing those itself, and nothing here can tell which of them it did.

**The cards** (:func:`fetch_cards`). What a product looks like in a mail (name, page, picture, the
price as it may be shown) and whether it can still be announced is the website's answer and nobody
else's: the POS prints no price of its own. An answer is taken whole or not at all
(:class:`WebsiteError`): a card missing, or missing a part, is no answer. The last answer is kept on
each row (:func:`check`) for the New arrivals page to show while the website cannot be asked.
"""
from __future__ import annotations

import json
import re

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing import automations
from ffl_core.marketing.contacts import plain_text
from ffl_core.marketing.tags import SLUG
from ffl_core.marketing.track import is_web_url

ARRIVAL = "Marketing New Arrival"
KEY = "new-arrivals"   # the automatic email's key in Marketing Settings, and its template
WAITING, SENT, DROPPED, CLEARED = "Waiting", "Sent", "Dropped", "Cleared"
SITE = "retail"
ROUTE, NAMESPACE = "digest-cards", "ffl-core/v1"
MAX_IDS = 50   # products per call, the website's limit
LISTABLE = "listable"
STATES = (LISTABLE, "out_of_stock", "unpublished", "dropship", "missing")
COUPON_ERRORS = ("coupon_not_found", "coupon_expired")
NAME_CAP, LABEL_CAP = 200, 140
_COUPON_CODE = re.compile(r'"code"\s*:\s*"(%s)"' % "|".join(COUPON_ERRORS))
FIELDS = ("name", "web_product_id", "sku", "status", "listed_at", "state", "title", "price_label", "sort_price", "url",
	"image", "hubs", "checked_at")


class WebsiteError(Exception):
	"""The website did not answer, or not with everything that was asked."""


class CouponError(Exception):
	"""The website knows no such coupon, or it has expired; ``code`` is one of :data:`COUPON_ERRORS`."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


# ── the list ──────────────────────────────────────────────────────────────────────────────────────────


def counts_from():
	"""The moment from which a listing counts, or None while the New arrivals email is Off (or marketing is)."""
	return automations.since(KEY) if automations.active_mode(KEY) != automations.OFF else None


def listed(product_id: str, *, sku: str = "", when, event: str = "") -> bool:
	"""The website listed *product_id* at *when* (its event *event*); True when the product waits now
	and did not before.

	* never seen: it waits from *when*;
	* this listing is already on file (the same event again, or one no newer than the row's): nothing.
	  The website sends an event again until it is acknowledged, days later if need be, and by then a
	  campaign may have announced the product;
	* waiting and counted (:func:`waiting`): it keeps its place;
	* anything else (announced, dropped, cleared, or waiting from before the switch) and listed again
	  since: it waits from *when*.
	"""
	when = get_datetime(when)
	row = frappe.db.get_value(ARRIVAL, product_id, ["name", "status", "listed_at", "event_id"], as_dict=True, for_update=True)
	if not row:
		doc = frappe.get_doc({"doctype": ARRIVAL, "web_product_id": product_id, "sku": sku or None, "status": WAITING,
			"listed_at": when, "event_id": event or None})
		frappe.db.savepoint("mkt_arrival")
		try:
			doc.insert(ignore_permissions=True)
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):   # the same event, twice at once
			frappe.db.rollback(save_point="mkt_arrival")
			frappe.clear_last_message()
			return False
		return True
	if (event and event == row.event_id) or when <= get_datetime(row.listed_at):
		return False
	since = counts_from()
	if row.status == WAITING and since and get_datetime(row.listed_at) >= since:
		frappe.db.set_value(ARRIVAL, row.name, "event_id", event or None, update_modified=False)
		return False
	frappe.db.set_value(ARRIVAL, row.name, {"status": WAITING, "listed_at": when, "event_id": event or None,
		"sku": sku or frappe.db.get_value(ARRIVAL, row.name, "sku"), "campaign": None, "closed_at": None,
		"state": None, "checked_at": None})
	return True


# lazy: every waiting product is read at once (a listing run is a few dozen); upgrade path: page it.
def waiting(*, for_update: bool = False) -> list[dict]:
	"""The products that wait and count (module docstring), first listed first, each with the website's
	last answer about it. *for_update* locks the rows until the transaction ends, so two sends cannot
	both take them."""
	since = counts_from()
	if not since:
		return []
	arrival = frappe.qb.DocType(ARRIVAL)
	query = (frappe.qb.from_(arrival).select(*FIELDS)
		.where((arrival.status == WAITING) & (arrival.listed_at >= since))
		.orderby(arrival.listed_at).orderby(arrival.creation).orderby(arrival.name))
	return (query.for_update() if for_update else query).run(as_dict=True)


def close(names: list[str], status: str, campaign: str | None = None) -> None:
	"""The rows *names* leave the list as *status* (``Sent`` and ``Dropped`` name the *campaign*)."""
	if names:
		frappe.db.set_value(ARRIVAL, {"name": ("in", list(names))}, {"status": status, "campaign": campaign,
			"closed_at": now_datetime()})


def clear() -> int:
	"""Take everything off the list (``Cleared``); how many. The products stay on the website, and one
	the website lists again later waits again."""
	names = [row.name for row in waiting(for_update=True)]
	close(names, CLEARED)
	return len(names)


# ── the website's cards ───────────────────────────────────────────────────────────────────────────────


def by_price(cards: list[dict]) -> list[dict]:
	"""*cards* cheapest first, as the website's own new-arrivals mail orders them: by the price each
	is advertised at, those with no price to show last, ties by product id."""
	return sorted(cards, key=lambda card: (card["sort_price"] is None, card["sort_price"] or 0, card["id"]))


def card_of(row) -> dict:
	"""The website's last answer about *row* (kept by :func:`check`), as a card."""
	try:
		hubs = json.loads(row.hubs) if row.hubs else []
	except ValueError:
		hubs = []
	return {"id": int(row.web_product_id), "state": row.state or "", "name": row.title or "", "url": row.url or "",
		"image": row.image or "", "price_label": row.price_label or "",
		"sort_price": flt(row.sort_price) if row.sort_price not in (None, "") else None,
		"sku": row.sku or "", "hubs": hubs}


def check(coupon: str = "") -> dict:
	"""Ask the website about every waiting product (:func:`fetch_cards`, with *coupon*) and keep its
	answer on the rows. Returns the answer; raises :class:`WebsiteError` or :class:`CouponError`, and
	then nothing is changed. A product that can no longer be announced keeps the name and price it was
	last seen with."""
	rows = waiting()
	answer = fetch_cards([int(row.web_product_id) for row in rows], coupon)
	now = now_datetime()
	for row in rows:
		card = answer["cards"][int(row.web_product_id)]
		values = {"state": card["state"], "checked_at": now}
		if card["state"] == LISTABLE:
			values.update(title=card["name"], price_label=card["price_label"],
				sort_price="" if card["sort_price"] is None else str(card["sort_price"]),
				url=card["url"], image=card["image"], hubs=json.dumps(card["hubs"]), sku=card["sku"] or row.sku)
		frappe.db.set_value(ARRIVAL, row.name, values, update_modified=False)
	return answer


# lazy: the website client's own timeout and retries (up to 30 s a try); upgrade path: a shorter one here.
def fetch_cards(ids: list[int], coupon: str = "") -> dict:
	"""The website's cards for the products *ids*, and *coupon* as the website knows it.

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
		answer = _ask(chunk, coupon)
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


def _ask(ids: list[int], coupon: str):
	"""One call of the website's cards route."""
	try:
		from ffl_woo_sync.woocommerce.client import WooCommerceClient, WooCommerceError
	except ImportError as error:
		raise WebsiteError("no website") from error
	params = {"ids": ",".join(str(i) for i in ids)}
	if coupon:
		params["coupon"] = coupon
	try:
		return WooCommerceClient.from_settings(SITE).get(ROUTE, namespace=NAMESPACE, params=params)
	except WooCommerceError as error:
		refused = _COUPON_CODE.search(str(error)) if error.status_code == 400 else None
		if refused:
			raise CouponError(refused.group(1)) from error
		raise WebsiteError(f"HTTP {error.status_code}") from error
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
