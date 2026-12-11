"""Which marketing mail a purchase came from: a ``Purchased`` Marketing Event on the buyer's contact, under
the mail (``mail``) and campaign (``campaign``) it is credited to, with the amount in its detail. The
campaign page and the automatic emails table add these up (``campaigns.stats``, ``automations.summary``).

Purchases looked at (:func:`due`, hourly, those of the last :data:`LOOKBACK`):

* a web order (Woo Online Order) that was paid (``placed_at``, WooCommerce's paid date) and is not
  cancelled, refunded or failed, bought with the address of a Marketing Contact; its amount is the
  order total;
* a counter sale (``custom_emails.counter_sale``: a submitted POS Invoice that is not a return nor a
  pickup ticket), of a customer with a Marketing Contact; its amount is the grand total.

Credited to, in this order:

1. **the visit's utm** (web orders only): WooCommerce's order attribution, kept on the order
   (``utm_source`` / ``utm_campaign``), when it names one of our mails that was sent to the buyer:
   ``automation`` + an automatic email's key, or ``newsletter`` + a campaign's utm campaign;
2. **the contact's last click** on a marketing mail in the :data:`WINDOW` before the purchase (needs
   Marketing Settings › Track clicks).

Nothing else is credited (an open is not). Once per purchase, ever (``purchased:<w|s>:<name>``).
Refunds and returns after the credit are not taken off.
Nothing is credited while marketing is switched off.
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, automations, campaigns, custom_emails, enabled
from ffl_core.marketing.contacts import CLICKED, PURCHASED, SENT, event_detail, log_event, normalize_email

WINDOW = timedelta(days=5)      # a click this recent before a purchase is credited with it
LOOKBACK = timedelta(days=2)    # purchases looked at by each run
ORDER = "Woo Online Order"
UNPAID = ("cancelled", "refunded", "failed")   # a placed order that turned out not to be a purchase
_SAVEPOINT = "mkt_attribution"


def due() -> dict:
	"""Scheduler (hourly): credit the recent purchases not credited yet. Returns ``{via: count}``."""
	if not enabled():
		return {}
	counts: dict[str, int] = {}
	start = now_datetime() - LOOKBACK
	for ref, emails, at, amount, utm in _web_orders(start) + _counter_sales(start):
		if frappe.db.exists(EVENT, {"dedupe_key": dedupe(ref)}):
			continue
		frappe.db.savepoint(_SAVEPOINT)
		try:
			via = credit(ref, emails, at, amount, utm)
		except Exception:
			frappe.db.rollback(save_point=_SAVEPOINT)
			frappe.log_error(title="Marketing: purchase not credited", message=f"{ref}\n{frappe.get_traceback()}")
			via = "error"
		counts[via or "none"] = counts.get(via or "none", 0) + 1
	return counts


def dedupe(ref: str) -> str:
	return f"purchased:{ref}"


def credit(ref: str, emails: list[str], at, amount: float, utm: tuple[str, str] | None = None) -> str | None:
	"""Credit the purchase *ref* (made at *at* by one of *emails*, for *amount*) to a mail; how (``utm``,
	``click``), or None when no mail is credited."""
	at = get_datetime(at)
	for email in emails:
		found = from_utm(email, utm, at) if utm else None
		via = "utm"
		if not found:
			found, via = last_click(email, at), "click"
		if found:
			log_event(email, PURCHASED, mail=found.get("mail"), campaign=found.get("campaign"), occurred_at=at,
				dedupe_key=dedupe(ref), detail=event_detail(amount=flt(amount, 2), purchase=ref, via=via))
			return via
	return None


def from_utm(email: str, utm: tuple[str, str], at) -> dict | None:
	"""``{mail, campaign}`` of the mail the visit's utm names, or None when it names none of ours."""
	source, name = utm
	if not name:
		return None
	if source == automations.UTM_SOURCE and name in automations.registry():
		return _last_sent(email, at, {"mail": name})
	if source == campaigns.UTM_SOURCE:
		named = set(frappe.get_all(campaigns.CAMPAIGN, filters={"utm_campaign": name}, pluck="name"))
		if not frappe.db.get_value(campaigns.CAMPAIGN, name, "utm_campaign") and frappe.db.exists(campaigns.CAMPAIGN, name):
			named.add(name)   # its links carry its name only while it has no utm campaign of its own
		return _last_sent(email, at, {"campaign": ("in", list(named))}) if named else None
	return None


def last_click(email: str, at) -> dict | None:
	"""``{mail, campaign}`` of *email*'s last click on a marketing mail in the :data:`WINDOW` before *at*."""
	rows = frappe.get_all(EVENT, filters={"contact": email, "kind": CLICKED,
		"occurred_at": ("between", (at - WINDOW, at))}, fields=["mail", "campaign"],
		order_by="occurred_at desc, creation desc", limit=1)
	return {"mail": rows[0].mail, "campaign": rows[0].campaign} if rows else None


def _last_sent(email: str, at, filters: dict) -> dict | None:
	"""``{mail, campaign}`` of the last mail matching *filters* sent to *email* before *at*: a utm is credited
	only to a mail the buyer was sent (a forwarded or typed-in link is not), and of several campaigns
	sharing a utm campaign, to the one they got last."""
	rows = frappe.get_all(EVENT, filters={**filters, "contact": email, "kind": SENT, "occurred_at": ("<=", at)},
		fields=["mail", "campaign"], order_by="occurred_at desc, creation desc", limit=1)
	return {"mail": rows[0].mail, "campaign": rows[0].campaign} if rows else None


def _web_orders(start) -> list[tuple]:
	if not frappe.db.table_exists(ORDER):
		return []
	if not frappe.db.has_column(ORDER, "placed_at"):
		return []
	out = []
	for row in frappe.get_all(ORDER, filters={"placed_at": (">=", start), "woo_status": ("not in", UNPAID),
			"order_status": ("!=", custom_emails.CANCELLED)},
			fields=["name", "customer_email", "placed_at", "order_total", "utm_source", "utm_campaign"],
			order_by="placed_at asc"):
		email = normalize_email(row.customer_email)
		if email and frappe.db.exists(CONTACT, email):
			out.append((f"w:{row.name}", [email], row.placed_at, flt(row.order_total),
				(row.utm_source or "", row.utm_campaign or "")))
	return out


def _counter_sales(start) -> list[tuple]:
	out = []
	for sale in frappe.db.sql(f"""select p.name, p.customer, p.grand_total,
			timestamp(p.posting_date, p.posting_time) as at
		from `tabPOS Invoice` p
		where p.docstatus = 1 and p.is_return = 0 and p.customer is not null{custom_emails.counter_sale("p")}
			and p.posting_date >= date(%(start)s) and timestamp(p.posting_date, p.posting_time) >= %(start)s
		order by at asc""", {"start": start}, as_dict=True):
		emails = custom_emails.contacts_of(sale.customer)
		if emails:
			out.append((f"s:{sale.name}", emails, sale.at, flt(sale.grand_total), None))
	return out
