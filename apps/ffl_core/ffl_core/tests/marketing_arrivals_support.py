"""Test support for Featured products: the website's search and cards routes as a stand-in (the only
double: the HTTP call to the store's website, replaced the way every website call is in these suites,
at ``WooCommerceClient.from_settings``), the email's mode, and a listing event as the website sends it."""
from __future__ import annotations

import random
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import SETTINGS, arrivals, automations, events
from ffl_core.tests.marketing_campaign_support import CampaignTestCase

SHOP = "https://shop.example.com"
LONG_AGO = now_datetime() - timedelta(days=30)
_ids = [random.randint(10**6, 9 * 10**6) * 100]


def product_id() -> int:
	"""A website product id no other test uses."""
	_ids[0] += 1
	return _ids[0]


class Website:
	"""The store's website as the POS sees it: products (newest last put on it), coupons, and the answers
	of the storefront plugin's ``GET ffl-core/v1/digest-search`` and ``GET ffl-core/v1/digest-cards``."""

	PER_PAGE = 24

	def __init__(self):
		self.products: dict[int, dict] = {}
		self.coupons: dict[str, dict] = {}
		self.calls: list[dict] = []
		self.fail: Exception | None = None      # raised by every call
		self.tamper = None                      # a function that changes an answer before it is returned

	def product(self, pid: int | None = None, *, name: str | None = None, price: float | None = 500.0,
			price_label: str | None = None, state: str = arrivals.LISTABLE, hubs: tuple = (), sku: str = "") -> int:
		"""Put a product on the website (or change one); its id."""
		pid = pid or product_id()
		self.products[pid] = {"state": state, "name": name or f"Example Rifle {pid}", "price": price,
			"price_label": price_label, "hubs": list(hubs), "sku": sku}
		return pid

	def coupon(self, code: str, *, label: str = "$20 off", minimum: str = "0.00", expires_at: str | None = None,
			excluded: tuple = (), expired: bool = False) -> None:
		self.coupons[code.upper()] = {"label": label, "minimum": minimum, "expires_at": expires_at,
			"excluded": list(excluded), "expired": expired}

	def card(self, pid: int, dropship: bool = False) -> dict:
		product = self.products.get(pid)
		if not product:
			return {"id": pid, "state": "missing"}
		if product["state"] != arrivals.LISTABLE and not (dropship and product["state"] == "dropship"):
			return {"id": pid, "state": product["state"]}
		price = product["price"]
		return {"id": pid, "state": arrivals.LISTABLE, "name": product["name"], "url": f"{SHOP}/product/p{pid}/",
			"image": f"{SHOP}/wp-content/uploads/p{pid}.jpg",
			"price_label": product["price_label"] or ("Call for price" if price is None else f"${price:,.2f}"),
			"sort_price": price, "sku": product["sku"],
			"hubs": [{"slug": slug, "label": label} for slug, label in product["hubs"]]}

	def get(self, path: str, *, namespace: str | None = None, params: dict | None = None):
		from ffl_woo_sync.woocommerce.client import WooCommerceError

		self.calls.append({"path": path, "namespace": namespace, **(params or {})})
		if self.fail:
			raise self.fail
		if path == arrivals.SEARCH:
			return self.search(params.get("q") or "", params["page"], bool(params.get("dropship")))
		ids = list(dict.fromkeys(int(part) for part in params["ids"].split(",")))
		coupon = None
		if params.get("coupon"):
			known = self.coupons.get(params["coupon"].upper())
			if not known or known["expired"]:
				code = "coupon_expired" if known else "coupon_not_found"
				raise WooCommerceError(f'GET {path} → 400: {{"code":"{code}","message":"No.","data":{{"status":400}}}}',
					status_code=400)
			coupon = {"code": params["coupon"].upper(), "label": known["label"], "minimum": known["minimum"],
				"expires_at": known["expires_at"],
				"excluded_ids": [pid for pid in ids if pid in known["excluded"] and self.card(pid)["state"] == arrivals.LISTABLE]}
		answer = {"shop_url": f"{SHOP}/shop/", "cards": [self.card(pid, bool(params.get("dropship"))) for pid in ids], "coupon": coupon}
		return self.tamper(answer) if self.tamper else answer


	def search(self, q: str, page: int, dropship: bool = False) -> dict:
		"""What the search route answers: the listable products (not sold out, not drop-ship unless
		*dropship*, published), newest first, those whose name or SKU has *q* when there is one."""
		found = [pid for pid, product in reversed(self.products.items())
			if (product["state"] == arrivals.LISTABLE or (dropship and product["state"] == "dropship")) and (q.lower() in product["name"].lower() or (q and q.lower() in product["sku"].lower()))]
		start = (page - 1) * self.PER_PAGE
		answer = {"ids": found[start:start + self.PER_PAGE], "more": len(found) > start + self.PER_PAGE}
		return self.tamper(answer) if self.tamper else answer


