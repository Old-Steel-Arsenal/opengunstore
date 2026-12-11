"""Which marketing mail a purchase came from: a ``Purchased`` Marketing Event on the buyer's contact, under
the mail (``mail``) and campaign (``campaign``) it is credited to, with the amount in its detail. The
campaign page and the automatic emails table add these up (``campaigns.stats``, ``automations.summary``).

Purchases looked at (:func:`due`, hourly, those of the last :data:`LOOKBACK`):

* a web order (Woo Online Order) that is paid (``woo_status`` processing or completed) and not cancelled,
  bought with the address of a Marketing Contact; its amount is the order total;
* a counter sale (``custom_emails.counter_sale``: a submitted POS Invoice that is not a return nor a
  pickup ticket), of a customer with a Marketing Contact; its amount is the grand total.

Credited to, in this order:

1. **the visit's utm** (web orders only): WooCommerce's order attribution, kept on the order
   (``utm_source`` / ``utm_campaign``), when it names one of our mails: ``automation`` + an automatic
   email's key, or ``newsletter`` + a campaign's utm campaign;
2. **the contact's last click** on a marketing mail in the :data:`WINDOW` before the purchase (needs
   Marketing Settings › Track clicks).

Nothing else is credited (an open is not). Once per purchase, ever (``purchased:<w|s>:<name>``).
Refunds and returns after the credit are not taken off.
# lazy: a purchase is looked at only within LOOKBACK of being made (an order paid later than that is
# not credited); upgrade path: look at web orders by the time they turned paid.
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, automations, campaigns, custom_emails
from ffl_core.marketing.contacts import CLICKED, PURCHASED, SENT, event_detail, log_event, normalize_email

WINDOW = timedelta(days=5)      # a click this recent before a purchase is credited with it
LOOKBACK = timedelta(days=2)    # purchases looked at by each run
ORDER = "Woo Online Order"
PAID = custom_emails.PAID
_SAVEPOINT = "mkt_attribution"


def due() -> dict:
	"""Scheduler (hourly): credit the recent purchases not credited yet. Returns ``{via: count}``."""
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
		return {"mail": name, "campaign": _last_sent(email, at, mail=name)}
	if source == campaigns.UTM_SOURCE:
		campaign = (frappe.db.get_value(campaigns.CAMPAIGN, {"utm_campaign": name}, "name")
			or frappe.db.get_value(campaigns.CAMPAIGN, name, "name"))
		if campaign:
			mail = frappe.db.get_value(EVENT, {"contact": email, "kind": SENT, "campaign": campaign}, "mail")
			return {"mail": mail, "campaign": campaign}
	return None


def last_click(email: str, at) -> dict | None:
	"""``{mail, campaign}`` of *email*'s last click on a marketing mail in the :data:`WINDOW` before *at*."""
	rows = frappe.get_all(EVENT, filters={"contact": email, "kind": CLICKED,
		"occurred_at": ("between", (at - WINDOW, at))}, fields=["mail", "campaign"],
		order_by="occurred_at desc, creation desc", limit=1)
	return {"mail": rows[0].mail, "campaign": rows[0].campaign} if rows else None


def _last_sent(email: str, at, *, mail: str) -> str | None:
	rows = frappe.get_all(EVENT, filters={"contact": email, "kind": SENT, "mail": mail, "occurred_at": ("<=", at)},
		pluck="campaign", order_by="occurred_at desc, creation desc", limit=1)
	return rows[0] if rows else None


def _web_orders(start) -> list[tuple]:
	if not frappe.db.table_exists(ORDER):
		return []
	has_utm = frappe.db.has_column(ORDER, "utm_campaign")
	fields = ["name", "customer_email", "creation", "order_total"] + (["utm_source", "utm_campaign"] if has_utm else [])
	out = []
	for row in frappe.get_all(ORDER, filters={"creation": (">=", start), "woo_status": ("in", PAID),
			"order_status": ("!=", custom_emails.CANCELLED)}, fields=fields, order_by="creation asc"):
		email = normalize_email(row.customer_email)
		if email and frappe.db.exists(CONTACT, email):
			utm = (row.get("utm_source") or "", row.get("utm_campaign") or "") if has_utm else None
			out.append((f"w:{row.name}", [email], row.creation, flt(row.order_total), utm))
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
