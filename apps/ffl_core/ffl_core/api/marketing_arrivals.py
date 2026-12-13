"""Featured products (formerly New arrivals): the website's products a campaign can feature, and the
campaign made from them.

``overview`` is the page: a page of what the website can show, newest first or as a search finds it.
``create_campaign`` makes a draft Marketing Campaign from the products picked; previewing and sending
it are the campaign endpoints (``api.marketing_campaigns``), where the send is refused unless the
website still shows every product as the draft does. Nothing here sends mail.
"""
from __future__ import annotations

import frappe
from frappe import _

from ffl_core.marketing import arrivals, arrivals_campaign, automations, campaigns, model_alerts, tags
from ffl_core.marketing.contacts import SUBSCRIBED
from ffl_core.roles import MARKETING_ROLES
from ffl_core.utils import commit

MAX_IDS = 200   # product ids one call may name


def _ids(value) -> list[int]:
	"""Product ids from a list or its JSON; refused unless every one is a positive whole number."""
	if isinstance(value, str):
		try:
			value = frappe.parse_json(value) if value.strip() else []
		except ValueError:
			value = None
	if not isinstance(value, list) or len(value) > MAX_IDS or any(type(pid) is not int or pid <= 0 for pid in value):
		frappe.throw(_("product_ids is a list of website product ids."))
	return list(dict.fromkeys(value))


def _product(card: dict, featured: dict, coupon: dict | None) -> dict:
	last = featured.get(card["id"])
	return {"id": card["id"], "name": card["name"], "price_label": card["price_label"], "image": card["image"],
		"url": card["url"], "models": [hub["label"] for hub in card["hubs"]],
		"featured_at": last["at"] if last else None, "featured_in": last["campaign"] if last else None,
		"no_coupon": bool(coupon and card["id"] in coupon["excluded_ids"])}


def _yes(value) -> bool:
	return value is True or value == 1 or str(value).lower() in ("1", "true")


def _page(value) -> int:
	try:
		page = 1 if value in (None, "") else int(value)
	except (TypeError, ValueError):
		page = 0
	if page < 1:
		frappe.throw(_("page is a whole number from 1."))
	return page


@frappe.whitelist(methods=["GET"])
def overview(query: str | None = None, page: int | str | None = None, coupon: str | None = None,
		dropship: bool | int | str | None = None) -> dict:
	"""The Featured products page: what the website can feature, as it shows each product right now.

	Asks the website for one page of its products that a featured-products email could show
	(published, not sold out, not a drop-ship listing unless asked), newest first, or those a search
	finds, and
	about the coupon when one is named. Changes nothing but the POS's copy of what the website
	answered, and sends nothing. While the email is Off (Marketing Settings › Automatic emails) the
	website is not asked and products is empty.

	Args:
	    query: Words of a product's name, or its SKU; empty for every product.
	    page: Which page of the results, from 1 (24 a page).
	    coupon: A coupon code of the website to feature in the email, or empty.
	    dropship: True to list drop-ship listings too (off by default).

	Returns:
	    {mode: Off, Dry run or Live; products: [{id, name, price_label, image, url, models,
	    featured_at, featured_in, no_coupon}, ...] where name and price_label are as the website
	    shows them (price_label is the store's MAP text when the price is hidden), models the names
	    of its model pages, featured_at / featured_in when and by which campaign it was last featured
	    (null when never), and no_coupon true when the coupon does not apply to it; more: whether
	    there is a next page; max: the most products one email shows; answered: false when the
	    website did not answer (website_error says why); coupon: {code, label, minimum, expires} as
	    the email would print it, or null; coupon_error: why the website refused the coupon, or null;
	    cannot_send: why a campaign could not be sent right now (marketing mail not set up, bounces
	    and complaints not connected, the email not Live), or null; can_create: whether
	    create_campaign may be called}.
	"""
	frappe.only_for(MARKETING_ROLES)
	mode, page = automations.active_mode(arrivals.KEY), _page(page)
	found = {"cards": [], "more": False, "coupon": None}
	website_error = coupon_error = None
	if mode != automations.OFF:
		try:
			try:
				found = arrivals.browse(query or "", page, coupon or "", _yes(dropship))
			except arrivals.CouponError as refused:
				coupon_error = arrivals_campaign.coupon_reason(refused.code, coupon)
				found = arrivals.browse(query or "", page, dropship=_yes(dropship))
		except arrivals.WebsiteError as error:
			website_error = arrivals_campaign.website_down(error)
	commit()   # the website's answer is kept, though this is a read (Frappe keeps nothing a GET writes)
	featured = arrivals.featured([card["id"] for card in found["cards"]])
	return {
		"mode": mode,
		"products": [_product(card, featured, found["coupon"]) for card in found["cards"]],
		"more": found["more"], "max": arrivals_campaign.MAX_LISTED,
		"answered": website_error is None, "website_error": website_error,
		"coupon": arrivals_campaign.coupon_of(found["coupon"]), "coupon_error": coupon_error,
		"cannot_send": campaigns.cannot_send() or arrivals_campaign.off_reason(mode),
		"can_create": mode != automations.OFF,
	}


