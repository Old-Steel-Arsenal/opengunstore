"""New arrivals: the products listed on the website that no new-arrivals campaign has announced yet,
and the campaign made from them.

The website reports each product it lists; they wait here until a campaign announces them
(``marketing.arrivals``). ``overview`` is the page: what waits, as the website shows it now.
``create_campaign`` makes a draft Marketing Campaign from the products picked; previewing and sending
it are the campaign endpoints (``api.marketing_campaigns``), where the send is refused unless the
website still shows every product as the draft does. Nothing here sends mail.
"""
from __future__ import annotations

import frappe
from frappe import _

from ffl_core.marketing import arrivals, arrivals_campaign, automations, campaigns, model_alerts, tags
from ffl_core.marketing.contacts import SUBSCRIBED
from ffl_core.roles import MARKETING_MANAGER_ROLES, MARKETING_ROLES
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


def _product(row, coupon: dict | None) -> dict:
	card = arrivals.card_of(row)
	return {"id": card["id"], "state": card["state"], "name": card["name"], "price_label": card["price_label"],
		"image": card["image"], "url": card["url"], "listed_at": row.listed_at,
		"models": [hub["label"] for hub in card["hubs"]],
		"no_coupon": bool(coupon and card["id"] in coupon["excluded_ids"])}


@frappe.whitelist(methods=["GET"])
def overview(coupon: str | None = None) -> dict:
	"""The New arrivals page: the products that wait, as the website shows each of them right now.

	Asks the website about every waiting product (and about the coupon, when one is named) and keeps
	its answer. When the website does not answer, or answers only in part, the products come back as
	it last showed them, with answered false. Changes nothing else and sends nothing.

	Only products listed since the New arrivals email was last switched (Marketing Settings ›
	Automatic emails) wait here, and only while that email is in Dry run or Live: with mode Off the
	list is empty.

	Args:
	    coupon: A coupon code of the website to feature in the email, or empty.

	Returns:
	    {mode: Off, Dry run or Live; since: when a listing started to count (null while Off);
	    products: [{id, state, name, price_label, image, url, listed_at, models, no_coupon}, ...]
	    first listed first, where state is listable (can be announced), out_of_stock, unpublished,
	    dropship or missing ("" when the website was never asked), name and price_label are the
	    website's (kept from its last answer for a product that can no longer be announced), models
	    the names of its model pages, and no_coupon true when the coupon does not apply to it;
	    picked: the ids offered as this email's products (the first max that can be announced);
	    max: the most products one email shows; answered: false when the website did not answer;
	    checked_at: when it last did (null when never); coupon: {code, label, minimum, expires} as
	    the email would print it, or null; coupon_error: why the website refused the coupon, or null;
	    cannot_send: why a campaign could not be sent right now (marketing mail not set up, bounces
	    and complaints not connected, the email not Live), or null; can_create / can_clear: whether
	    the caller may call create_campaign / clear}.
	"""
	frappe.only_for(MARKETING_ROLES)
	mode = automations.active_mode(arrivals.KEY)
	answered, found, coupon_error = True, None, None
	if mode != automations.OFF:
		try:
			found = arrivals.check(coupon or "")["coupon"]
		except arrivals.WebsiteError:
			answered = False
		except arrivals.CouponError as refused:
			coupon_error = arrivals_campaign.coupon_reason(refused.code, coupon)
			try:
				arrivals.check()
			except arrivals.WebsiteError:
				answered = False
	commit()   # the website's answer is kept, though this is a read (Frappe keeps nothing a GET writes)
	rows = arrivals.waiting()
	cards = [arrivals.card_of(row) for row in rows]
	manager = bool(set(MARKETING_MANAGER_ROLES) & set(frappe.get_roles()))
	return {
		"mode": mode, "since": arrivals.counts_from(),
		"products": [_product(row, found) for row in rows],
		"picked": [card["id"] for card in cards if card["state"] == arrivals.LISTABLE][:arrivals_campaign.MAX_LISTED],
		"max": arrivals_campaign.MAX_LISTED,
		"answered": answered, "checked_at": max((row.checked_at for row in rows if row.checked_at), default=None),
		"coupon": arrivals_campaign.coupon_of(found), "coupon_error": coupon_error,
		"cannot_send": campaigns.cannot_send() or arrivals_campaign.off_reason(mode),
		"can_create": mode != automations.OFF, "can_clear": manager,
	}