def listing(pid: int, *, at=None, sku: str | None = None, event_id: str | None = None) -> dict:
	"""A ``product.listed`` event as the website sends it."""
	when = at or now_datetime()
	return {"id": event_id or frappe.generate_hash(length=12), "type": "product.listed",
		"occurred_at": frappe.utils.get_datetime(when).strftime("%Y-%m-%d %H:%M:%S"),
		"data": {"product_id": pid, **({"sku": sku} if sku else {})}}


def set_mode(mode: str, since=LONG_AGO) -> None:
	"""The New arrivals email in *mode*, last switched at *since* (the settings row, written as the
	settings form's save leaves it)."""
	frappe.db.delete(automations.ROW, {"parent": SETTINGS, "key": arrivals.KEY})
	frappe.get_doc({"doctype": automations.ROW, "parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "automations",
		"idx": 99, "key": arrivals.KEY, "mode": mode, "since": since}).db_insert()


def factory_template() -> None:
	"""The New arrivals template as a new site has it, whatever this site's copy was edited into (saved
	through the template's own checks)."""
	from ffl_core.marketing import arrivals_campaign

	default, sample = arrivals_campaign.automation.default, frappe.as_json(arrivals_campaign.automation.sample)
	if not frappe.db.exists("Marketing Template", arrivals.KEY):
		automations.seed_templates()
	doc = frappe.get_doc("Marketing Template", arrivals.KEY)
	doc.update({"subject": default.subject, "preheader": default.preheader, "body": default.body, "sample": sample})
	doc.save()


def subscribers(count: int = 1, status: str = "Subscribed", tag: str = "new-arrivals", **names) -> list[str]:
	"""*count* new contacts in *status* on the new-arrivals list, in address order."""
	from ffl_core.tests.marketing_campaign_support import audience

	return audience(tag, count, status, **names)


def subject_of(message: str) -> str:
	import email as email_lib
	from email.header import decode_header, make_header

	return str(make_header(decode_header(email_lib.message_from_string(message)["Subject"])))


def mails_of(email: str, campaign: str) -> list[str]:
	"""The HTML of every mail queued for *email* under *campaign*."""
	from ffl_core.tests.marketing_mail_support import html_of, queue_rows

	return [html_of(row.message) for row in queue_rows(email) if f"utm_campaign={campaign}" in html_of(row.message)]


def featured_ids() -> list[int]:
	"""The products a campaign featured, by website id."""
	return sorted(int(name) for name in frappe.get_all(arrivals.ARRIVAL, filters={"status": arrivals.SENT}, pluck="name"))


def status_of_arrival(pid: int) -> str | None:
	return frappe.db.get_value(arrivals.ARRIVAL, str(pid), "status")


class ArrivalsTestCase(CampaignTestCase):
	"""Marketing on, mail and feedback connected, the Featured products email Live since long ago, and a
	website (``self.site``) that answers."""

	def setUp(self):
		super().setUp()
		set_mode(automations.LIVE)
		# Whatever this site itself holds is out of the way (and back when the test is rolled back): its
		# own record of products, and its own contacts on the new-arrivals list.
		frappe.db.delete(arrivals.ARRIVAL)
		frappe.db.delete("Tag Link", {"document_type": "Marketing Contact", "tag": "new-arrivals"})
		self.site = Website()
		answering = patch("ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings", return_value=self.site)
		answering.start()
		self.addCleanup(answering.stop)
		factory_template()

	def list_product(self, at=None, **product) -> int:
		"""A product on the website (the newest), reported as listed (now, or *at*); its id."""
		pid = self.site.product(**product)
		self.assertEqual(events.receive([listing(pid, at=at)])["rejected"], [])
		return pid

	@contextmanager
	def website_down(self, error: Exception | None = None):
		import requests

		self.site.fail = error or requests.ConnectionError("no route to host")
		try:
			yield
		finally:
			self.site.fail = None
