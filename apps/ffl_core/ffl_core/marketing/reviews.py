"""Review invite: one email per completed web order, a week after it completed, asking for a review.

Who gets one (each rule keeps someone from mail, none adds anyone):

* a web order (Woo Online Order) that this POS saw turn ``completed`` (``completed_at``, stamped by
  the order's controller on that transition only): an order completed before the stamp existed, or
  first seen already completed, has none and never gets an invite. Counter sales are not web orders;
* :data:`DELAY` after ``completed_at``, and only when that moment came while the automation was in its
  current mode (``automations.since``) and within :data:`STALE` of now: switching on, or a scheduler
  that stopped for a while, never mails a backlog;
* the order is still ``completed`` on WooCommerce, not cancelled in the POS, and not fully refunded
  (refunds recorded on the order adding up to its total);
* the address is not suppressed (``service`` mail: ``Subscribed`` and ``Not Subscribed`` contacts);
  a buyer with no contact is made one (``Not Subscribed``, source ``web-order``);
* at most one per order, ever: the dedupe key is ``review:<woo order id>``;
* nothing at all while Marketing Settings › Review link is empty: no mail, no event.

The mail carries the store's shell, so it has the unsubscribe link: unsubscribing stops this and every
marketing mail.
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing import SETTINGS, automations, contacts, mailer, templating
from ffl_core.marketing.track import is_web_url
from ffl_core.utils import single_raw

KEY = "review-invite"
ORDER = "Woo Online Order"
COMPLETED = "completed"
CANCELLED = "Cancelled"   # the POS side of an order that will not ship
DELAY = timedelta(days=7)
STALE = timedelta(days=3)   # an invite this late is not sent
SOURCE = "web-order"
# lazy: 200 orders per run (a busy store completes a few dozen a day); upgrade path: raise it.
BATCH = 200

automation = automations.register(automations.Automation(
	key=KEY, label="Review invite", template="review-invite", category=mailer.SERVICE,
	default=templating.Stored(
		subject="How did we do{% if contact.first_name %}, {{ contact.first_name }}{% endif %}?",
		preheader="A minute of your time helps other customers find us.",
		body=(
			'<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }},</p>\n'
			'<p style="margin:0 0 16px 0;">Thank you for your order{% if item_name %} of the '
			'<strong>{{ item_name }}</strong>{% endif %} (order #{{ order_number }}). We hope it arrived the way you expected.</p>\n'
			'<p style="margin:0 0 24px 0;">If you have a minute, a short review helps other customers find {{ brand.name }}.</p>\n'
			'<p style="margin:0 0 24px 0;"><a href="{{ track(review_url) }}" style="display:inline-block;padding:10px 20px;'
			'background-color:#111111;color:#ffffff;text-decoration:none;font-weight:bold;border-radius:4px;">Leave a review</a></p>\n'
			'<p style="margin:0;">Something not right? Reply to this email and we will make it right.</p>'
		)),
	sample={"order_number": "1001", "item_name": "Example Rifle", "review_url": "https://example.com/review"},
))


def review_url() -> str:
	"""Marketing Settings › Review link, when it is a web address; else ""."""
	url = (single_raw(SETTINGS, "review_url") or "").strip()
	return url if is_web_url(url) else ""


def due() -> dict:
	"""Scheduler (hourly): invite the buyers of the orders that came due (see the module docstring).
	Returns ``automations.run``'s counts, or ``{}`` when nothing was looked at."""
	current = automations.active_mode(KEY)
	start = automations.since(KEY)
	url = review_url()
	if current == automations.OFF or not start or not url or not frappe.db.table_exists(ORDER):
		return {}
	now = now_datetime()
	earliest = max(get_datetime(start), now - STALE) - DELAY
	dry = current == automations.DRY_RUN
	orders = frappe.get_all(ORDER, filters={"completed_at": ("between", (earliest, now - DELAY)),
		"woo_status": COMPLETED, "order_status": ("!=", CANCELLED)},
		fields=["name", "woo_order_id"], order_by="completed_at asc")
	pending = [order.name for order in orders if order.woo_order_id
		and not automations.done(dedupe(order.woo_order_id), dry=dry)][:BATCH]
	return automations.run(pending, lambda name: invite(name, url), title="Review invite failed")


def dedupe(woo_order_id) -> str:
	return f"review:{woo_order_id}"


def invite(order_name: str, url: str | None = None) -> str:
	"""The invite for one order, if it should go (module docstring); ``automations.deliver``'s answer,
	or why not (``not_due``, ``refunded``, ``no_address``, ``no_review_link``)."""
	url = review_url() if url is None else url
	if not url:
		return "no_review_link"
	order = frappe.get_doc(ORDER, order_name)
	if ((order.woo_status or "").strip().lower() != COMPLETED or order.order_status == CANCELLED
			or not order.completed_at or get_datetime(order.completed_at) > now_datetime() - DELAY):
		return "not_due"
	if fully_refunded(order):
		return "refunded"
	email = contacts.normalize_email(order.customer_email)
	if not email:
		return "no_address"
	first = (order.customer_name or "").strip().split(" ")[0]
	contact = contacts.get_or_create(email, first_name=first, source=SOURCE)
	first_line = next((line for line in order.lines if line.item_code), None)
	item_name = frappe.db.get_value("Item", first_line.item_code, "item_name") if first_line else ""
	return automations.deliver(KEY, contact, dedupe(order.woo_order_id), {
		"order_number": str(order.woo_order_id), "item_name": item_name or "", "review_url": url})


def fully_refunded(order) -> bool:
	"""True when the refunds recorded on *order* add up to its total (a zero-total order never is)."""
	total = flt(order.order_total)
	refunded = sum(flt(row.refund_amount) for row in order.get("refunds") or [])
	return total > 0 and refunded >= total - 0.005
