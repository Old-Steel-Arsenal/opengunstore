"""Back in stock: tell the people waiting on a website product (Marketing Request, ``Back in stock``)
that the same product is for sale again.

Who gets one (each rule keeps someone from mail, none adds anyone):

* an ``Open`` request that names the website product (``web_product_id``); one that names it only by
  URL, SKU or name is never notified;
* that same website product is for sale now, as this POS publishes it
  (``ffl_woo_sync.woocommerce.mapping.web_product_in_stock``: the quantity it pushes, drop-ship stock
  included, above 0; listed, not delisted, priced);
* the contact is ``Subscribed`` (``marketing`` mail): a ``Not Subscribed`` contact's request stays Open
  and is not looked at;
* :data:`BATCH` per run, oldest request first; once per request, ever (``bis:<request>``). A live
  mail makes the request ``Notified``; a dry run leaves it Open. A request with no page to link to
  (no URL of its own, and no store address to build one from) is logged as skipped and not tried again.

The mail names the product and links to its page; it shows no price (whether a price may be shown is
the website's call).
"""
from __future__ import annotations

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import CONTACT, EVENT, REQUEST, automations, mailer, templating
from ffl_core.marketing.contacts import SENT, SKIPPED, SUBSCRIBED, event_detail, log_event
from ffl_core.marketing.requests import BACK_IN_STOCK, NOTIFIED, OPEN
from ffl_core.marketing.track import is_web_url

KEY = "back-in-stock"
SITE = "retail"
BATCH = 50   # mails per run, oldest request first

automation = automations.register(automations.Automation(
	key=KEY, label="Back in stock", template="back-in-stock", category=mailer.MARKETING,
	default=templating.Stored(
		subject="Back in stock: {{ product_name }}",
		preheader="The {{ product_name }} you asked about is available again.",
		body=(
			'<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }},</p>\n'
			'<p style="margin:0 0 16px 0;">You asked us to let you know when the <strong>{{ product_name }}</strong> '
			'was available again. It is back in stock now.</p>\n'
			'<p style="margin:0 0 24px 0;"><a href="{{ track(product_url) }}" style="display:inline-block;padding:10px 20px;'
			'background-color:#111111;color:#ffffff;text-decoration:none;font-weight:bold;border-radius:4px;">See it</a></p>\n'
			'<p style="margin:0;">Quantities are limited, so it may not wait long.</p>'
		)),
	sample={"product_name": "Example Rifle", "product_url": "https://example.com/product/example-rifle/"},
))


def due() -> dict:
	"""Scheduler (every 15 minutes): notify the Open requests whose product is for sale again (module
	docstring). Returns ``automations.run``'s counts, or ``{}`` when nothing was looked at."""
	current = automations.active_mode(KEY)
	if current == automations.OFF:
		return {}
	dry = current == automations.DRY_RUN
	request, contact = frappe.qb.DocType(REQUEST), frappe.qb.DocType(CONTACT)
	rows = (frappe.qb.from_(request).join(contact).on(contact.name == request.contact)
		.select(request.name, request.web_product_id)
		.where((request.kind == BACK_IN_STOCK) & (request.status == OPEN) & (contact.status == SUBSCRIBED)
			& request.web_product_id.isnotnull() & (request.web_product_id != ""))
		.orderby(request.requested_at).orderby(request.creation)).run(as_dict=True)
	in_stock: dict[str, bool] = {}
	picked = []
	for row in rows:
		if automations.done(dedupe(row.name), dry=dry):
			continue
		if row.web_product_id not in in_stock:
			in_stock[row.web_product_id] = product_in_stock(row.web_product_id)
		if in_stock[row.web_product_id]:
			picked.append(row.name)
			if len(picked) >= BATCH:
				break
	return automations.run(picked, notify, title="Back in stock notice failed")


def dedupe(request: str) -> str:
	return f"bis:{request}"


def product_in_stock(web_product_id: str) -> bool:
	"""The website product is for sale as this POS publishes it (False without the website sync)."""
	try:
		from ffl_woo_sync.woocommerce.mapping import web_product_in_stock
	except ImportError:
		return False
	return web_product_in_stock(web_product_id, SITE)


def product_url(row) -> str:
	"""The product's page: the request's URL, else the store's ``/?p=<id>`` (WordPress sends it on to
	the page); "" when neither is known."""
	if is_web_url(row.url or ""):
		return row.url
	store = (frappe.db.get_single_value("WooCommerce Settings", "store_url") or "").strip().rstrip("/") \
		if frappe.db.exists("DocType", "WooCommerce Settings") else ""
	url = f"{store}/?p={row.web_product_id}" if store and str(row.web_product_id).isdigit() else ""
	return url if is_web_url(url) else ""


def notify(name: str) -> str:
	"""The notice for one request, if it should go (module docstring): ``automations.deliver``'s answer,
	or why not (``not_open``, ``not_in_stock``, ``no_link``). The request's row is locked while it is
	read, so closing it meanwhile either lands first and is seen here, or waits."""
	row = frappe.db.get_value(REQUEST, name, ["name", "contact", "kind", "status", "label", "item", "web_product_id",
		"url"], as_dict=True, for_update=True)
	if not row or row.kind != BACK_IN_STOCK or row.status != OPEN or not row.web_product_id:
		return "not_open"
	if not product_in_stock(row.web_product_id):
		return "not_in_stock"
	url = product_url(row)
	if not url:
		# On the log, so the next run looks past this request instead of trying it first every time.
		dry = automations.active_mode(KEY) == automations.DRY_RUN
		campaign = f"{automations.DRY}{dedupe(row.name)}" if dry else dedupe(row.name)
		log_event(row.contact, SKIPPED, mail=KEY, campaign=campaign, dedupe_key=f"skipped:{campaign}:{row.contact}",
			detail=event_detail(reason="no_link"))
		return "no_link"
	name_ = row.label or (frappe.db.get_value("Item", row.item, "item_name") if row.item else "") or "product"
	key = dedupe(row.name)
	outcome = automations.deliver(KEY, row.contact, key, {"product_name": name_, "product_url": url})
	if outcome == automations.QUEUED or (outcome == automations.NOT_QUEUED
			and frappe.db.exists(EVENT, {"campaign": key, "kind": SENT})):
		frappe.db.set_value(REQUEST, row.name, {"status": NOTIFIED, "notified_at": now_datetime()})
	return outcome