@frappe.whitelist(methods=["GET"])
def recipients(product_ids: list | str | None = None) -> dict:
	"""Who a featured-products campaign of these products would mail if it were sent now.

	Counted from the website's last answer about the products (``overview`` asks); the website is
	not asked again.

	Args:
	    product_ids: The website product ids picked for the email (a list, or its JSON); empty for
	        none yet.

	Returns:
	    {recipients: everyone who would get one mail; list: the subscribed contacts tagged
	    new-arrivals; alert_version: how many of the recipients would get the model alert version
	    instead of the usual one; alert_only: how many of those are not on the list; models:
	    [{model_key, label, people}, ...] the models among the products that someone watches, by name;
	    defaults: {title, subject, headline} what ``create_campaign`` uses for each left empty}.
	"""
	frappe.only_for(MARKETING_ROLES)
	cards = arrivals.on_file(_ids(product_ids) if product_ids else [])
	on_list = set(tags.contacts_with(tags.NEW_ARRIVALS, statuses=(SUBSCRIBED,)))
	alerted = set(model_alerts.watchers(model_alerts.models_of(cards)))
	return {"recipients": len(on_list | alerted), "list": len(on_list), "alert_version": len(alerted),
		"alert_only": len(alerted - on_list), "models": model_alerts.watching(cards),
		"defaults": {"title": arrivals_campaign.default_title(),
			"subject": arrivals_campaign.default_subject(arrivals.by_price(cards)) if cards else "",
			"headline": arrivals_campaign.HEADLINE}}


@frappe.whitelist(methods=["POST"])
def create_campaign(product_ids: list | str, coupon: str | None = None, title: str | None = None,
		subject: str | None = None, headline: str | None = None, dropship: bool | int | str | None = None) -> dict:
	"""Make a draft Marketing Campaign that features these products. Sends nothing.

	The draft shows each product as the website shows it at this moment (name, picture, the price the
	website may show), cheapest first, goes to the subscribed contacts tagged new-arrivals, and can
	only be sent now, not scheduled. Sending it (``marketing_campaigns.campaign_send``) is refused when
	a product was sold, unpublished or changed since, or the website does not answer; a sent campaign
	records its products as featured (a product can be featured again later). Refused while the
	Featured products email is Off, when the website does not answer or refuses the coupon, and when a
	product cannot be shown (sold, unpublished, deleted, or drop-ship unless dropship is true). While the email is in Dry run the
	draft is made, cannot be sent, and a would send event is logged for everyone it would reach.

	Args:
	    product_ids: 1 to 8 website product ids, as ``overview`` lists them (a list, or its JSON).
	    coupon: A coupon code of the website to feature, or empty.
	    title: The campaign's name, or empty for ``New arrivals <date>``.
	    subject: The mail's subject, or empty for the template's own.
	    headline: The headline at the top of the mail, or empty for "Just in.".
	    dropship: True when drop-ship listings may be among the products.

	Returns:
	    {campaign: the new campaign's key, status: "Draft", mode: Dry run or Live}.
	"""
	frappe.only_for(MARKETING_ROLES)
	doc = arrivals_campaign.draft(_ids(product_ids), coupon or "", title or "", subject or "", headline or "",
		_yes(dropship))
	return {"campaign": doc.name, "status": doc.status, "mode": automations.active_mode(arrivals.KEY)}