@frappe.whitelist(methods=["GET"])
def recipients(product_ids: list | str | None = None) -> dict:
	"""Who a new-arrivals campaign of these products would mail if it were sent now.

	Counted from the website's last answer about the products (``overview`` asks); the website is
	not asked again.

	Args:
	    product_ids: The website product ids picked for the email (a list, or its JSON). Empty for
	        the products ``overview`` offers.

	Returns:
	    {recipients: everyone who would get one mail; list: the subscribed contacts tagged
	    new-arrivals; alert_version: how many of the recipients would get the model alert version
	    instead of the usual one; alert_only: how many of those are not on the list; models:
	    [{model_key, label, people}, ...] the models among the products that someone watches, by name;
	    defaults: {title, subject, headline} what ``create_campaign`` uses for each left empty}.
	"""
	frappe.only_for(MARKETING_ROLES)
	picked = _ids(product_ids) if product_ids else None
	cards = [arrivals.card_of(row) for row in arrivals.waiting()]
	universe, listed = arrivals_campaign.pick(cards, picked)
	on_list = set(tags.contacts_with(tags.NEW_ARRIVALS, statuses=(SUBSCRIBED,)))
	alerted = set(model_alerts.watchers(model_alerts.models_of(universe)))
	return {"recipients": len(on_list | alerted), "list": len(on_list), "alert_version": len(alerted),
		"alert_only": len(alerted - on_list), "models": model_alerts.watching(universe),
		"defaults": {"title": arrivals_campaign.default_title(), "subject": arrivals_campaign.default_subject(universe, listed),
			"headline": arrivals_campaign.HEADLINE}}


@frappe.whitelist(methods=["POST"])
def create_campaign(product_ids: list | str, coupon: str | None = None, title: str | None = None,
		subject: str | None = None, headline: str | None = None) -> dict:
	"""Make a draft Marketing Campaign that announces these products. Sends nothing.

	The draft shows each product as the website shows it at this moment (name, picture, the price the
	website may show), goes to the subscribed contacts tagged new-arrivals, and can only be sent now,
	not scheduled. Sending it (``marketing_campaigns.campaign_send``) is refused when a product was
	sold, unpublished or changed since, or the website does not answer; a sent campaign takes its
	products off New arrivals. Refused while the New arrivals email is Off, when the website does not
	answer or refuses the coupon, and when a product is not waiting or cannot be announced. While the
	email is in Dry run the draft is made, cannot be sent, and a would send event is logged for
	everyone it would reach.

	Args:
	    product_ids: 1 to 8 website product ids from ``overview`` whose state is listable (a list,
	        or its JSON).
	    coupon: A coupon code of the website to feature, or empty.
	    title: The campaign's name, or empty for ``Featured products <date>``.
	    subject: The mail's subject, or empty for the template's own.
	    headline: The headline at the top of the mail, or empty for "Just in.".

	Returns:
	    {campaign: the new campaign's key, status: "Draft", mode: Dry run or Live}.
	"""
	frappe.only_for(MARKETING_ROLES)
	doc = arrivals_campaign.draft(_ids(product_ids), coupon or "", title or "", subject or "", headline or "")
	return {"campaign": doc.name, "status": doc.status, "mode": automations.active_mode(arrivals.KEY)}


@frappe.whitelist(methods=["POST"])
def clear() -> dict:
	"""Take every waiting product off New arrivals, so that no campaign announces it.

	The products stay on the website; one the website lists again later waits again. A draft campaign
	made from them can no longer be sent.

	Returns:
	    {cleared: how many products were taken off}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	return {"cleared": arrivals.clear()}
