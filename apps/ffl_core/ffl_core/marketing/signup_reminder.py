"""Signup coupon reminder: one email on a signup coupon's last day, to the person whose welcome carried it.

Who gets one (each rule keeps someone from mail, none adds anyone):

* a coupon the POS kept for a welcome it sent (Marketing Signup Coupon with a code, and a ``Sent``
  welcome for that contact): codes the website mailed itself are never reminded;
* the coupon dies within :data:`WINDOW` and has not died yet, and it is :data:`SEND_FROM` or later,
  site time: the last day, from the morning on;
* the website says the coupon is still ``live`` (``GET ffl-core/v1/signup-coupon?code=``), asked right
  before the mail goes. ``redeemed``, ``expired`` and ``missing`` are kept on the coupon and it is not
  asked about again; no answer (the website not upgraded yet, an error, a timeout, an answer without a
  known ``state``) sends nothing and takes no key, and the next run asks again until the coupon dies.
  The coupon is never asked for again (``POST`` would make a new one);
* the contact is ``Subscribed`` when the mail goes (``marketing`` mail);
* at most one per coupon, ever: the dedupe key is ``signup-reminder:<CODE>``.
"""
from __future__ import annotations

from datetime import time, timedelta

import frappe
from frappe.utils import get_datetime, now_datetime

from ffl_core.marketing import EVENT, automations, mailer, templating, welcome
from ffl_core.marketing.contacts import SENT

KEY = "signup-reminder"
WINDOW = timedelta(hours=24)
SEND_FROM = time(9, 0)
LIVE = "live"
SETTLED = ("redeemed", "expired", "missing")   # states that end the coupon's reminder for good
# lazy: 50 reminders per run (hourly); upgrade path: raise it.
BATCH = 50

automation = automations.register(automations.Automation(
	key=KEY, label="Signup coupon reminder", template="signup-reminder", category=mailer.MARKETING,
	default=templating.Stored(
		subject="Your {{ coupon_label }} code expires {{ coupon_last_day }}",
		preheader="The code we sent when you joined is good through {{ coupon_last_day }}.",
		body=(
			'<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }},</p>\n'
			'<p style="margin:0 0 16px 0;">The code we sent when you joined {{ brand.name }} is good through '
			'<strong>{{ coupon_last_day }}</strong>, then it is gone.</p>\n'
			'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 24px 0;'
			'border:2px dashed #111111;"><tr><td align="center" style="padding:20px;">\n'
			'<p style="margin:0 0 8px 0;font-size:18px;font-weight:bold;">{{ coupon_label }} your first order</p>\n'
			'<p style="margin:0 0 8px 0;font-size:24px;font-weight:bold;letter-spacing:2px;font-family:Courier,monospace;">'
			'{{ coupon_code }}</p>\n'
			'{% if coupon_minimum %}<p style="margin:0 0 4px 0;font-size:13px;">Valid on orders over {{ coupon_minimum }}.</p>\n{% endif %}'
			'{% if coupon_has_exclusions %}<p style="margin:0 0 4px 0;font-size:13px;">A small number of products are excluded.</p>\n{% endif %}'
			'<p style="margin:0;font-size:13px;">Single use, tied to this email address.</p>\n'
			'</td></tr></table>\n'
			'{% if shop_url %}<p style="margin:0 0 24px 0;"><a href="{{ track(shop_url) }}" style="display:inline-block;'
			'padding:10px 20px;background-color:#111111;color:#ffffff;text-decoration:none;font-weight:bold;'
			'border-radius:4px;">Shop now</a></p>\n{% endif %}'
			'<p style="margin:0;">Questions? Reply to this email.</p>'
		)),
	sample={"shop_url": "https://example.com/shop/", "coupon_code": "ABCD2345", "coupon_label": "$20 off",
		"coupon_last_day": "Saturday, December 12", "coupon_minimum": "$100", "coupon_has_exclusions": True},
))


def due() -> dict:
	"""Scheduler (hourly): remind the coupons on their last day (module docstring). Returns
	``automations.run``'s counts, or ``{}`` when nothing was looked at."""
	current = automations.active_mode(KEY)
	now = now_datetime()
	if current == automations.OFF or now.time() < SEND_FROM:
		return {}
	dry = current == automations.DRY_RUN
	rows = frappe.get_all(welcome.COUPON, filters={"code": ("is", "set"), "state": ("is", "not set"),
		"expires_at": ("between", (now, now + WINDOW))}, fields=["name", "code"], order_by="expires_at asc")
	picked = [row.name for row in rows if not automations.done(dedupe(row.code), dry=dry)
		and frappe.db.exists(EVENT, {"contact": row.name, "campaign": welcome.DEDUPE, "kind": SENT})][:BATCH]
	return automations.run(picked, remind, title="Signup coupon reminder failed")


def dedupe(code: str) -> str:
	return f"signup-reminder:{code}"


def state(code: str) -> str | None:
	"""What the website says of *code* (``live``, ``redeemed``, ``expired``, ``missing``), or None when it
	gave no such answer."""
	try:
		from ffl_woo_sync.woocommerce.client import RETAIL_SITE, WooCommerceClient

		answer = WooCommerceClient.from_settings(RETAIL_SITE).get(welcome.ROUTE, namespace=welcome.NAMESPACE,
			params={"code": code})
	except Exception:   # not upgraded yet (404), down, slow or not set up: asked again on the next run
		return None
	if not isinstance(answer, dict) or str(answer.get("code") or "").upper() != code.upper():
		return None
	found = answer.get("state")
	return found if found in (LIVE, *SETTLED) else None


def remind(name: str) -> str:
	"""The reminder for the coupon kept for contact *name*, if it should go (module docstring):
	``automations.deliver``'s answer, or why not (``not_due``, ``unknown``, or the website's state)."""
	row = frappe.db.get_value(welcome.COUPON, name, ["contact", "code", "label", "minimum", "expires_at",
		"has_exclusions", "state"], as_dict=True, for_update=True)
	now = now_datetime()
	if (not row or not row.code or row.state or not row.expires_at
			or not now < get_datetime(row.expires_at) <= now + WINDOW or now.time() < SEND_FROM):
		return "not_due"
	found = state(row.code)
	if found is None:
		return "unknown"
	if found != LIVE:
		frappe.db.set_value(welcome.COUPON, name, {"state": found, "checked_at": now}, update_modified=False)
		return found
	values = welcome.coupon_values(row)
	if not values:
		return "not_due"
	return automations.deliver(KEY, row.contact, dedupe(row.code), {**values, "shop_url": welcome.shop_url()})
