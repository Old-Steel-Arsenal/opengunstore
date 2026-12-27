"""Memberships: plans, sign-up, activation on payment, cancel, renewal settings.

Off until a store creates a **Membership Plan**: with no plan nothing here runs and every sale
is what it was.

* **Plan** — a billed service item (non-stock), a billing period (Monthly / Yearly / Whole term),
  a term (``term_months``: how long the member signs up for; 0 = no term), a price per billing
  period and optional fees (Fees table, each its own item; :func:`fee_lines` says which invoice
  carries which). Saving a plan points the items at the Deferred
  Membership Revenue / Membership Revenue accounts with deferred revenue on, and sets their
  selling price (:func:`sync_plan_item`). Whether a line is taxed follows the item's own Item
  Tax Template: nothing here decides taxability.
* **Sold only as Sales Invoices** — a POS Invoice is merged at the register's close, and the
  merge drops the service dates deferred revenue needs; so a POS Invoice holding a plan's item
  (or one of its fee items) is refused (:func:`refuse_on_pos_invoice`).
* **Sign-up** (Customer form → Memberships panel): :func:`start_membership` makes the Pending
  record; a plan's terms (a Per document Agreement Template) are signed for that record with
  the existing agreement flow; :func:`invoice_membership` builds and submits the Sales Invoice —
  the plan line from today to the period end (:func:`period_end`), and the plan's fees due on it
  over the same dates (:func:`fee_lines`). The counter then
  takes payment the usual way (terminal charge, saving the card for recurring charges when
  auto-renew is on — see :func:`saved_card_usage` — or any other tender).
* **Active only once paid** — a Payment Entry against the invoice that leaves nothing
  outstanding activates the membership (:func:`activate_paid_memberships`) and links the card
  the charge saved. Paid without a saved card, auto-renew is switched off: a renewal with no
  card would only fail. A payment cancelled later (a bounced check) takes it back
  (:func:`reopen_unpaid_memberships`) and notes how long the member was served
  (``served_until`` on the invoice row): ending the membership unpaid then credits only the days
  after it, and the days served stay owed (:func:`_credit_unserved`).
* **Cancel** (managers): at period end by default — no further renewal, the status turns
  Cancelled the day after the period ends (:func:`close_ended_memberships`); "end now" sets
  ``service_stop_date`` on the current invoice's deferred lines, so ERPNext moves what is left
  deferred to income that day. A membership invoice is never cancelled for a refund: refunds
  are credit notes, made by hand (:func:`refuse_invoice_cancel`).

* **Renewal** (:func:`renew_memberships`, every morning on the long queue —
  :func:`schedule_renewals`): an auto-renewing membership whose period has ended gets the next
  period's invoice — from the day after the old period ends, never shifted, ending the day before the next anniversary of the start day (:func:`renewal_period`) —
  and the saved card is charged for it through the card-on-file service (the
  ``ffl_membership_charge_saved_card`` hook). Approved: Paid, the period advances, Active.
  Declined: the invoice is voided (:func:`void_invoice`) and the membership goes Past Due for the
  plan's grace days, or Suspended at once when the plan has no grace. No chargeable card: no
  invoice at all. An answer the gateway never gave leaves the invoice and its charge record
  waiting; the job never charges it again and a manager resolves it from **Needs attention**
  (Memberships page). At most one open renewal invoice per membership and period: a retry
  charges that one.
* **Terms** (:func:`period_months`, :func:`term_window`) — how long a member signs up for is kept
  apart from how often they are charged. A plan with ``term_months`` set gives each membership a
  term (``term_start`` to ``term_end``, counted from ``start_date`` like the periods are): Yearly
  over 12 months is the plain yearly plan; Monthly over 12 months is a year's commitment billed
  monthly (a *committed* plan: more than one billing period per term); Whole term over 36 months
  is three years paid at once. A committed membership must renew automatically (it is sold with
  auto-renew on, which cannot be turned off mid-term), a manager's cancel ends it at the term end
  by default, and ending it early is a manager's choice. At the term end it renews into the next
  term like any renewal. Revenue stays ERPNext's own deferral, day by day over each invoice's
  billing period.
* **Family and group members** — a plan's ``max_members`` (People per Membership, the holder
  included; 1 = one person) lets the counter add other customers to a membership
  (:func:`add_member`, :func:`remove_member`, the ``members`` table). Each member keeps their own
  Customer record and gets the membership's benefits as long as the membership gives them; the
  holder alone is invoiced and charged. A company holder takes no place. A customer shares at most
  one live membership of a plan, held or joined. Removing a member ends their benefits that day.
* **Member or not** — :func:`is_member`: Active, or Past Due within its grace days, held or shared
  as a member (:func:`memberships_of`).
* **Member prices** — a plan's Benefits, priced at the register by ``ffl_core.membership_benefits``.
* **Memberships page** (Gun Shop sidebar → Customers): :func:`page_overview` (totals, plans, Needs
  attention) and :func:`page_members` (the member list).
"""
from __future__ import annotations

import time

import frappe
from frappe import _
from frappe.utils import (add_days, add_months, add_to_date, cint, escape_html, flt, fmt_money, getdate,
	now_datetime, nowdate, strip_html)

from ffl_core.customer_profile import is_banned
from ffl_core.price_approval import mark_system_priced
from ffl_core.roles import COUNTER_ROLES, CUSTOMER_MANAGER_ROLES
from ffl_core.setup.customer_profile import RELATIONSHIPS
from ffl_core.utils import commit, single_flag, single_raw
from ffl_core.verification import NOT_VERIFIED_TITLE, check_eligible

DOCTYPE = "Membership"
PLAN = "Membership Plan"
INVOICE_ROW = "Membership Invoice"
MEMBER_ROW = "Membership Member"
MONTHLY, YEARLY, WHOLE_TERM = "Monthly", "Yearly", "Whole term"
BILLING_PERIODS = (MONTHLY, YEARLY, WHOLE_TERM)
# When a manager's cancel takes effect (cancel_membership's ``when``).
END_AT_TERM, END_AT_PERIOD, END_NOW = "term_end", "period_end", "now"
PENDING, ACTIVE, PAST_DUE, SUSPENDED = "Pending", "Active", "Past Due", "Suspended"
CANCELLED, EXPIRED = "Cancelled", "Expired"
# A record that still holds the customer's place in the plan (one per customer per plan).
LIVE = (PENDING, ACTIVE, PAST_DUE, SUSPENDED)
UNPAID, PAID = "Unpaid", "Paid"
RECURRING = "RECURRING"
# Read by the Memberships panel: the counter. Cancelling is a manager's decision.
READ_ROLES = COUNTER_ROLES + ("Accounts User", "Accounts Manager")
POS_REFUSAL = "Sell memberships from the customer's Memberships panel (Customer form), not the register."
SETTINGS = "Membership Settings"
# ffl_integrations answers these (payments/saved_cards.py); with no answer no card is chargeable.
CHARGE_HOOK = "ffl_membership_charge_saved_card"
CHARGEABLE_HOOK = "ffl_membership_card_chargeable"
# A sign-up still unpaid after this many days shows in Needs attention.
STALE_PENDING_DAYS = 3
# When a Membership Plan Fee is charged (fee_lines).
SIGN_UP, EVERY_PERIOD, EVERY_TERM = "Sign-up only", "Every billing period", "Every term"
FEE_CHARGES = (SIGN_UP, EVERY_PERIOD, EVERY_TERM)
# The term an Every term fee counts for a membership with no term of its own: a year from the start date.
DEFAULT_TERM_MONTHS = 12
# What one renewal attempt came to (the job's tally; Retry now's answer).
RENEWED, DECLINED, NO_CARD, UNKNOWN, NOT_STARTED, SUSPENDED_NOW, SKIPPED, NOT_VERIFIED = (
	"renewed", "declined", "no_card", "unknown", "not_started", "suspended", "skipped", "not_verified")
# Needs attention lists an auto-renewing membership whose verification will not cover its renewal
# this many days ahead.
VERIFICATION_WARN_DAYS = 30


# ------------------------------------------------------------------ periods and plans


def period_months(plan) -> int:
	"""How many months one billing period of *plan* lasts: Monthly 1, Yearly 12, Whole term the
	plan's ``term_months``. *plan* is a plan (anything with ``billing_period`` and ``term_months``)
	or a bare billing period (Monthly / Yearly)."""
	if isinstance(plan, str):
		if plan == WHOLE_TERM:
			raise ValueError("Whole term has no length of its own: pass the plan, which has the term.")
		billing_period, term = plan, 0
	else:
		billing_period, term = plan.get("billing_period"), cint(plan.get("term_months"))
	if billing_period == WHOLE_TERM:
		return max(term, 1)
	return 12 if billing_period == YEARLY else 1


def term_months(plan) -> int:
	"""The plan's term in months: 0 = none (the membership runs period after period)."""
	return 0 if isinstance(plan, str) else cint(plan.get("term_months"))


def is_committed(plan) -> bool:
	"""More than one billing period per term: a commitment billed in parts (a year billed monthly).
	Such a membership must renew automatically, and only a manager ends it before the term ends."""
	term = term_months(plan)
	return term > 0 and term > period_months(plan)


def period_end(start, plan):
	"""The last day of a period starting on *start*: the day before the same day
	:func:`period_months` later. A day the next month lacks clamps to that month's last day first,
	so a Monthly period from Jan 31 ends Feb 27 (Feb 28 − 1), from Jan 30 too. *plan*: a plan, or a
	bare billing period (Monthly / Yearly)."""
	return getdate(add_days(add_months(getdate(start), period_months(plan)), -1))


def _anchored(anchor, months: int, day):
	"""(start, end) of the *months*-long window holding *day*, windows counted from *anchor* (each
	starts on the anchor's day of month, clamped in a shorter month, never drifting)."""
	anchor, day = getdate(anchor), getdate(day)
	if day < anchor:
		return anchor, getdate(add_days(add_months(anchor, months), -1))
	k = max(0, ((day.year - anchor.year) * 12 + day.month - anchor.month) // months - 1)
	while getdate(add_months(anchor, (k + 1) * months)) <= day:
		k += 1
	return getdate(add_months(anchor, k * months)), getdate(add_days(add_months(anchor, (k + 1) * months), -1))


def term_window(doc, plan, day=None):
	"""(term_start, term_end) of the membership's term holding *day* (default: the current period's
	start), counted from ``start_date``; (None, None) for a plan with no term."""
	term = term_months(plan)
	anchor = doc.get("start_date") or doc.get("current_period_start")
	if term <= 0 or not anchor:
		return None, None
	return _anchored(anchor, term, day or doc.get("current_period_start") or anchor)


def terms_of(doc, plan=None) -> frappe._dict:
	"""The membership's own billing period and term: the term is set when it is sold (the plan's,
	unless the counter chose another), so a later change to the plan never moves it."""
	if plan is None:
		plan = frappe.db.get_value(PLAN, doc.plan, ["billing_period", "term_months"], as_dict=True) or frappe._dict()
	return frappe._dict(billing_period=plan.get("billing_period"), term_months=cint(doc.get("term_months")))


def _set_term(doc, plan=None) -> None:
	"""Keep the membership's term in step with its current period. One cancelled at its term end keeps
	the dates agreed then, whatever is paid later."""
	if not cint(doc.get("cancel_at_term_end")):
		doc.term_start, doc.term_end = term_window(doc, terms_of(doc, plan))


def check_term(billing_period: str, term) -> int:
	"""A term is whole billing periods: Monthly any number of months, Yearly whole years, Whole term
	needs one (it is the period). Returns the term as a number."""
	term = cint(term)
	if term < 0:
		frappe.throw(_("The term cannot be negative."))
	if billing_period == WHOLE_TERM and term <= 0:
		frappe.throw(_("Billed for the whole term: set the term in months."))
	if billing_period == YEARLY and term % 12:
		frappe.throw(_("Billed yearly: the term must be whole years (12, 24, 36 months), or 0 for no term."))
	return term


def ends_with_term(doc) -> bool:
	"""A manager cancelled the membership at its term end and no whole period is left before it: the
	current one is the term's last, or, after a rejoin moved the billing day, the next would run past
	it. Nothing renews. *doc*: a membership, or its row with ``plan``, ``status`` and ``start_date``."""
	if not (cint(doc.get("cancel_at_term_end")) and doc.get("term_end") and doc.get("current_period_end")):
		return False
	if getdate(doc.current_period_end) >= getdate(doc.term_end):
		return True
	plan = frappe.db.get_value(PLAN, doc.plan, ["billing_period", "term_months"], as_dict=True)
	return next_period(doc, plan)[1] > getdate(doc.term_end)


# What renews() and ends_with_term() read of a membership row.
RENEWS_FIELDS = ["name", "plan", "status", "auto_renew", "cancel_at_period_end", "cancel_at_term_end", "term_end",
	"start_date", "current_period_end"]


def renews(doc) -> bool:
	"""The membership is charged again when its current period ends."""
	return bool(cint(doc.get("auto_renew")) and not cint(doc.get("cancel_at_period_end")) and not ends_with_term(doc))


def plan_items() -> set[str]:
	"""Every item a plan bills: the plan items and their fee items."""
	out = {x for x in frappe.get_all(PLAN, pluck="item") if x}
	out.update(x for x in frappe.get_all("Membership Plan Fee", filters={"parenttype": PLAN}, pluck="item") if x)
	return out


def fee_default_label(charge: str) -> str:
	"""The label of a fee row left without one."""
	return {SIGN_UP: _("Registration fee"), EVERY_PERIOD: _("Period fee"), EVERY_TERM: _("Term fee")}.get(
		charge, _("Fee"))


def _fee_items(plan) -> list[str]:
	return [f.item for f in plan.get("fees") or [] if f.item]


def _starts_term(doc, start, months: int) -> bool:
	"""The period from *start* is the first of a term: the membership has not started yet (its
	first invoice), it rejoins after a suspension (paying starts it over from there — :func:`settle`;
	not one cancelled at its term end, which only finishes the term it has), or *start* is the start
	date plus a whole number of terms."""
	if not doc.start_date:
		return True
	if doc.status == SUSPENDED:
		return not cint(doc.get("cancel_at_term_end"))
	anchor, start = getdate(doc.start_date), getdate(start)
	n = max(0, ((start.year - anchor.year) * 12 + start.month - anchor.month) // months - 1)
	while (day := getdate(add_months(anchor, n * months))) < start:
		n += 1
	return day == start


def fee_lines(doc, plan, start, *, renewal: bool = False) -> list[tuple[str, float]]:
	"""(item, amount) of each of *plan*'s fees the invoice of *doc*'s period from *start* carries:
	Sign-up only on the customer's first membership of the plan, never on a renewal (the old
	registration fee rule); Every billing period on every invoice; Every term on the first invoice
	of each term (:func:`_starts_term`)."""
	out, first = [], None
	for fee in plan.get("fees") or []:
		if not fee.item or flt(fee.amount) <= 0:
			continue
		if fee.charge == SIGN_UP:
			if renewal:
				continue
			if first is None:
				first = _first_of_plan(doc)
			due = first
		elif fee.charge == EVERY_TERM:
			due = _starts_term(doc, start, term_months(terms_of(doc, plan)) or DEFAULT_TERM_MONTHS)
		else:
			due = fee.charge == EVERY_PERIOD
		if due:
			out.append((fee.item, flt(fee.amount)))
	return out


def sync_plan_item(plan) -> None:
	"""Point a plan's items at the membership accounts, deferred by day, and set their selling
	price from the plan. Item rows are written directly (an Item.save fills one company's default
	warehouse on every Item Default row and then refuses the others — setup/item_defaults)."""
	from ffl_core.setup import membership as setup

	months = period_months(plan)
	frappe.db.set_value("Item", plan.item, {"enable_deferred_revenue": 1, "no_of_months": months})
	for code in _fee_items(plan):
		frappe.db.set_value("Item", code, "enable_deferred_revenue", 1)
	codes = [plan.item, *_fee_items(plan)]
	for code in codes:
		_item_defaults(code, setup)
	_item_price(plan.item, plan.price)
	for fee in plan.get("fees") or []:
		if fee.item and flt(fee.amount) > 0:
			_item_price(fee.item, fee.amount)
	for code in codes:
		frappe.clear_document_cache("Item", code)


def _item_defaults(item_code: str, setup) -> None:
	from ffl_core.setup.item_defaults import set_item_default_accounts

	def accounts(company):
		deferred, income = setup.accounts(company)
		return deferred and income and {"income_account": income, "deferred_revenue_account": deferred}

	set_item_default_accounts(item_code, accounts)


def _item_price(item_code: str, rate) -> None:
	from ffl_core.item_hooks import _default_selling_price_list, selling_price_row

	price_list = _default_selling_price_list()
	if not price_list:
		return
	from ffl_core.open_price import release

	release(item_code)
	existing = selling_price_row(item_code, price_list)
	if existing:
		if flt(existing.price_list_rate) != flt(rate):
			frappe.db.set_value("Item Price", existing.name, "price_list_rate", flt(rate))
		return
	frappe.get_doc({"doctype": "Item Price", "item_code": item_code, "price_list": price_list,
		"price_list_rate": flt(rate)}).insert(ignore_permissions=True)


# ------------------------------------------------------------------ register guard


def refuse_on_pos_invoice(doc, method=None) -> None:
	"""POS Invoice validate: no membership item at the register (the merge at the register's
	close drops the service dates, and with them the whole day's merge)."""
	codes = {r.item_code for r in doc.get("items") or [] if r.item_code}
	if not codes or not frappe.db.count(PLAN):
		return
	hit = sorted(codes & plan_items())
	if hit:
		frappe.throw(_(POS_REFUSAL) + " " + _("Item: {0}").format(escape_html(", ".join(hit))),
			title=_("Membership item"))


# ------------------------------------------------------------------ sign-up


def _real_customer(customer: str) -> bool:
	from ffl_core.customer_profile import _system_customer_names

	if customer in _system_customer_names():
		return False
	return not frappe.db.exists("POS Profile", {"customer": customer})


def _default_company() -> str | None:
	return frappe.defaults.get_user_default("Company") \
		or frappe.db.get_single_value("Global Defaults", "default_company") \
		or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]


@frappe.whitelist(methods=["POST"])
def start_membership(customer: str, plan: str, auto_renew=None, term_months=None) -> dict:
	"""Start selling a membership: the customer's Pending membership of the plan (a Pending one
	already there is picked up again, with the new auto-renew choice).

	Args:
	    customer: Customer name (document id); not the walk-in customer.
	    plan: Membership Plan name; must be active.
	    auto_renew: 1 / 0; blank = the plan's default.
	    term_months: this membership's term in months; blank = the plan's. Not for a plan billed for
	        the whole term (its price is the term's).

	Returns:
	    The panel row of the membership ({name, plan, status, auto_renew, terms_template,
	    terms_state, ...}).
	"""
	frappe.only_for(COUNTER_ROLES)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer {0} not found.").format(escape_html(customer or "")))
	if not _real_customer(customer):
		frappe.throw(_("Pick the customer first: a membership cannot be sold to the walk-in customer."))
	p = frappe.db.get_value(PLAN, plan or "", ["name", "active", "auto_renew_default", "billing_period",
		"term_months"], as_dict=True)
	if not p:
		frappe.throw(_("Membership plan {0} not found.").format(escape_html(plan or "")))
	if not p.active:
		frappe.throw(_("{0} is switched off and cannot be sold.").format(escape_html(p.name)))
	term = cint(p.term_months)
	if term_months not in (None, "") and cint(term_months) != term:
		if p.billing_period == WHOLE_TERM:
			frappe.throw(_("{0} is billed for the whole {1}-month term at its price. Sell another plan for another "
				"term.").format(escape_html(p.name), term), title=_("Term"))
		term = check_term(p.billing_period, term_months)
	terms = frappe._dict(billing_period=p.billing_period, term_months=term)
	check_eligible(customer, p.name, nowdate())
	renew = cint(p.auto_renew_default) if auto_renew in (None, "") else cint(auto_renew)
	if is_committed(terms):
		if auto_renew not in (None, "") and not renew:
			frappe.throw(_("{0} is a {1}-month commitment billed {2}, and it renews automatically. Sell it with "
				"auto-renew on and save the card on the terminal.").format(escape_html(p.name),
				term, _(p.billing_period).lower()), title=_("Auto-renew"))
		renew = 1
	# Two screens selling the same plan to the same customer serialize on the customer.
	frappe.db.get_value("Customer", customer, "name", for_update=True)
	live = frappe.db.get_value(DOCTYPE, {"customer": customer, "plan": p.name, "status": ("in", LIVE)},
		["name", "status"], as_dict=True)
	if live and live.status != PENDING:
		frappe.throw(_("{0} already has a {1} membership of {2} ({3}).").format(escape_html(customer),
			_(live.status), escape_html(p.name), live.name), title=_("Already a member"))
	shared = _shared_membership(customer, p.name)
	if shared:
		frappe.throw(_("{0} is a member of {1}'s {2} membership ({3}). Remove them from it first.").format(
			escape_html(customer), escape_html(shared.holder_name or shared.holder), escape_html(p.name), shared.name),
			title=_("Already a member"))
	if live:
		doc = frappe.get_doc(DOCTYPE, live.name)
		doc.update({"auto_renew": renew, "term_months": term})
	else:
		doc = frappe.get_doc({"doctype": DOCTYPE, "customer": customer, "plan": p.name, "status": PENDING,
			"auto_renew": renew, "term_months": term, "company": _default_company()})
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	return _row(doc)


def _terms_state(doc, template: str | None) -> str | None:
	if not template:
		return None
	from ffl_core.agreements import agreement_status

	return agreement_status(doc.customer, template, reference=(DOCTYPE, doc.name))["state"]


def _first_of_plan(doc) -> bool:
	"""No other membership of this customer in this plan ever started (was paid)."""
	return not frappe.db.exists(DOCTYPE, {"customer": doc.customer, "plan": doc.plan,
		"name": ("!=", doc.name), "start_date": ("is", "set")})


@frappe.whitelist(methods=["POST"])
def invoice_membership(membership: str) -> dict:
	"""Build and submit the Pending membership's first Sales Invoice (or hand back the unpaid one
	already made), after the plan's terms are signed. The counter takes payment against it.

	Args:
	    membership: Membership name (Pending).

	Returns:
	    {sales_invoice, outstanding, customer, auto_renew}.
	"""
	frappe.only_for(COUNTER_ROLES)
	name = frappe.db.get_value(DOCTYPE, membership or "", "name", for_update=True)
	if not name:
		frappe.throw(_("Membership {0} not found.").format(escape_html(membership or "")))
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.status != PENDING:
		frappe.throw(_("{0} is {1}, not waiting for its first payment.").format(doc.name, _(doc.status)))
	plan = frappe.get_doc(PLAN, doc.plan)
	if not plan.active:
		frappe.throw(_("{0} is switched off and cannot be sold.").format(escape_html(plan.name)))
	check_eligible(doc.customer, plan.name, nowdate())
	state = _terms_state(doc, plan.terms_template)
	if state is not None and state not in ("signed", "expiring"):
		frappe.throw(_("{0} has not signed {1} for this membership yet.").format(
			escape_html(doc.customer_name or doc.customer), escape_html(plan.terms_template)),
			title=_("Terms not signed"))
	row = _unpaid_row(doc)
	if not row:
		si = _make_invoice(doc, plan, getdate(nowdate()))
		row = doc.append("invoices", {"sales_invoice": si.name, "period_start": si.items[0].service_start_date,
			"period_end": si.items[0].service_end_date, "status": UNPAID})
		doc.flags.via_membership = True
		doc.save(ignore_permissions=True)
	return {"sales_invoice": row.sales_invoice, "customer": doc.customer, "auto_renew": cint(doc.auto_renew),
		"outstanding": flt(frappe.db.get_value("Sales Invoice", row.sales_invoice, "outstanding_amount"))}


def _unpaid_row(doc):
	for row in doc.get("invoices") or []:
		if row.status == UNPAID and frappe.db.get_value("Sales Invoice", row.sales_invoice, "docstatus") == 1:
			return row
	return None


def _make_invoice(doc, plan, start, *, end=None, posting=None, renewal=False, unattended=False):
	"""The submitted Sales Invoice for one period from *start* (to *end*, default
	:func:`period_end`), posted on *posting* (default *start*): the plan line, plus the plan's fees
	due on it (:func:`fee_lines`). Every line carries service dates and the membership accounts, so
	ERPNext defers it day by day: the period's, except a Sign-up only or Every term fee of a
	committed membership (a year billed monthly), which is earned over the whole term (cpa: ASC
	606-10-55-51, a material right over the term, not the first month). A renewal
	invoice sends no receipt on submit: the card may yet decline it (:func:`settle` sends it once
	paid). *unattended*: the saved card is charged without the customer here, so an agreement they
	have not signed does not refuse it."""
	from ffl_core.api.manual_order import _apply_default_tax_template
	from ffl_core.setup import membership as setup

	company = doc.company or _default_company()
	deferred, income = setup.accounts(company)
	if not (deferred and income):
		frappe.throw(_("{0} has no accounts for memberships yet. Ask whoever runs the server to run a migrate, then "
			"try again.").format(
			escape_html(company)))
	end = getdate(end) if end else period_end(start, plan)
	posting = getdate(posting) if posting else getdate(start)
	lines = [(plan.item, flt(plan.price)), *fee_lines(doc, plan, start, renewal=renewal)]
	si = frappe.new_doc("Sales Invoice")
	si.update({"customer": doc.customer, "company": company, "posting_date": posting, "set_posting_time": 1,
		"due_date": posting})
	for item_code, rate in lines:
		si.append("items", {"item_code": item_code, "qty": 1, "rate": rate})
	if not cint(frappe.db.get_value("Customer", doc.customer, "is_tax_exempt")):
		_apply_default_tax_template(si, company)
	si.set_missing_values()
	# Pinned after set_missing_values, which fills item details from the Item and its price.
	term_items, term_end = _term_fee_items(doc, plan, start)
	for row, (code, rate) in zip(si.items, lines):
		row.update({"qty": 1, "rate": rate, "price_list_rate": rate, "enable_deferred_revenue": 1,
			"service_start_date": start, "service_end_date": term_end if code in term_items else end,
			"deferred_revenue_account": deferred, "income_account": income})
	si.due_date = posting
	si.flags.ignore_permissions = True
	si.flags.ffl_defer_agreements = unattended
	si.flags.ffl_no_destination = True  # served in the store, so taxed here (interstate_tax)
	# The plan's own price: never a lowered one for the manager price approval to ask about.
	mark_system_priced(si)
	si.insert()
	suppressed = frappe.flags.get("ffl_suppress_sale_receipt")
	if renewal:
		frappe.flags.ffl_suppress_sale_receipt = True
	try:
		si.submit()
	finally:
		frappe.flags.ffl_suppress_sale_receipt = suppressed
	si.db_set("shipping_address_name", None, update_modified=False)  # ERPNext's auto-fill
	return si


def _term_fee_items(doc, plan, start) -> tuple[set, object]:
	"""The fee items earned over the whole term on the invoice from *start* (Sign-up only and Every
	term fees of a committed membership), and that term's last day; (empty, None) otherwise. The
	term is counted from the start date, or from *start* for a first or rejoining invoice."""
	terms = terms_of(doc, plan)
	if not is_committed(terms):
		return set(), None
	items = {f.item for f in plan.get("fees") or [] if f.item and f.charge in (SIGN_UP, EVERY_TERM)}
	if not items:
		return set(), None
	anchor = start if not doc.get("start_date") or doc.status == SUSPENDED else doc.start_date
	return items, _anchored(anchor, terms.term_months, start)[1]


# ------------------------------------------------------------------ payment → Active


def saved_card_usage(sales_invoice: str) -> str | None:
	"""``RECURRING`` when *sales_invoice* is a membership invoice and the membership renews
	automatically (the card it saves is charged every period), else None (the default)."""
	row = frappe.db.sql(f"""select m.auto_renew from `tab{INVOICE_ROW}` r join `tab{DOCTYPE}` m on m.name = r.parent
		where r.parenttype = %s and r.sales_invoice = %s limit 1""", (DOCTYPE, sales_invoice or ""), as_dict=True)
	return RECURRING if row and cint(row[0].auto_renew) else None


def activate_paid_memberships(doc, method=None) -> None:
	"""Payment Entry on_submit: a membership waiting for this invoice's payment turns Active once
	the invoice owes nothing. Never blocks the payment (a card may already be charged): a failure
	is logged and the Memberships panel activates it on its next look (:func:`get_memberships`)."""
	for name in _memberships_paid_by(doc, UNPAID):
		try:
			frappe.db.savepoint("membership_activation")
			settle(name)
		except Exception:
			frappe.db.rollback(save_point="membership_activation")
			frappe.log_error(title=f"Membership {name} not activated on payment", message=frappe.get_traceback())


def reopen_unpaid_memberships(doc, method=None) -> None:
	"""Payment Entry on_cancel: a membership whose invoice owes money again loses what that payment
	gave it (:func:`_take_back`). Never blocks the cancel: a failure is logged."""
	for name in _memberships_paid_by(doc, PAID):
		try:
			frappe.db.savepoint("membership_reopen")
			_take_back(name, getdate(doc.creation))
		except Exception:
			frappe.db.rollback(save_point="membership_reopen")
			frappe.log_error(title=f"Membership {name} not updated on a cancelled payment",
				message=frappe.get_traceback())


def _memberships_paid_by(payment, row_status: str) -> set[str]:
	"""The memberships with an invoice in *row_status* among those *payment* (a Payment Entry) pays."""
	invoices = [r.reference_name for r in payment.get("references") or []
		if r.reference_doctype == "Sales Invoice" and r.reference_name]
	if not invoices:
		return set()
	return set(frappe.get_all(INVOICE_ROW, filters={"parenttype": DOCTYPE, "sales_invoice": ("in", invoices),
		"status": row_status}, pluck="parent"))


def _take_back(membership: str, booked_on=None) -> bool:
	"""Undo :func:`settle` for the invoices that owe money again: their rows turn Unpaid. When one of
	them paid for the current period, the membership goes back to the last period still paid (Past
	Due within the plan's grace, else Suspended), or to Pending when none is. Each row notes the last
	day the member was served on it, for :func:`_credit_unserved`; a payment booked (*booked_on*) and
	cancelled the same day, a slip of the counter, leaves that note as it was. True when this call
	changed anything."""
	if not frappe.db.get_value(DOCTYPE, membership, "name", for_update=True):
		return False
	doc = frappe.get_doc(DOCTYPE, membership)
	reopened = []
	for row in doc.get("invoices") or []:
		if row.status != PAID:
			continue
		si = frappe.db.get_value("Sales Invoice", row.sales_invoice, ["docstatus", "outstanding_amount"], as_dict=True)
		if si and si.docstatus == 1 and flt(si.outstanding_amount) > 0.01:
			row.status = UNPAID
			reopened.append(row)
	if not reopened:
		return False
	current = next((r for r in reopened if doc.current_period_end
		and getdate(r.period_end) == getdate(doc.current_period_end)), None)
	if current and doc.status in (ACTIVE, PAST_DUE, SUSPENDED):
		_back_to_last_paid(doc, _("The payment for {0} was cancelled, so it is unpaid again.").format(current.sales_invoice))
	today = getdate(nowdate())
	if booked_on != today:
		# Benefits go on through the grace of a Past Due membership, and end today otherwise.
		stopped = getdate(doc.grace_until) if doc.status == PAST_DUE and doc.grace_until else today
		for row in reopened:
			# Another period is still paid for and running: this one, and a fee billed with it, was served whole.
			row.served_until = min(stopped, getdate(row.period_end)) if current else _last_service_day(row.sales_invoice)
	_save(doc)
	return True


def _last_service_day(sales_invoice: str):
	return frappe.db.get_value("Sales Invoice Item", {"parent": sales_invoice}, [{"MAX": "service_end_date"}])


def _back_to_last_paid(doc, message: str) -> None:
	"""Put *doc* on the last period still paid, its status by the plan's grace from there; Pending with none."""
	paid = sorted((r for r in doc.invoices if r.status == PAID), key=lambda r: getdate(r.period_start))
	doc.grace_until = None
	if not paid:
		doc.update({"status": PENDING, "start_date": None, "current_period_start": None, "current_period_end": None,
			"last_charge_status": message})
	else:
		doc.update({"current_period_start": paid[-1].period_start, "current_period_end": paid[-1].period_end})
		if getdate(doc.start_date) > getdate(doc.current_period_start):
			# It was a rejoin: renewals count again from the start of the unbroken run before it.
			first = len(paid) - 1
			while first and getdate(paid[first].period_start) == getdate(add_days(paid[first - 1].period_end, 1)):
				first -= 1
			doc.start_date = paid[first].period_start
		if doc.status == PAST_DUE:
			doc.status = ACTIVE                      # its grace is counted again, from the restored period
		_fail(doc, frappe.get_cached_doc(PLAN, doc.plan), getdate(nowdate()), message)
	_set_term(doc)


def settle(membership: str) -> bool:
	"""Apply the payments that came in: every unpaid invoice row whose invoice now owes nothing turns
	Paid. A Pending membership turns Active on its first invoice; a renewal invoice moves the
	period to the one it paid for (from the original due date — never shifted), turns the
	membership Active again and clears its grace, and its receipt goes out (the renewal invoice
	sent none on submit). A suspended membership, or a sign-up whose payment was cancelled, that pays
	only after the invoice's period is over ends up Suspended: the months since are not billed.
	An invoice a credit note cleared without any payment is not a paid one: its row turns Cancelled, a
	renewal moves nothing and a sign-up ends there (cpa: the sale never was). Idempotent; True when
	this call changed anything."""
	if not frappe.db.get_value(DOCTYPE, membership, "name", for_update=True):
		return False
	doc = frappe.get_doc(DOCTYPE, membership)
	changed = False
	receipts = []
	for row in doc.get("invoices") or []:
		if row.status != UNPAID:
			continue
		si = frappe.db.get_value("Sales Invoice", row.sales_invoice, ["docstatus", "outstanding_amount"], as_dict=True)
		if not si or si.docstatus != 1 or flt(si.outstanding_amount) > 0.01:
			continue
		changed = True
		note = _credit_notes(row.sales_invoice)
		if note and _received(row.sales_invoice) <= 0.01:
			today = getdate(nowdate())
			_stop_service([row.sales_invoice], today)
			row.status, row.credit_note = CANCELLED, note[0].name
			if doc.status == PENDING:
				doc.update({"status": CANCELLED, "auto_renew": 0, "cancelled_on": today, "cancelled_by": note[0].owner,
					"cancel_reason": _("Invoice {0} was credited by {1} before it was paid.").format(
						row.sales_invoice, note[0].name)})
			continue
		row.status = PAID
		# lazy: a sign-up first paid after its period still turns Active; drop the cancelled-payment test to stop that.
		late = getdate(row.period_end) < getdate(nowdate()) and (doc.status == SUSPENDED
			or (doc.status == PENDING and _payment_cancelled(row.sales_invoice)))
		if doc.status == PENDING:
			_activate(doc, row)
		elif doc.status in (ACTIVE, PAST_DUE, SUSPENDED) and (not doc.current_period_end
				or getdate(row.period_end) > getdate(doc.current_period_end)):
			if doc.current_period_end and getdate(row.period_start) > getdate(add_days(doc.current_period_end, 1)):
				doc.start_date = row.period_start      # a rejoin after suspension: renewals count from here
			doc.update({"status": ACTIVE, "current_period_start": row.period_start, "current_period_end": row.period_end,
				"grace_until": None, "last_charge_status": _("Renewed: {0} paid").format(row.sales_invoice)})
			if cint(doc.auto_renew) and not _usable_card(doc.saved_card, doc.customer):
				doc.saved_card = _card_saved_by(row.sales_invoice, doc.customer) or doc.saved_card
			receipts.append(row.sales_invoice)
		if late:
			doc.update({"status": SUSPENDED, "last_charge_status": _("{0} is paid, but its period ended {1}. Click "
				"Take payment to start a new period.").format(row.sales_invoice, _fmt(row.period_end))})
	if not changed:
		return False
	_set_term(doc)
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	if receipts:
		from ffl_core.receipts import send_sale_receipt

		for name in receipts:
			send_sale_receipt(frappe.get_doc("Sales Invoice", name))
	return True


def _credit_notes(sales_invoice: str) -> list:
	"""The submitted credit notes against *sales_invoice* ({name, owner, total}), latest first."""
	return [frappe._dict(name=r.name, owner=r.owner, total=-flt(r.rounded_total or r.grand_total)) for r in frappe.get_all(
		"Sales Invoice", filters={"return_against": sales_invoice, "is_return": 1, "docstatus": 1},
		fields=["name", "owner", "rounded_total", "grand_total"], order_by="creation desc")]


def _received(sales_invoice: str) -> float:
	"""The money received on *sales_invoice*: payments and journals less what was given back. A
	credit note set against it, by itself or by reconciling, and a write-off are not money."""
	return -flt(frappe.db.sql("""select sum(p.amount) from `tabPayment Ledger Entry` p
		left join `tabJournal Entry` j on p.voucher_type = 'Journal Entry' and j.name = p.voucher_no
		where p.against_voucher_type = 'Sales Invoice' and p.against_voucher_no = %s and p.delinked = 0
			and p.voucher_type in ('Payment Entry', 'Journal Entry')
			and ifnull(j.voucher_type, '') not in ('Credit Note', 'Write Off Entry')""", sales_invoice)[0][0])


def _activate(doc, row) -> None:
	"""A Pending membership's first invoice is paid: Active from its period, with the card the
	charge saved (no card saved → auto-renew off: a renewal with no card would only fail)."""
	doc.update({"status": ACTIVE, "start_date": row.period_start, "current_period_start": row.period_start,
		"current_period_end": row.period_end, "last_charge_status": _("Paid {0}").format(row.sales_invoice)})
	if cint(doc.auto_renew):
		card = _card_saved_by(row.sales_invoice, doc.customer) \
			or (doc.saved_card if _usable_card(doc.saved_card, doc.customer) else None)
		if card:
			doc.saved_card = card
		elif is_committed(terms_of(doc)):
			# A commitment keeps renewing: with no card its next charge fails and the membership shows
			# under Needs attention (Take payment at the counter), rather than lapsing unseen.
			doc.last_charge_status = _("{0} was paid without saving a card, so the next charge cannot go through. Take it at "
				"the counter, or save a card.").format(row.sales_invoice)
		else:
			doc.auto_renew = 0
			doc.last_charge_status = _("{0} was paid without saving a card, so auto-renew is off.").format(
				row.sales_invoice)


def use_saved_card(sales_invoice: str, card: str) -> None:
	"""A card was just saved while paying *sales_invoice* (payments/saved_cards.py): the membership
	that invoice belongs to renews on it from now on, also when its old card is still on file.
	Called once, as the card is saved, so a card picked afterwards (:func:`change_card`) stays."""
	name = frappe.db.get_value(INVOICE_ROW, {"parenttype": DOCTYPE, "sales_invoice": sales_invoice}, "parent")
	customer = name and frappe.db.get_value(DOCTYPE, {"name": name, "auto_renew": 1, "status": ("in", LIVE)}, "customer")
	if customer and _usable_card(card, customer):
		frappe.db.set_value(DOCTYPE, name, "saved_card", card)


def _card_saved_by(sales_invoice: str, customer: str) -> str | None:
	"""The recurring-use card the invoice's terminal charge saved, if any."""
	if not frappe.db.exists("DocType", "Card Terminal Payment"):
		return None
	for card in frappe.get_all("Card Terminal Payment", filters={"sales_invoice": sales_invoice,
			"status": "CHARGED", "save_card": 1, "saved_card": ("is", "set")}, pluck="saved_card",
			order_by="creation desc"):
		if _usable_card(card, customer):
			return card
	return None


def _usable_card(card: str | None, customer: str) -> bool:
	if not card or not frappe.db.exists("DocType", "Saved Card"):
		return False
	row = frappe.db.get_value("Saved Card", card, ["customer", "status", "usage"], as_dict=True)
	return bool(row and row.customer == customer and row.status == "Active" and row.usage == RECURRING)


# ------------------------------------------------------------------ the panel


def _card_summary(card: str | None) -> str:
	if not card or not frappe.db.exists("DocType", "Saved Card"):
		return ""
	return frappe.db.get_value("Saved Card", card, "card_summary") or card


def _row(doc) -> dict:
	plan = frappe.db.get_value(PLAN, doc.plan, ["price", "billing_period", "term_months", "terms_template",
		"max_members"],
		as_dict=True) or frappe._dict()
	renewing = doc.status in (ACTIVE, PAST_DUE) and renews(doc)
	unpaid = _unpaid_row(doc) if doc.status in LIVE else None
	overdue = doc.status in (ACTIVE, PAST_DUE, SUSPENDED) and bool(doc.current_period_end) \
		and getdate(doc.current_period_end) < getdate(nowdate())
	places = member_places(doc, plan.max_members)
	return {"needs_verification": _needs_verification(doc, plan, overdue),
		"members": [{"customer": r.customer, "customer_name": r.customer_name or r.customer,
			"relationship": r.relationship, "added_on": r.added_on} for r in doc.get("members") or []],
		"max_members": cint(plan.max_members) or 1, "people": people_on(doc), "places_left": max(0, places - len(doc.get("members") or [])),
		"can_add_member": doc.status in LIVE and places > len(doc.get("members") or []),
		"grace_until": doc.grace_until, "overdue": overdue, "can_retry": overdue
		and not cint(doc.cancel_at_period_end) and _chargeable(doc),
		"charge_waiting": bool(unpaid) and _charge_waiting(unpaid.sales_invoice),
		"can_refund": bool(_running_invoices(doc, getdate(nowdate()))),
		"name": doc.name, "plan": doc.plan, "status": doc.status, "price": flt(plan.price),
		"billing_period": plan.billing_period, "term_months": cint(doc.get("term_months")),
		"plan_term_months": cint(plan.term_months), "needs_card": _needs_card(doc),
		"committed": is_committed(terms_of(doc, plan)), "term_start": doc.get("term_start"), "term_end": doc.get("term_end"),
		"cancel_at_term_end": cint(doc.get("cancel_at_term_end")), "start_date": doc.start_date,
		"current_period_start": doc.current_period_start, "current_period_end": doc.current_period_end,
		# An overdue renewal has no "next charge" to show: its date has passed (the row says what is owed).
		"next_charge_date": add_days(doc.current_period_end, 1) if renewing and doc.current_period_end
			and not overdue else None,
		"auto_renew": cint(doc.auto_renew), "saved_card": doc.saved_card, "card_summary": _card_summary(doc.saved_card),
		"cancel_at_period_end": cint(doc.cancel_at_period_end), "last_charge_status": doc.last_charge_status,
		"terms_template": plan.terms_template, "terms_state": _terms_state(doc, plan.terms_template)
			if doc.status == PENDING else None,
		"unpaid_invoice": unpaid.sales_invoice if unpaid else None,
		"outstanding": flt(frappe.db.get_value("Sales Invoice", unpaid.sales_invoice, "outstanding_amount"))
			if unpaid else 0}


def _needs_card(doc) -> bool:
	"""A running membership that renews with no card it can be charged on: its next charge is taken
	at the counter, where the payment can save the card (:func:`invoice_renewal`)."""
	return doc.status in (ACTIVE, PAST_DUE, SUSPENDED) and bool(cint(doc.auto_renew)) \
		and not _usable_card(doc.saved_card, doc.customer)


def _needs_verification(doc, plan, overdue: bool) -> list[str]:
	"""The categories the next step waits on: a Pending sign-up's plan, or an overdue renewal's
	with no fallback plan, unverified today. [] when nothing waits on a verification."""
	from ffl_core.verification import missing

	if doc.status == PENDING or (overdue and not frappe.db.get_value(PLAN, doc.plan, "fallback_plan")):
		return missing(doc.customer, doc.plan, nowdate())
	return []


def _with_eligibility(plans: list) -> list:
	from ffl_core.verification import plan_categories

	for p in plans:
		p.eligibility = plan_categories(p.name)
	return plans


@frappe.whitelist()
def get_memberships(customer: str) -> dict:
	"""A customer's memberships and the plans on sale, for the Customer form's Memberships panel.
	A membership whose invoice has since been paid another way is settled here.

	Args:
	    customer: Customer name (document id).

	Returns:
	    {plans: [{name, price, billing_period, term_months, committed, fees: [{label, amount, charge}],
	    auto_renew_default, terms_template, eligibility: the verification categories it asks for (any one)}], memberships: [panel rows, live first; a row says whether its renewal is
	    overdue, can be retried on the card, or has a card charge waiting, and ``can_refund``: ending it today can give money back], cards: the customer's active
	    recurring-use saved cards [{name, card_summary}], can_cancel: whether the caller may
	    cancel}. A row also lists its ``members`` [{customer, customer_name, relationship,
	    added_on}], ``max_members``, ``people`` (who shares it now, the holder included unless a
	    company), ``places_left`` and ``can_add_member``. ``relationships``: the Relationship choices. ``shared``: the
	    memberships the customer is a member of [{name, plan, status, holder, holder_name,
	    current_period_end, gives_benefits}]; ``family``: the customer's family (Family Of), offered
	    first when adding a member [{name, customer_name, relationship}].
	"""
	frappe.only_for(READ_ROLES)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	plans = _with_eligibility(frappe.get_all(PLAN, filters={"active": 1}, fields=["name", "price", "billing_period",
		"term_months", "auto_renew_default", "terms_template", "max_members"], order_by="plan_name asc"))
	_attach_fees(plans)
	for p in plans:
		p.committed = is_committed(p)
	names = frappe.get_all(DOCTYPE, filters={"customer": customer}, pluck="name", order_by="creation desc")
	rows = []
	for name in names:
		doc = frappe.get_doc(DOCTYPE, name)
		if doc.status in LIVE and _paid_since(doc) and _settle_quietly(name):
			doc.reload()
		rows.append(_row(doc))
	rows.sort(key=lambda r: r["status"] not in LIVE)
	cards = []
	if frappe.db.exists("DocType", "Saved Card"):
		cards = frappe.get_all("Saved Card", filters={"customer": customer, "status": "Active", "usage": RECURRING},
			fields=["name", "card_summary"], order_by="is_default desc, creation desc")
	shared = [_shared_row(name, customer) for name in frappe.get_all(MEMBER_ROW, filters={"customer": customer,
		"parenttype": DOCTYPE, "parentfield": "members"}, pluck="parent", order_by="creation desc")]
	return {"plans": plans, "memberships": rows, "shared": [r for r in shared if r], "cards": cards,
		"family": _family(customer) if any(r["can_add_member"] for r in rows) else [],
		"relationships": list(RELATIONSHIPS),
		"can_cancel": bool(set(frappe.get_roles()) & set(CUSTOMER_MANAGER_ROLES))}


def _paid_since(doc) -> bool:
	"""A lock-free look: does a membership's unpaid invoice owe nothing now?"""
	row = _unpaid_row(doc)
	return bool(row) and flt(frappe.db.get_value("Sales Invoice", row.sales_invoice, "outstanding_amount")) <= 0.01


def _settle_quietly(name: str) -> bool:
	"""The panel's catch-up activation. A write racing it (the same membership changed a moment
	ago) only means the panel shows it Pending until the next look; the read never fails."""
	try:
		frappe.db.savepoint("membership_panel_settle")
		return settle(name)
	except frappe.QueryDeadlockError:
		frappe.db.rollback(save_point="membership_panel_settle")
		return False


# ------------------------------------------------------------------ family and group members


def member_places(doc, max_members=None) -> int:
	"""How many members *doc* can have besides its holder: the plan's People per Membership less the
	holder's own place (a company holder takes none)."""
	if max_members is None:
		max_members = frappe.db.get_value(PLAN, doc.plan, "max_members")
	people = max(1, cint(max_members) or 1)
	company = frappe.db.get_value("Customer", doc.customer, "customer_type") == "Company"
	return people if company and people > 1 else people - 1


def people_on(doc, members: int | None = None) -> int:
	"""How many people share *doc*, counted as People per Membership counts them: the members, plus
	the holder unless the holder is a company."""
	if members is None:
		members = len(doc.get("members") or [])
	company = frappe.db.get_value("Customer", doc.customer, "customer_type") == "Company"
	return members + (0 if company else 1)


def _refuse_full(doc) -> None:
	people = cint(frappe.db.get_value(PLAN, doc.plan, "max_members")) or 1
	if people <= 1:
		frappe.throw(_("{0} is for one person.").format(escape_html(doc.plan)), title=_("Membership members"))
	frappe.throw(_("No place left: {0} is for {1} people.").format(escape_html(doc.plan), people),
		title=_("Membership members"))


def memberships_of(customer: str, statuses=None) -> list[str]:
	"""The memberships *customer* holds or is a member of (of *statuses*, else any), by name."""
	if not customer:
		return []
	cond, args = "", {"c": customer}
	if statuses:
		cond, args["s"] = " and m.status in %(s)s", tuple(statuses)
	return frappe.db.sql_list(f"""select m.name from `tabMembership` m where (m.customer = %(c)s or exists (
			select 1 from `tab{MEMBER_ROW}` r where r.parent = m.name and r.parenttype = '{DOCTYPE}'
				and r.parentfield = 'members' and r.customer = %(c)s)){cond}
		order by m.name""", args)


def _shared_membership(customer: str, plan: str, *, exclude: str | None = None, lock: bool = False):
	"""A live membership of *plan* that *customer* is a member of (not the holder), or None. *lock*:
	a locking read (the caller holds a lock that serializes these writes)."""
	try:
		rows = frappe.db.sql(f"""select m.name, m.customer as holder, m.customer_name as holder_name
			from `tab{MEMBER_ROW}` r join `tabMembership` m on m.name = r.parent
			where r.parenttype = '{DOCTYPE}' and r.parentfield = 'members' and r.customer = %(c)s
				and m.plan = %(p)s and m.status in %(s)s and m.name != %(x)s
			order by m.name limit 1{" for update" if lock else ""}""",
			{"c": customer, "p": plan, "s": LIVE, "x": exclude or ""}, as_dict=True)
	except frappe.QueryDeadlockError:
		_busy()
	return rows[0] if rows else None


def _busy():
	frappe.throw(_("This membership was just changed on another screen. Reload and try again."),
		frappe.TimestampMismatchError, title=_("Membership members"))


def _member_rows(name: str) -> list[str]:
	"""The members of *name* as committed: a locking read, under the membership's row lock."""
	try:
		return frappe.db.sql_list(f"""select customer from `tab{MEMBER_ROW}` where parent = %s
			and parenttype = '{DOCTYPE}' and parentfield = 'members' order by idx for update""", (name,))
	except frappe.QueryDeadlockError:
		_busy()


def _shared_row(name: str, customer: str) -> dict | None:
	m = frappe.db.get_value(DOCTYPE, name, ["name", "plan", "status", "customer", "customer_name", "grace_until",
		"current_period_end"], as_dict=True)
	if not m or m.status not in LIVE:
		return None
	return {"name": m.name, "plan": m.plan, "status": m.status, "holder": m.customer,
		"holder_name": m.customer_name or m.customer, "current_period_end": m.current_period_end,
		"gives_benefits": gives_benefits(m.status, m.grace_until, getdate(nowdate())) and not is_banned(customer)}


def _family(customer: str) -> list[dict]:
	"""The customer's family (``primary_customer``, one level), offered first when adding a member."""
	head = frappe.db.get_value("Customer", customer, "primary_customer") or customer
	rows = frappe.get_all("Customer", filters={"primary_customer": head, "name": ("!=", customer), "disabled": 0},
		fields=["name", "customer_name", "relationship"], order_by="customer_name asc", limit=50)
	if head != customer:
		rows.insert(0, frappe._dict(name=head, customer_name=frappe.db.get_value("Customer", head, "customer_name"),
			relationship=None))
	return [{"name": r.name, "customer_name": r.customer_name or r.name, "relationship": r.relationship}
		for r in rows]


def validate_members(doc) -> None:
	"""Membership.validate: who can be on a membership's members table. The capacity is checked when
	the table changes (a plan's places are never lowered under a membership's members)."""
	seen = set()
	for r in doc.get("members") or []:
		if r.customer == doc.customer:
			frappe.throw(_("{0} holds this membership and is not added as a member.").format(
				escape_html(doc.customer_name or doc.customer)), title=_("Membership members"))
		if r.customer in seen:
			frappe.throw(_("{0} is already a member.").format(escape_html(r.customer_name or r.customer)),
				title=_("Membership members"))
		seen.add(r.customer)
	before = doc.get_doc_before_save() if not doc.is_new() else None
	had = {r.customer for r in (before.get("members") or [])} if before else set()
	if seen - had and len(seen) > member_places(doc):
		_refuse_full(doc)


@frappe.whitelist(methods=["POST"])
def add_member(membership: str, customer: str, relationship: str | None = None) -> dict:
	"""Add a person to a family or group membership: they get its benefits (member prices, uses,
	the member badge) from now on, on their own customer record. The holder is still the one
	invoiced and charged.

	Args:
	    membership: Membership name (Pending, Active, Past Due or Suspended).
	    customer: The person to add (a Customer, not a company, not the walk-in customer).
	    relationship: How they are related to the holder: Spouse, Child, Parent, Sibling, Guest or
	        Other (the Customer form's Family choices); optional.

	Returns:
	    The membership's panel row.
	"""
	frappe.only_for(COUNTER_ROLES)
	doc = _locked(membership)
	if doc.status not in LIVE:
		frappe.throw(_("Membership {0} is {1}: it takes no new members.").format(doc.name, _(doc.status)))
	person = frappe.db.get_value("Customer", customer or "", ["name", "customer_name", "customer_type", "disabled"],
		as_dict=True, for_update=True)   # the same person added to two memberships at once serializes here
	if not person:
		frappe.throw(_("Customer {0} not found.").format(escape_html(customer or "")))
	frappe.has_permission("Customer", "read", doc=person.name, throw=True)
	if not _real_customer(person.name):
		frappe.throw(_("Pick a customer: the walk-in customer cannot be a member."))
	if cint(person.disabled):
		frappe.throw(_("{0} is disabled.").format(escape_html(person.customer_name or person.name)))
	if person.customer_type == "Company":
		frappe.throw(_("{0} is a company. Members are people: add each person as their own customer.").format(
			escape_html(person.customer_name or person.name)), title=_("Membership members"))
	current = _member_rows(doc.name)
	if current != [r.customer for r in doc.get("members") or []]:
		_busy()
	if person.name in current:
		return _row(doc)
	if len(current) >= member_places(doc):
		_refuse_full(doc)
	held = frappe.db.get_value(DOCTYPE, {"customer": person.name, "plan": doc.plan, "status": ("in", LIVE)}, "name")
	if held:
		frappe.throw(_("{0} has their own {1} membership ({2}).").format(
			escape_html(person.customer_name or person.name), escape_html(doc.plan), held), title=_("Already a member"))
	shared = _shared_membership(person.name, doc.plan, exclude=doc.name, lock=True)
	if shared:
		frappe.throw(_("{0} is already a member of {1}'s {2} membership ({3}).").format(
			escape_html(person.customer_name or person.name), escape_html(shared.holder_name or shared.holder),
			escape_html(doc.plan), shared.name), title=_("Already a member"))
	relationship = (relationship or "").strip() or None
	if relationship and relationship not in RELATIONSHIPS:
		frappe.throw(_("Pick a relationship: {0}.").format(", ".join(RELATIONSHIPS)))
	doc.append("members", {"customer": person.name, "customer_name": person.customer_name,
		"relationship": relationship, "added_on": nowdate(),
		"added_by": frappe.session.user})
	_save(doc)
	return _row(doc)


@frappe.whitelist(methods=["POST"])
def remove_member(membership: str, customer: str) -> dict:
	"""Take a person off a family or group membership. Their benefits end at once; their place is
	free for someone else. A sale already priced for them is refused at completion and priced again.

	Args:
	    membership: Membership name.
	    customer: The member to remove.

	Returns:
	    The membership's panel row.
	"""
	frappe.only_for(COUNTER_ROLES)
	doc = _locked(membership)
	if _member_rows(doc.name) != [r.customer for r in doc.get("members") or []]:
		_busy()
	rows = [r for r in doc.get("members") or [] if r.customer == customer]
	if not rows:
		frappe.throw(_("{0} is not a member of {1}.").format(escape_html(customer or ""), doc.name))
	for r in rows:
		doc.remove(r)
	_save(doc)
	doc.add_comment("Info", _("{0} removed from the members.").format(escape_html(rows[0].customer_name or customer)))
	return _row(doc)


# ------------------------------------------------------------------ renewal settings


def _locked(membership: str):
	name = frappe.db.get_value(DOCTYPE, membership or "", "name", for_update=True)
	if not name:
		frappe.throw(_("Membership {0} not found.").format(escape_html(membership or "")))
	doc = frappe.get_doc(DOCTYPE, name)
	frappe.has_permission("Customer", "read", doc=doc.customer, throw=True)
	return doc


def _check_card(doc, card: str) -> None:
	if not _usable_card(card, doc.customer):
		frappe.throw(_("{0} is not one of {1}'s cards saved for recurring charges. A card is saved when the "
			"customer pays for a membership with auto-renew on.").format(
			escape_html(card or ""), escape_html(doc.customer_name or doc.customer)), title=_("Card"))


@frappe.whitelist(methods=["POST"])
def set_auto_renew(membership: str, enabled) -> dict:
	"""Turn a membership's auto-renew on or off. On needs a card saved for recurring charges
	(the membership's own, else the customer's default one); a membership ending at period end
	is a manager's cancellation and stays off.

	Args:
	    membership: Membership name.
	    enabled: 1 to renew automatically, 0 not to.

	Returns:
	    The membership's panel row.
	"""
	frappe.only_for(COUNTER_ROLES)
	doc = _locked(membership)
	if doc.status in (CANCELLED, EXPIRED):
		frappe.throw(_("{0} has ended.").format(doc.name))
	on = cint(enabled)
	if not on and is_committed(terms_of(doc)) and _mid_term(doc):
		frappe.throw(_("{0} is committed until {1} and renews automatically until then. A manager can cancel it at "
			"the end of the term, or end it early.").format(
			doc.name, _fmt(doc.term_end)), title=_("Committed term"))
	if on and cint(doc.cancel_at_period_end):
		frappe.throw(_("{0} ends at the end of this period (cancelled by {1}). Sell a new membership after that.").format(
			doc.name, escape_html(doc.cancelled_by or "")))
	if on and doc.status != PENDING:
		card = doc.saved_card if _usable_card(doc.saved_card, doc.customer) else _default_recurring_card(doc.customer)
		if not card:
			frappe.throw(_("{0} has no card saved for recurring charges. Turn auto-renew on when you take the "
				"membership payment on the terminal.").format(
				escape_html(doc.customer_name or doc.customer)), title=_("No saved card"))
		doc.saved_card = card
	doc.auto_renew = on
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	return _row(doc)


def _mid_term(doc) -> bool:
	"""More of the current term is still to be billed after the current period (a Pending sign-up
	has its whole term ahead)."""
	if doc.status == PENDING:
		return True
	return bool(doc.get("term_end") and doc.get("current_period_end")
		and getdate(doc.current_period_end) < getdate(doc.term_end))


def _default_recurring_card(customer: str) -> str | None:
	if not frappe.db.exists("DocType", "Saved Card"):
		return None
	cards = frappe.get_all("Saved Card", filters={"customer": customer, "status": "Active", "usage": RECURRING},
		pluck="name", order_by="is_default desc, creation desc", limit=1)
	return cards[0] if cards else None


@frappe.whitelist(methods=["POST"])
def change_card(membership: str, saved_card: str) -> dict:
	"""Charge a membership's renewals to another of the customer's cards saved for recurring
	charges.

	Args:
	    membership: Membership name.
	    saved_card: Saved Card name: the customer's, active, saved for recurring charges.

	Returns:
	    The membership's panel row.
	"""
	frappe.only_for(COUNTER_ROLES)
	doc = _locked(membership)
	if doc.status in (CANCELLED, EXPIRED):
		frappe.throw(_("{0} has ended.").format(doc.name))
	_check_card(doc, saved_card)
	doc.saved_card = saved_card
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	return _row(doc)


# ------------------------------------------------------------------ cancel


@frappe.whitelist(methods=["POST"])
def cancel_membership(membership: str, reason: str, end_now=0, when: str | None = None,
		refund_amount=None) -> dict:
	"""Cancel a membership. By default it runs to the end of what it is paid for and is not renewed;
	a membership committed to a term (a year billed monthly) runs, and keeps being charged, to its
	term end. An unpaid invoice is voided; one paid once and unpaid again stays owed for the days
	served (:func:`_end_unpaid`). Ending it sooner is the manager's choice: ``when`` = period_end stops charging after
	the period already paid, now ends it today: the current invoice's deferred lines get today as
	their service stop date, so what is still deferred becomes income today. The invoice itself is
	never cancelled. Ending today needs the refund decided at the same time (cpa): ``refund_amount``
	(0 = nothing given back, the reason says why) makes a credit note dated today, before any
	month-end books what is left; it stands on the customer's account until it is paid out.
	Nothing is charged for ending a term early.

	Args:
	    membership: Membership name (Active, Past Due or Suspended).
	    reason: Why (kept on the membership).
	    end_now: 1 to end it today (the same as when = now).
	    when: term_end / period_end / now; blank = term_end for a committed membership mid-term,
	        else period_end.
	    refund_amount: with now, required: the amount given back, tax included (0 for none).

	Returns:
	    The membership's panel row.
	"""
	frappe.only_for(CUSTOMER_MANAGER_ROLES)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why the membership is cancelled."))
	doc = _locked(membership)
	if doc.status not in (ACTIVE, PAST_DUE, SUSPENDED):
		frappe.throw(_("{0} is {1}. Only a running membership can be cancelled.").format(
			doc.name, _(doc.status)))
	when = END_NOW if cint(end_now) else (when or "").strip()
	if when and when not in (END_AT_TERM, END_AT_PERIOD, END_NOW):
		frappe.throw(_("When must be one of: {0}.").format(", ".join((END_AT_TERM, END_AT_PERIOD, END_NOW))))
	if when == END_NOW and refund_amount in (None, ""):
		frappe.throw(_("Say how much is refunded today (0 for nothing)."), title=_("Refund"))
	refund = flt(refund_amount)
	if refund < 0:
		frappe.throw(_("The refund cannot be negative."))
	term_left = is_committed(terms_of(doc)) and doc.status != SUSPENDED and _mid_term(doc)
	if not when:
		when = END_AT_TERM if term_left else END_AT_PERIOD
	if when == END_AT_TERM and not term_left:
		when = END_AT_PERIOD                         # the term ends with this period anyway
	today = getdate(nowdate())
	running = _running_invoices(doc, today) if when == END_NOW else []
	if when == END_NOW and refund > 0:
		_check_refund(doc, running, refund)                # before anything changes
	doc.update({"cancelled_on": today, "cancelled_by": frappe.session.user, "cancel_reason": reason[:1000]})
	if when == END_AT_TERM:
		# Charged as agreed to the term end, then nothing renews (close_ended_memberships).
		doc.cancel_at_term_end = 1
	else:
		_void_open_renewals(doc, reason)
		doc.update({"auto_renew": 0, "cancel_at_term_end": 0})
		if when == END_NOW:
			_stop_service(running, today)
			note = _refund_note(doc, running, refund, reason, today)
			if note:
				doc.cancel_reason = _("{0} (refund {1}: {2})").format(reason, fmt_money(refund), note)[:1000]
			doc.status = CANCELLED
			doc.cancel_at_period_end = 0
		else:
			doc.cancel_at_period_end = 1
			if doc.current_period_end and getdate(doc.current_period_end) < today:
				doc.status = CANCELLED
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	return _row(doc)


def _void_open_renewals(doc, reason: str) -> None:
	"""Cancelling a membership with an invoice nobody paid: that invoice goes too
	(:func:`_end_unpaid`). Refused while money or a card charge touched the one still to run; an older
	one like that stays owed as it is."""
	for row in doc.get("invoices") or []:
		if row.status != UNPAID or row.credit_note:      # credited: an earlier cancel settled it
			continue
		si = frappe.get_doc("Sales Invoice", row.sales_invoice)
		if si.docstatus != 1:
			continue
		if row.period_end and doc.current_period_end and getdate(row.period_end) <= getdate(doc.current_period_end) \
				and (_touched(si) or (not row.served_until and _payment_cancelled(si.name))):
			# The second: its payment was cancelled before served_until was kept (2.5.0), and that time was given.
			continue
		if _touched(si):
			frappe.throw(_("{0} has a payment or a card charge on it. Finish the payment or resolve the card charge "
				"before you cancel the membership.").format(si.name))
		_end_unpaid(row, si, reason)


def _end_unpaid(row, si, reason: str) -> None:
	"""The membership ends with *si* unpaid (cpa members-12). Never paid: the invoice is voided whole,
	its row turns Cancelled. Paid once and the payment cancelled (``served_until``): the days served
	stay owed and the rest is credited; the row stays Unpaid, so a later payment still settles it."""
	if row.served_until:
		kept, row.credit_note = _credit_unserved(si, getdate(row.served_until), reason)
		if kept:
			frappe.msgprint(_("Invoice {0} still has {1} to pay, for the time the membership ran.").format(
				si.name, fmt_money(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"),
					currency=si.currency)), title=_("Still owed"))
			return
	else:
		row.credit_note = void_invoice(si, reason)
	row.status = CANCELLED


def _credit_unserved(si, served_until, reason: str) -> tuple[bool, str | None]:
	"""Credit the days of *si* after *served_until* (or after today, when that is earlier): each line
	by its own service dates, both ends counted, its tax with it. The credit note is dated today,
	books straight to income (:func:`book_refunds_at_once`) and settles *si*; what is still deferred
	becomes income today, so the income left is that of the days served. Returns (whether anything
	stays owed, the credit note). Nothing served: the invoice is voided whole."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	today = getdate(nowdate())
	last, credit, kept = min(served_until, today), {}, 0
	for item in si.items:
		net = flt(item.net_amount)
		if not (item.service_start_date and item.service_end_date):
			keep = net
		else:
			start, end = getdate(item.service_start_date), getdate(item.service_end_date)
			days = (end - start).days + 1
			keep = flt(net * max(0, min((last - start).days + 1, days)) / days, 2)
		kept += keep
		credit[item.name] = flt((net - keep) / net) if net else 0
	if not kept:
		return False, void_invoice(si, reason)
	if not any(credit.values()):
		return True, None
	_stop_service([si.name], today)
	ret = make_sales_return(si.name)
	ret.items = [item for item in ret.items if credit.get(item.sales_invoice_item)]
	for item in ret.items:
		item.rate = flt(flt(item.rate) * credit[item.sales_invoice_item], item.precision("rate"))
		item.price_list_rate = item.rate
	mark_system_priced(ret)
	return True, _settle_with(ret, today, _("Unserved time of unpaid membership invoice {0}: {1}").format(si.name, reason))


def _running_invoices(doc, day) -> list[str]:
	"""The paid invoices with deferred lines still running on *day* (the current period's, and a
	term-long fee billed earlier), latest first."""
	found = []
	for row in reversed(doc.get("invoices") or []):
		if row.status != PAID:
			continue
		lines = frappe.get_all("Sales Invoice Item", filters={"parent": row.sales_invoice,
			"enable_deferred_revenue": 1, "service_start_date": ("<=", day), "service_end_date": (">=", day)},
			fields=["service_stop_date"])
		if any(not r.service_stop_date for r in lines):
			found.append(row.sales_invoice)
	return found


def _stop_service(invoices: list[str], day) -> None:
	"""Set *day* as the service stop date on the deferred lines of *invoices* still running on it;
	ERPNext then books what is left deferred to income on that day."""
	for name in invoices:
		si = frappe.get_doc("Sales Invoice", name)
		for item in si.items:
			if cint(item.enable_deferred_revenue) and not item.service_stop_date \
					and getdate(item.service_start_date) <= day <= getdate(item.service_end_date):
				item.service_stop_date = day
		si.flags.ignore_permissions = True
		si.save()


def _check_refund(doc, invoices: list[str], amount: float) -> float:
	"""Refuse a refund with no running paid invoice to go against, or more than the latest one came
	to. Returns that invoice's total."""
	if not invoices:
		frappe.throw(_("{0} has no paid invoice running today to refund against.").format(doc.name))
	si = frappe.db.get_value("Sales Invoice", invoices[0], ["name", "rounded_total", "grand_total"], as_dict=True)
	total = flt(si.rounded_total or si.grand_total)
	if amount > total + 0.005:
		frappe.throw(_("The refund ({0}) is more than {1} came to ({2}).").format(
			fmt_money(amount), si.name, fmt_money(total)), title=_("Refund"))
	return total


def _refund_note(doc, invoices: list[str], amount: float, reason: str, day) -> str | None:
	"""The credit note for what is given back when a membership ends today, posted today against
	the latest of *invoices* (scaled across its lines, so its tax is reversed in proportion; never
	deferred: :func:`book_refunds_at_once`). It leaves a credit on the customer's account, the
	refund owed until it is paid out (cpa: no separate account). None for nothing given back."""
	if amount <= 0:
		return None
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	si = frappe.get_doc("Sales Invoice", invoices[0])
	total = _check_refund(doc, invoices, amount)
	ret = make_sales_return(si.name)
	factor = amount / total if total else 0
	for item in ret.items:
		item.rate = flt(flt(item.rate) * factor, item.precision("rate"))
		item.price_list_rate = item.rate
	ret.update({"set_posting_time": 1, "posting_date": day,
		"remarks": _("Refund on ending membership {0}: {1}").format(doc.name, reason)[:1000]})
	ret.flags.ignore_permissions = True
	mark_system_priced(ret)
	ret.insert()
	ret.submit()
	return ret.name


@frappe.whitelist(methods=["POST"])
def discard_membership(membership: str, reason: str) -> dict:
	"""Drop a Pending membership the customer did not pay for. Its unpaid invoice is cancelled —
	refused once any payment or card charge touched it. After a payment that was cancelled later (a
	bounced check) the days served stay owed and the rest is credited (:func:`_credit_unserved`).

	Args:
	    membership: Membership name (Pending).
	    reason: Why (kept on the membership).

	Returns:
	    The membership's panel row (status Cancelled).
	"""
	frappe.only_for(COUNTER_ROLES)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why the membership is dropped."))
	doc = _locked(membership)
	if doc.status != PENDING:
		frappe.throw(_("{0} is {1}. Only a membership waiting for its first payment can be dropped. A manager "
			"cancels a running one.").format(doc.name, _(doc.status)))
	for row in doc.get("invoices") or []:
		if row.status != UNPAID:
			continue
		si = frappe.get_doc("Sales Invoice", row.sales_invoice)
		if si.docstatus == 1:
			if _touched(si):
				frappe.throw(_("{0} has a payment or a card charge on it. Finish the payment, or have a manager "
					"refund it first.").format(si.name))
			_end_unpaid(row, si, reason)
		else:
			row.status = CANCELLED
	doc.update({"status": CANCELLED, "auto_renew": 0, "cancelled_on": getdate(nowdate()),
		"cancelled_by": frappe.session.user, "cancel_reason": reason[:1000]})
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)
	return _row(doc)


def _touched(si) -> bool:
	"""Whether any money reached *si* or a card charge on it is captured or still waiting: then it
	is not voided (cpa: outstanding must equal the total)."""
	if flt(si.outstanding_amount) < flt(si.rounded_total or si.grand_total) - 0.005:
		return True
	return bool(frappe.db.exists("DocType", "Card Terminal Payment") and frappe.db.exists("Card Terminal Payment",
		{"sales_invoice": si.name, "status": ("in", ("IN_PROGRESS", "CHARGED"))}))


def void_invoice(si, reason: str, remarks: str | None = None) -> str | None:
	"""Undo an unpaid membership invoice. Cancelled outright only while nothing about it has reached
	the books past its own posting: posted this month and no deferred revenue booked from it yet.
	Otherwise a cancel would rewrite a booked month, so its service stops today and a full credit
	note (not deferred, :func:`book_refunds_at_once`) takes it back. Returns the credit note's name,
	or None when the invoice was cancelled. *remarks* replaces the credit note's default remarks.
	One already credited in full only stops its service: that credit note is returned."""
	today = getdate(nowdate())
	notes = _credit_notes(si.name)
	if notes and sum(n.total for n in notes) >= flt(si.rounded_total or si.grand_total) - 0.005:
		_stop_service([si.name], today)
		return notes[0].name
	if getdate(si.posting_date) >= today.replace(day=1) and not _deferred_booked(si):
		si.flags.via_membership = True
		si.flags.ignore_permissions = True
		si.cancel()
		return None
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	for item in si.items:
		if cint(item.enable_deferred_revenue) and not item.service_stop_date \
				and getdate(item.service_start_date) <= today:
			item.service_stop_date = min(today, getdate(item.service_end_date))
	si.flags.ignore_permissions = True
	si.save()
	return _settle_with(make_sales_return(si.name), today,
		remarks or _("Void of unpaid membership invoice {0}: {1}").format(si.name, reason))


def _settle_with(ret, day, remarks: str) -> str:
	"""Submit *ret*, a credit note on *day* against an invoice nobody paid."""
	# update_outstanding_for_self off: the credit note settles the voided invoice instead of standing
	# as a separate credit the customer could spend.
	ret.update({"set_posting_time": 1, "posting_date": day, "update_outstanding_for_self": 0, "remarks": remarks[:1000]})
	ret.flags.ignore_permissions = True
	ret.insert()
	# No "Sale Receipt" email for a void of a sale the customer never paid for (receipts.py).
	suppressed = frappe.flags.get("ffl_suppress_sale_receipt")
	frappe.flags.ffl_suppress_sale_receipt = True
	try:
		ret.submit()
	finally:
		frappe.flags.ffl_suppress_sale_receipt = suppressed
	return ret.name


def _deferred_booked(si) -> bool:
	"""Whether month-end deferred processing already booked anything from *si* (GL rows posted
	against Process Deferred Accounting, or a Journal Entry referencing the invoice)."""
	if frappe.db.exists("GL Entry", {"voucher_type": "Sales Invoice", "voucher_no": si.name, "is_cancelled": 0,
			"against_voucher_type": "Process Deferred Accounting"}):
		return True
	return bool(frappe.db.sql("""select 1 from `tabJournal Entry Account` c join `tabJournal Entry` p
		on p.name = c.parent where c.reference_type = 'Sales Invoice' and c.reference_name = %s
		and p.docstatus = 1 limit 1""", si.name))


def book_refunds_at_once(doc, method=None) -> None:
	"""Sales Invoice before_validate: a credit note against a membership invoice books straight to
	Membership Revenue, never deferred (the return copies the deferred flag but not the service
	dates, which ERPNext would refuse; and a refund is not spread over months)."""
	if not cint(doc.is_return) or not doc.return_against:
		return
	if not frappe.db.exists(INVOICE_ROW, {"parenttype": DOCTYPE, "sales_invoice": doc.return_against}):
		return
	for row in doc.items:
		row.enable_deferred_revenue = 0


def refuse_invoice_cancel(doc, method=None) -> None:
	"""Sales Invoice before_cancel: a membership invoice is not cancelled from the invoice. A
	cancel would tear out the month-end deferred entries already booked; a refund is a credit
	note, an unpaid sign-up is dropped from the Memberships panel."""
	if doc.flags.via_membership:
		return
	parent = frappe.db.get_value(INVOICE_ROW, {"parenttype": DOCTYPE, "sales_invoice": doc.name}, "parent")
	if parent:
		frappe.throw(_("{0} is the invoice of membership {1}, so it stays. To end the membership, cancel it on the "
			"customer's Memberships panel. To give money back, make a credit note.").format(
			doc.name, parent), title=_("Membership invoice"))


# ------------------------------------------------------------------ renewals


def next_period(doc, plan, today=None):
	"""The period an overdue renewal bills: the one right after the current period (from the
	original due date, never shifted — paying within grace), except for a Suspended membership,
	whose grace is over: it starts again today, so the months it was suspended are not billed. A
	Suspended one whose payment was cancelled is billed the same period again while that period lasts."""
	if doc.status == SUSPENDED:
		start = getdate(today or nowdate())
		for row in doc.get("invoices") or []:           # one open rejoin invoice at a time (C4)
			if row.status == UNPAID and doc.current_period_end and row.period_start \
					and (getdate(row.period_start) > getdate(add_days(doc.current_period_end, 1))
						or (getdate(row.period_end) >= start and _payment_cancelled(row.sales_invoice))) \
					and frappe.db.get_value("Sales Invoice", row.sales_invoice, "docstatus") == 1:
				return getdate(row.period_start), getdate(row.period_end)
		return start, period_end(start, plan)
	return renewal_period(doc, plan)


def _payment_cancelled(sales_invoice: str) -> bool:
	return bool(frappe.db.exists("Payment Entry Reference", {"reference_doctype": "Sales Invoice",
		"reference_name": sales_invoice, "docstatus": 2}))


def renewal_period(doc, plan):
	"""(start, end) of the period after the membership's current one. It starts the day after the
	current period ends — never shifted, even when paid late — and ends the day before the next
	anniversary of the start day, counted from ``start_date`` every time: a member who started on
	the 31st is billed on the last day of a shorter month and on the 31st again after it (chaining
	from a clamped month end would drift to the 28th for good). *plan*: a plan, or a bare billing
	period (Monthly / Yearly)."""
	start = getdate(add_days(doc.current_period_end, 1))
	anchor = getdate(doc.start_date or doc.current_period_start or start)
	months = period_months(plan)
	k = max(1, ((start.year - anchor.year) * 12 + start.month - anchor.month) // months - 1)
	while getdate(add_months(anchor, k * months)) <= start:
		k += 1
	return start, getdate(add_days(add_months(anchor, k * months), -1))


def renewals_enabled() -> bool:
	"""Membership Settings → Charge renewals automatically (on until a store turns it off)."""
	return bool(single_flag(SETTINGS, "auto_renew_enabled", default=1))


def _reminder_days() -> int:
	raw = single_raw(SETTINGS, "yearly_reminder_days")
	return 7 if raw in (None, "") else cint(raw)


def _hook(name: str):
	"""The card service's function behind *name* (ffl_integrations registers it), or None. Core
	never imports the payments app: without it no card is chargeable and nothing is charged."""
	paths = frappe.get_hooks(name)
	return frappe.get_attr(paths[-1]) if paths else None


def _chargeable(doc) -> bool:
	"""The membership's card can be charged: the customer's, active, saved for recurring charges,
	and the card service holds a token for it."""
	if not _usable_card(doc.saved_card, doc.customer):
		return False
	check = _hook(CHARGEABLE_HOOK)
	return bool(check and check(doc.saved_card))


def _charge_waiting(sales_invoice: str | None) -> bool:
	"""A card charge on the invoice is still waiting for the gateway's answer (the card service
	locks the invoice against another charge until it is looked up)."""
	return bool(sales_invoice and frappe.db.exists("DocType", "Card Terminal Payment") and frappe.db.exists(
		"Card Terminal Payment", {"sales_invoice": sales_invoice, "status": "IN_PROGRESS"}))


def _charge_off_the_books(sales_invoice: str) -> str | None:
	"""The reference of a card charge taken on the invoice whose Payment Entry was cancelled and not entered
	again: the customer may still be out that money. An amended entry keeps the reference."""
	if not frappe.db.exists("DocType", "Card Terminal Payment"):
		return None
	found = frappe.db.sql("""select pe.reference_no from `tabCard Terminal Payment` t
		join `tabPayment Entry` pe on pe.name = t.payment_entry and pe.docstatus = 2
		where t.sales_invoice = %s and t.status = 'CHARGED' and not exists (select 1 from `tabPayment Entry` again
			where again.docstatus = 1 and again.party = pe.party and again.reference_no = pe.reference_no)
		limit 1""", sales_invoice, pluck=True)
	return found[0] if found else None


def _last_charge_status(sales_invoice: str) -> str | None:
	if not frappe.db.exists("DocType", "Card Terminal Payment"):
		return None
	return frappe.db.get_value("Card Terminal Payment", {"sales_invoice": sales_invoice}, "status",
		order_by="creation desc")


def _charge_rows(sales_invoice: str) -> int:
	if not frappe.db.exists("DocType", "Card Terminal Payment"):
		return 0
	return frappe.db.count("Card Terminal Payment", {"sales_invoice": sales_invoice})


def _open_renewal(doc, start):
	"""The renewal invoice for the period from *start* that is neither paid nor voided (at most one:
	a retry charges it instead of making another)."""
	for row in doc.get("invoices") or []:
		if row.status == UNPAID and row.period_start and getdate(row.period_start) == getdate(start) \
				and frappe.db.get_value("Sales Invoice", row.sales_invoice, "docstatus") == 1:
			return row
	return None


def _waiting_renewal(doc) -> bool:
	"""Some unpaid renewal invoice of *doc* has a card charge still waiting for the gateway."""
	return any(r.status == UNPAID and _charge_waiting(r.sales_invoice) for r in doc.get("invoices") or [])


def _fmt(day) -> str:
	return frappe.format_value(getdate(day), {"fieldtype": "Date"})


def _save(doc) -> None:
	doc.flags.via_membership = True
	doc.save(ignore_permissions=True)


# The daily renewal run is a background job on the long queue: one membership after another, each
# a gateway call (seconds), would outlive the default queue's 300 s timeout on a busy day and be
# killed halfway. A run stops starting new memberships after RENEWAL_BUDGET_SECONDS and queues the
# next batch, which carries on where it stopped: everyone already tried today is skipped.
RENEWAL_JOB = "ffl_core.membership.renewals"
RENEWAL_QUEUE = "long"
RENEWAL_TIMEOUT = 3600
RENEWAL_BUDGET_SECONDS = 2400
# lazy: 20 batches of 40 minutes a day, one membership at a time (~2–4 s each, so ~12,000+ a day);
# charge in parallel workers if a store ever renews more than that in a morning.
RENEWAL_MAX_BATCHES = 20
MORE = "more"


def schedule_renewals() -> None:
	"""Scheduler gate (every morning): queue the renewal run on the long queue. Queues nothing with
	no plan or with renewals switched off; never two runs from the scheduler at once."""
	if not frappe.db.count(PLAN) or not renewals_enabled():
		return
	frappe.enqueue("ffl_core.membership.run_renewals", queue=RENEWAL_QUEUE, timeout=RENEWAL_TIMEOUT,
		job_name=RENEWAL_JOB, job_id=RENEWAL_JOB, deduplicate=True)


def run_renewals(batch: int = 1) -> dict:
	"""The renewal job: one batch of :func:`renew_memberships`; when the time budget ran out with
	memberships left, the next batch is queued (a fresh job, so the queue's timeout never reaches
	a membership halfway)."""
	tally = renew_memberships(time_budget=RENEWAL_BUDGET_SECONDS)
	if tally.get(MORE):
		if int(batch) >= RENEWAL_MAX_BATCHES:
			frappe.log_error(title="Membership renewals: batch limit reached",
				message=f"{tally[MORE]} membership(s) not reached today; tomorrow's run carries on.")
		else:
			frappe.enqueue("ffl_core.membership.run_renewals", queue=RENEWAL_QUEUE,
				timeout=RENEWAL_TIMEOUT, job_name=RENEWAL_JOB, batch=int(batch) + 1,
				enqueue_after_commit=True)
	return tally


def renew_memberships(time_budget: float | None = None) -> dict:
	"""Daily, store-local morning: send the yearly reminders, then charge the renewals that are due,
	retry the past-due ones once a day and suspend those whose grace ran out. Nothing runs with no plan
	or with Membership Settings → Charge renewals automatically off. Each membership is its own
	transaction (one failure is logged and leaves the others alone); running it twice the same day
	tries nobody twice — nor does a run killed halfway and run again: a membership is marked tried
	today, together with its charge record, before its card is charged. With ``time_budget``
	(seconds) no new membership is started once it has run out: the tally then counts the ones
	left under ``more``. The reminders go first, so a batch that runs out of time (or the last
	batch never running) cannot hold them up; they are sent once per renewal, so every batch
	asking again sends nothing twice, and a reminder that fails is logged and charges nothing
	less. Returns a tally of the outcomes."""
	if not frappe.db.count(PLAN) or not renewals_enabled():
		return {}
	started = time.monotonic()
	today = getdate(nowdate())
	due = frappe.get_all(DOCTYPE, filters={"auto_renew": 1, "status": ("in", (ACTIVE, PAST_DUE)),
		"current_period_end": ("<", today)}, pluck="name", order_by="current_period_end asc")
	# Past due with auto-renew since switched off: not charged, but its grace still runs out.
	lapsing = frappe.get_all(DOCTYPE, filters={"auto_renew": 0, "status": PAST_DUE}, pluck="name")
	todo = due + lapsing
	tally: dict = {"reminded": _send_reminders_safely(today)}
	for i, name in enumerate(todo):
		if i and time_budget is not None and time.monotonic() - started > time_budget:
			tally[MORE] = len(todo) - i
			return tally
		out = _renew_safely(name, today)
		tally[out] = tally.get(out, 0) + 1
	return tally


def _send_reminders_safely(today) -> int:
	"""The yearly reminders, never stopping the renewals behind them (each reminder already logs
	its own failure; this covers the run itself: a reminder sent is committed with its mark)."""
	try:
		return send_renewal_reminders(today)
	except Exception:
		frappe.log_error(title="Membership renewal reminders failed", message=frappe.get_traceback())
		return 0


def _renew_safely(name: str, today) -> str:
	# Commit first: the membership's row lock must be the first read of a fresh transaction
	# (REPEATABLE READ — a lock after a plain read can see a stale snapshot, or fail with 1020).
	commit()
	frappe.db.savepoint("membership_renewal")
	try:
		out = _renew_one(name, today)
		commit()
		return out
	except Exception as e:
		trace = frappe.get_traceback()
		if _rollback_to("membership_renewal"):
			# Shown under Needs attention. Not written once the card service has committed a charge.
			why = strip_html(str(e)) if isinstance(e, frappe.ValidationError) else _("Something went wrong.")
			frappe.db.set_value(DOCTYPE, name, {"last_charge_attempt": today, "last_charge_status":
				_("Not renewed: {0} It is tried again tomorrow.").format(why)[:1000]})
		else:
			frappe.db.rollback()
		frappe.log_error(title=f"Membership {name}: renewal failed", message=trace)
		commit()
		return "error"


def _renew_one(name: str, today) -> str:
	if not frappe.db.get_value(DOCTYPE, name, "name", for_update=True):
		return SKIPPED
	doc = frappe.get_doc(DOCTYPE, name)
	if doc.status == PAST_DUE and _waiting_renewal(doc):
		return UNKNOWN                               # a manager resolves it first (Needs attention)
	if doc.status == PAST_DUE and (not doc.grace_until or getdate(doc.grace_until) < today):
		doc.status = SUSPENDED
		doc.last_charge_status = _("Suspended {0}: the renewal was not paid within the grace days.").format(_fmt(today))
		_save(doc)
		return SUSPENDED_NOW
	if not (renews(doc) and doc.status in (ACTIVE, PAST_DUE)
			and doc.current_period_end and getdate(doc.current_period_end) < today):
		return SKIPPED
	if doc.last_charge_attempt and getdate(doc.last_charge_attempt) >= today:
		return SKIPPED                               # tried today already
	return _attempt(doc, frappe.get_doc(PLAN, doc.plan), today)


def _attempt(doc, plan, today, *, manual: bool = False) -> str:
	"""One renewal charge for *doc* (row-locked by the caller): the open renewal invoice of the next
	period, else a new one (only when there is a card to charge — no card, no invoice), charged on
	the saved card through the card service. A charge still waiting for the gateway is left alone by
	the job; a manager's Retry now (``manual``) has the card service look it up — it never charges
	twice."""
	start, end = next_period(doc, plan, today)
	row = _open_renewal(doc, start)
	if row and not _charge_waiting(row.sales_invoice) and flt(frappe.db.get_value("Sales Invoice",
			row.sales_invoice, "outstanding_amount")) <= 0.01:
		settle(doc.name)
		doc.reload()
		if getdate(doc.current_period_end) >= start:
			return RENEWED                           # paid some other way since
		row = None                                   # credited, never paid: the period is billed again
	if not row:
		plan, why = _renewal_plan(doc, plan, today)
		if why:
			doc.last_charge_attempt = today
			_fail(doc, plan, today, why)
			_save(doc)
			return NOT_VERIFIED
		start, end = next_period(doc, plan, today)
	waiting = bool(row) and _charge_waiting(row.sales_invoice)
	if waiting and not manual:
		return UNKNOWN
	taken = None if waiting or not row else _charge_off_the_books(row.sales_invoice)
	if taken:
		doc.last_charge_attempt = today
		_fail(doc, plan, today, _("The card was already charged for {0} (reference {1}), but that payment was cancelled. "
			"Record the payment again, or click Take payment if the charge was voided.").format(
			row.sales_invoice, taken))
		_save(doc)
		return NOT_STARTED
	charge = _hook(CHARGE_HOOK)
	if not charge or (not waiting and not _chargeable(doc)):
		doc.last_charge_attempt = today
		_fail(doc, plan, today, _("No card to charge for the renewal from {0}.").format(_fmt(start)))
		_save(doc)
		return NO_CARD
	frappe.db.savepoint("membership_renewal_charge")
	if not row:
		si = _make_invoice(doc, plan, start, end=end, posting=today, renewal=True, unattended=True)
		row = doc.append("invoices", {"sales_invoice": si.name, "period_start": start, "period_end": end,
			"status": UNPAID})
	invoice = row.sales_invoice
	doc.last_charge_attempt = today
	doc.last_charge_status = _("Charging the card for {0}.").format(invoice)
	_save(doc)
	before = _charge_rows(invoice)
	error = None
	try:
		out = charge(invoice, doc.saved_card, None, frappe.session.user)
	except Exception as e:   # noqa: BLE001 — sorted below by what the card service recorded
		out, error = None, strip_html(str(e))[:300]
	# The card service committed on the way (its charge record is durable before the gateway call),
	# which released the lock: take it again before reading back.
	frappe.db.get_value(DOCTYPE, doc.name, "name", for_update=True)
	doc.reload()
	if out and out.get("ok"):
		settle(doc.name)
		doc.reload()
		if not _open_renewal(doc, start):
			return RENEWED
		error = _("only part of the amount was approved")
	if _charge_waiting(invoice):
		doc.last_charge_status = _("The card charge for {0} was not confirmed, so it is not charged again. Look it up with Look "
			"up card charge (Customers → Memberships → Needs attention).").format(invoice)
		_save(doc)
		return UNKNOWN
	if not out and not waiting and _charge_rows(invoice) == before and _rollback_to("membership_renewal_charge"):
		# Refused before any charge record was written — the gateway was never reached (the card
		# processor is off or not set up: the store's problem, not the card's). Nothing stays booked;
		# the job tries again tomorrow.
		doc.reload()
		doc.last_charge_attempt = today
		doc.last_charge_status = _("Renewal not charged: {0} It is tried again tomorrow.").format(error or "")
		_save(doc)
		return NOT_STARTED
	if not out and _charge_rows(invoice) > before and _last_charge_status(invoice) == "CANCELED":
		# The card service reached the processor and it refused the request itself (expired key,
		# feature off, bad setup) — recorded CANCELED, nothing charged. The store's problem, not the
		# card's: the invoice is voided and the membership keeps its status; tried again tomorrow.
		row = next((r for r in doc.invoices if r.sales_invoice == invoice), None)
		if row and row.status == UNPAID:
			_void_declined(doc, row, error or "")
		doc.last_charge_status = _("Renewal not charged: the card processor refused the request ({0}). It is "
			"tried again tomorrow.").format(error or "")
		_save(doc)
		return NOT_STARTED
	why = error or (out or {}).get("error") or _("Card declined.")
	row = next((r for r in doc.invoices if r.sales_invoice == invoice), None)
	if row and row.status == UNPAID:
		_void_declined(doc, row, why)
	_fail(doc, plan, today, _("Renewal charge for {0} declined: {1}").format(invoice, why))
	_save(doc)
	return DECLINED


def _renewal_plan(doc, plan, day):
	"""(plan, None): the plan a renewal billed on *day* bills — *plan* itself while the customer's
	verification for it is valid on *day* (or it asks for none), else its ``fallback_plan``: the
	membership moves to that plan, its price and benefits, from this renewal on (a comment on the
	membership says so). (plan, why): no fallback (or the customer already holds that plan, or it has
	fewer places than the membership has members) — the
	renewal is not billed; *why* says so. Nothing is charged at the old price either way."""
	from ffl_core.verification import missing

	need = missing(doc.customer, plan.name, day)
	if not need:
		return plan, None
	fallback = plan.fallback_plan
	if fallback and frappe.db.exists(PLAN, fallback) and not frappe.db.exists(DOCTYPE, {"customer": doc.customer,
			"plan": fallback, "status": ("in", LIVE), "name": ("!=", doc.name)}) \
			and len(doc.get("members") or []) <= member_places(doc, frappe.db.get_value(PLAN, fallback, "max_members")):
		old = doc.plan
		# Plan is set-only-once on the form; this move is the one code path that changes it.
		frappe.db.set_value(DOCTYPE, doc.name, "plan", fallback, update_modified=False)
		doc.plan = fallback
		doc.add_comment("Info", _("No current verification ({0}) on {1}: renews as {2} instead of {3}.").format(
			" / ".join(need), _fmt(day), fallback, old))
		return frappe.get_doc(PLAN, fallback), None
	return plan, _("Not renewed on {0}: no current verification ({1}). Verify the customer, then retry.").format(
		_fmt(day), " / ".join(need))


def _rollback_to(savepoint: str) -> bool:
	try:
		frappe.db.rollback(save_point=savepoint)
		return True
	except Exception:   # noqa: BLE001 — committed past it: handled as a decline instead
		return False


def _void_declined(doc, row, why: str) -> None:
	"""Void the renewal invoice of a declined charge (cancelled while nothing about it reached the
	books past its posting day, else stopped today and taken back by a full credit note:
	:func:`void_invoice`). One with money on it stays open: the next retry charges what is left. A
	void that fails is logged and the invoice stays open the same way."""
	si = frappe.get_doc("Sales Invoice", row.sales_invoice)
	if si.docstatus != 1 or row.served_until or _touched(si):
		return                                       # served_until: days given on it are owed (_end_unpaid)
	frappe.db.savepoint("membership_void")
	try:
		row.credit_note = void_invoice(si, why, remarks=_("Void of declined renewal {0}").format(si.name))
		row.status = CANCELLED
	except Exception:
		frappe.db.rollback(save_point="membership_void")
		frappe.log_error(title=f"Membership {doc.name}: declined renewal {si.name} not voided",
			message=frappe.get_traceback())


def _fail(doc, plan, today, message: str) -> None:
	"""The renewal was not paid. An Active membership goes Past Due until its period end + the plan's
	grace days (retried daily meanwhile), or Suspended at once when the plan gives no grace (or the
	grace is already over). Past Due and Suspended stay as they are: the job suspends when the
	grace runs out."""
	if doc.status == ACTIVE:
		days = cint(plan.grace_days) if cint(plan.grace_enabled) else 0
		grace = getdate(add_days(doc.current_period_end, days)) if days > 0 else None
		if grace and grace >= today:
			doc.status, doc.grace_until = PAST_DUE, grace
			message += " " + _("Past due: tried again daily until {0}.").format(_fmt(grace))
		else:
			doc.status, doc.grace_until = SUSPENDED, None
			message += " " + _("Suspended.")
	doc.last_charge_status = message[:1000]


def _check_overdue(doc, today) -> None:
	if doc.status == SUSPENDED and ends_with_term(doc):
		frappe.throw(_("{0} ends on {1}, before a full billing period fits. Have a manager cancel it, then sell a "
			"new membership.").format(doc.name, _fmt(doc.term_end)), title=_("Membership ends"))
	if doc.status not in (ACTIVE, PAST_DUE, SUSPENDED) or cint(doc.cancel_at_period_end) or ends_with_term(doc) \
			or not doc.current_period_end or getdate(doc.current_period_end) >= today:
		frappe.throw(_("{0} has no renewal due: it is {1}, paid until {2}.").format(doc.name, _(doc.status),
			_fmt(doc.current_period_end) if doc.current_period_end else "—"))


@frappe.whitelist(methods=["POST"])
def retry_renewal(membership: str) -> dict:
	"""Charge a membership's saved card now for its overdue renewal (Past Due, Suspended, or Active
	past its period end). Paid: Active again, the new period starting at the original due date. A
	card charge still waiting for the gateway's answer is looked up, never sent again.

	Args:
	    membership: Membership name.

	Returns:
	    {outcome: renewed / declined / unknown / not_started, message: what happened, row: the
	    membership's panel row}.
	"""
	frappe.only_for(CUSTOMER_MANAGER_ROLES)
	doc = _locked(membership)
	today = getdate(nowdate())
	_check_overdue(doc, today)
	plan = frappe.get_doc(PLAN, doc.plan)
	start, _end = next_period(doc, plan, today)
	row = _open_renewal(doc, start)
	if not (row and _charge_waiting(row.sales_invoice)) and not _chargeable(doc):
		frappe.throw(_("{0} has no card that can be charged for renewals. Change the card, or use Take payment on "
			"the customer's Memberships panel.").format(
			escape_html(doc.customer_name or doc.customer)), title=_("No card"))
	outcome = _attempt(doc, plan, today, manual=True)
	doc.reload()
	return {"outcome": outcome, "message": doc.last_charge_status, "row": _row(doc)}


@frappe.whitelist(methods=["POST"])
def invoice_renewal(membership: str) -> dict:
	"""The overdue renewal's invoice (the open one, else a new one for the next period from the
	original due date), for the counter to take payment by any tender. Paid: Active again.

	Args:
	    membership: Membership name (Past Due, Suspended, or Active past its period end).

	Returns:
	    {sales_invoice, outstanding, customer, auto_renew: 1 only for a commitment with no card to
	    charge (the counter then charges the terminal and saves the card), else 0; can_save_card: 1
	    when it renews by card, so a card paying now can take over the renewals}.
	"""
	frappe.only_for(COUNTER_ROLES)
	doc = _locked(membership)
	today = getdate(nowdate())
	_check_overdue(doc, today)
	plan = frappe.get_doc(PLAN, doc.plan)
	start, end = next_period(doc, plan, today)
	row = _open_renewal(doc, start)
	if not row:
		plan, why = _renewal_plan(doc, plan, today)
		if why:
			frappe.throw(why, title=_(NOT_VERIFIED_TITLE))
		start, end = next_period(doc, plan, today)
	if row and _charge_waiting(row.sales_invoice):
		frappe.throw(_("A card charge on {0} is not confirmed yet, and another payment now could charge the "
			"customer twice. A manager uses Look up card charge first.").format(row.sales_invoice),
			title=_("Charge not confirmed"))
	if not row:
		si = _make_invoice(doc, plan, start, end=end, posting=today, renewal=True)
		row = doc.append("invoices", {"sales_invoice": si.name, "period_start": start, "period_end": end,
			"status": UNPAID})
		_save(doc)
	return {"sales_invoice": row.sales_invoice, "customer": doc.customer, "can_save_card": cint(doc.auto_renew),
		"auto_renew": 1 if _needs_card(doc) and is_committed(terms_of(doc)) else 0,
		"outstanding": flt(frappe.db.get_value("Sales Invoice", row.sales_invoice, "outstanding_amount"))}


def is_member(customer: str, plan: str | None = None) -> bool:
	"""Whether *customer* has a membership's benefits today (of *plan*, or of any plan): Active, or
	Past Due while its grace lasts, held or shared as a family or group member. Pending, Suspended,
	Cancelled and Expired do not count, nor does any for a Banned customer."""
	if not customer or is_banned(customer):
		return False
	names = memberships_of(customer, (ACTIVE, PAST_DUE))
	if not names:
		return False
	filters = {"name": ("in", names)}
	if plan:
		filters["plan"] = plan
	today = getdate(nowdate())
	return any(gives_benefits(r.status, r.grace_until, today)
		for r in frappe.get_all(DOCTYPE, filters=filters, fields=["status", "grace_until"]))


def gives_benefits(status: str, grace_until, day) -> bool:
	"""Whether a membership in *status* gives its benefits on *day*: Active, or Past Due while its
	grace (to *grace_until*) lasts. The one rule for :func:`is_member` and the member prices."""
	return status == ACTIVE or (status == PAST_DUE and bool(grace_until) and getdate(grace_until) >= getdate(day))


@frappe.whitelist()
def needs_attention() -> dict:
	"""Memberships a manager should look at: Past Due, Suspended, a renewal charge the gateway never
	confirmed, a renewal the job could not charge, sign-ups still unpaid after a few days, and
	renewals coming up whose verification runs out before them.

	Returns:
	    {renewals_on: whether the daily renewal job runs, rows: [{membership, customer,
	    customer_name, plan, status, reason, detail, current_period_end, term_end, committed, sales_invoice, outstanding,
	    can_retry, can_cancel, can_refund, can_drop}]}. ``can_refund``: ending it today can give money
	    back, because something paid for still runs.
	"""
	frappe.only_for(CUSTOMER_MANAGER_ROLES)
	today = getdate(nowdate())
	fields = ["name", "status", "current_period_end", "last_charge_attempt"]
	names = [m.name for m in frappe.get_all(DOCTYPE, filters={"status": ("in", (PAST_DUE, SUSPENDED))},
		fields=fields, order_by="current_period_end asc")]
	# Active past its period end: not charged, not confirmed, or the renewal job is switched off.
	# A charge still waiting for the gateway is listed whatever auto-renew says now.
	names += [m.name for m in frappe.get_all(DOCTYPE, filters={"status": ACTIVE, "current_period_end": ("<", today)},
		fields=RENEWS_FIELDS, order_by="current_period_end asc")
		if renews(m) or _waiting_renewal(frappe.get_doc(DOCTYPE, m.name))]
	stale = add_to_date(now_datetime(), days=-STALE_PENDING_DAYS)
	names += frappe.get_all(DOCTYPE, filters={"status": PENDING, "creation": ("<", stale)}, pluck="name",
		order_by="creation asc")
	rows = []
	for name in names:
		doc = frappe.get_doc(DOCTYPE, name)
		unpaid = _unpaid_row(doc)
		if doc.status == PENDING and not unpaid:
			continue
		waiting = bool(unpaid) and _charge_waiting(unpaid.sales_invoice)
		if waiting:
			reason = _("Card charge not confirmed")
		elif doc.status == PENDING:
			reason = _("Sign-up not paid since {0}").format(_fmt(doc.creation))
		elif doc.status == PAST_DUE:
			reason = _("Past due: retried daily until {0}").format(_fmt(doc.grace_until)) if doc.grace_until \
				else _("Past due")
		elif doc.status == SUSPENDED:
			reason = _("Suspended")
		elif not doc.last_charge_attempt or getdate(doc.last_charge_attempt) <= getdate(doc.current_period_end):
			reason = _("Renewal not tried yet")
		else:
			reason = _("Renewal not charged")
		rows.append({"membership": doc.name, "customer": doc.customer, "customer_name": doc.customer_name,
			"plan": doc.plan, "status": doc.status, "reason": reason, "detail": doc.last_charge_status or "",
			"current_period_end": doc.current_period_end, "term_end": doc.get("term_end"),
			"committed": is_committed(terms_of(doc)),
			"sales_invoice": unpaid.sales_invoice if unpaid else None,
			"outstanding": flt(frappe.db.get_value("Sales Invoice", unpaid.sales_invoice, "outstanding_amount"))
				if unpaid else 0,
			"can_retry": doc.status != PENDING and not cint(doc.cancel_at_period_end) and not ends_with_term(doc)
				and (waiting or _chargeable(doc)),
			"can_cancel": doc.status in (ACTIVE, PAST_DUE, SUSPENDED) and not waiting,
			"can_refund": bool(_running_invoices(doc, today)),
			"can_drop": doc.status == PENDING and not waiting})
	listed = {r["membership"] for r in rows}
	rows += [r for r in _verification_rows(today) if r["membership"] not in listed]
	return {"renewals_on": renewals_enabled(), "rows": rows}


def _verification_rows(today) -> list[dict]:
	"""Active auto-renewing memberships of plans that ask for a verification, renewing within
	:data:`VERIFICATION_WARN_DAYS`, whose customer's verification will not be valid that day."""
	from ffl_core.verification import ELIGIBILITY, missing, valid_until

	plans = set(frappe.get_all(ELIGIBILITY, filters={"parenttype": PLAN}, pluck="parent"))
	if not plans:
		return []
	rows = []
	for m in frappe.get_all(DOCTYPE, filters={"status": ACTIVE, "auto_renew": 1, "cancel_at_period_end": 0,
			"plan": ("in", list(plans)), "current_period_end": ("between", (today, add_days(today,
			VERIFICATION_WARN_DAYS - 1)))}, fields=["name", "customer", "customer_name", "plan", "status",
			"current_period_end"], order_by="current_period_end asc"):
		renews = add_days(m.current_period_end, 1)
		if not missing(m.customer, m.plan, renews):
			continue
		until = valid_until(m.customer, m.plan, today)
		rows.append({"membership": m.name, "customer": m.customer, "customer_name": m.customer_name,
			"plan": m.plan, "status": m.status,
			"reason": _("Verification runs out {0}").format(_fmt(until)) if until else _("Not verified"),
			"detail": _("Renews {0}").format(_fmt(renews)), "current_period_end": m.current_period_end,
			"sales_invoice": None, "outstanding": 0, "can_retry": False, "can_cancel": False, "can_drop": False})
	return rows


def send_renewal_reminders(today=None) -> int:
	"""Email the customer of each auto-renewing Yearly or Whole term membership once, Membership
	Settings → yearly reminder days before its renewal charge (0 = no reminders), and of a committed
	membership (a year billed monthly) before the charge that starts its next term. Other monthly
	renewals send none, nor does a membership a manager cancelled at its term end. Returns how
	many went out."""
	days = _reminder_days()
	if days <= 0:
		return 0
	today = getdate(today or nowdate())
	from ffl_core.store_identity import company_brand

	sent = 0
	for m in frappe.db.sql(f"""select m.name, m.customer, m.customer_name, m.plan, m.current_period_end,
			m.saved_card, m.company, m.renewal_reminder_for, m.status, m.start_date, m.term_end,
			m.cancel_at_term_end, p.plan_name, p.price, p.fallback_plan
		from `tab{DOCTYPE}` m join `tab{PLAN}` p on p.name = m.plan
		where m.status = %s and m.auto_renew = 1 and m.cancel_at_period_end = 0
			and (p.billing_period in %s or (m.term_end is not null and m.current_period_end = m.term_end))
			and m.current_period_end >= %s and m.current_period_end < %s""",
			(ACTIVE, (YEARLY, WHOLE_TERM), today, add_days(today, days)), as_dict=True):
		if (m.renewal_reminder_for and getdate(m.renewal_reminder_for) == getdate(m.current_period_end)) \
				or ends_with_term(m):
			continue
		email = (frappe.db.get_value("Customer", m.customer, "email_id") or "").strip()
		if not email:
			continue
		try:
			cur = frappe.get_cached_value("Company", m.company, "default_currency") if m.company else None
			store = company_brand(m.company).get("name") or ""
			when = _fmt(add_days(m.current_period_end, 1))
			plan = escape_html(m.plan_name or m.plan)
			chargeable = _chargeable(frappe._dict(saved_card=m.saved_card, customer=m.customer))
			card = escape_html(_card_summary(m.saved_card)) or _("the card on file")
			frappe.sendmail(recipients=[email], subject=_("Your {0} membership renews on {1}").format(
				m.plan_name or m.plan, when),
				message="<p>{0}</p><p>{1}</p><p>{2}</p>".format(
					_("Hello {0},").format(escape_html(m.customer_name or m.customer)),
					_("Your {0} membership at {1} renews on {2}. That day {3} is charged to {4}.").format(
						plan, escape_html(store), when, fmt_money(flt(m.price), currency=cur), card) if chargeable
					else _("Your {0} membership at {1} renews on {2} ({3}), but there is no card on file we can "
						"charge. Please visit or call the store before then to keep your membership.").format(
						plan, escape_html(store), when, fmt_money(flt(m.price), currency=cur)),
					_("To change the card or stop the renewal, contact the store before then."))
					+ _verification_note(m, cur),
				reference_doctype=DOCTYPE, reference_name=m.name, now=False)
			frappe.db.set_value(DOCTYPE, m.name, "renewal_reminder_for", m.current_period_end, update_modified=False)
			commit()
			sent += 1
		except Exception:
			frappe.log_error(title=f"Membership {m.name}: renewal reminder not sent", message=frappe.get_traceback())
	return sent


def _verification_note(m, currency) -> str:
	"""A paragraph for the renewal reminder when the customer's verification for the plan runs out
	before the renewal day; "" otherwise."""
	from ffl_core.verification import missing, plan_categories

	renews = add_days(m.current_period_end, 1)
	if not plan_categories(m.plan) or not missing(m.customer, m.plan, renews):
		return ""
	if m.fallback_plan:
		price = frappe.db.get_value(PLAN, m.fallback_plan, "price")
		text = _("Your verification runs out before then. Unless you verify again at the store, it renews as {0} "
			"({1}).").format(escape_html(m.fallback_plan), fmt_money(flt(price), currency=currency))
	else:
		text = _("Your verification runs out before then. Please bring your proof to the store to verify again, "
			"or the membership is not renewed.")
	return "<p>{0}</p>".format(text)


# ------------------------------------------------------------------ daily


def close_ended_memberships() -> int:
	"""Daily: an Active membership that does not renew and whose period has ended turns
	Cancelled (a manager cancelled it at period or term end) or Expired. Renewing ones are left to
	the renewal job."""
	today = getdate(nowdate())
	done = 0
	for row in frappe.get_all(DOCTYPE, filters={"status": ACTIVE, "current_period_end": ("<", today)},
			fields=RENEWS_FIELDS):
		if renews(row):
			continue
		ended = CANCELLED if cint(row.cancel_at_period_end) or ends_with_term(row) else EXPIRED
		frappe.db.set_value(DOCTYPE, row.name, "status", ended)
		done += 1
	if done:
		commit()
	return done


def agreement_context(doc) -> dict:
	"""Placeholders for a plan's terms (agreements.document_context, through the controller)."""
	from ffl_core.store_identity import company_brand

	plan = frappe.db.get_value(PLAN, doc.plan, ["plan_name", "price", "billing_period", "term_months"],
		as_dict=True) or frappe._dict()
	cur = frappe.get_cached_value("Company", doc.company, "default_currency") if doc.company else None
	start = getdate(doc.current_period_start or nowdate())
	end = getdate(doc.current_period_end) if doc.current_period_end else period_end(start, plan)
	term_end = doc.get("term_end") or term_window(frappe._dict(start_date=start, current_period_start=start),
		terms_of(doc, plan))[1]
	return {"plan": plan.plan_name or doc.plan, "price": fmt_money(flt(plan.price), currency=cur),
		"period": _(plan.billing_period or ""),
		"term_months": str(cint(doc.get("term_months"))) if cint(doc.get("term_months")) else "",
		"term_end": frappe.format_value(term_end, {"fieldtype": "Date"}) if term_end else "",
		"next_charge_date": frappe.format_value(add_days(end, 1), {"fieldtype": "Date"}) if cint(doc.auto_renew) else "",
		"store_name": company_brand(doc.company).get("name") or ""}


# ------------------------------------------------------------------ Memberships page


def _attach_fees(plans: list) -> None:
	"""Set ``fees`` on each plan row: its fee rows [{label, amount, charge}], in table order."""
	by_plan = {p.name: p for p in plans}
	for p in plans:
		p.fees = []
	if not by_plan:
		return
	for f in frappe.get_all("Membership Plan Fee", filters={"parenttype": PLAN, "parent": ("in", list(by_plan))},
			fields=["parent", "label", "amount", "charge"], order_by="parent asc, idx asc"):
		by_plan[f.parent].fees.append({"label": f.label, "amount": flt(f.amount), "charge": f.charge})


def _monthly(price, plan) -> float:
	return flt(price) / period_months(plan)


@frappe.whitelist()
def page_overview() -> dict:
	"""Everything the Memberships page shows above the member list, in one round trip.

	Returns:
	    {plans: [{name, active, billing_period, term_months, committed, price, fees: [{label, amount, charge}],
	    auto_renew_default, grace_enabled, grace_days, terms_template, description, max_members (people per
	    membership, the holder included), members, benefits: one line per
	    member benefit, eligibility: the verification categories it asks for}], totals: {active,
	    monthly, renewing_soon, attention}, attention: the Needs attention answer (managers only,
	    else null), can_manage: may act on memberships, can_edit_plans: may create and change plans}.
	    ``monthly`` is what the Active and Past Due members bill per month (a yearly price counts a
	    twelfth, a Whole term price its months); ``renewing_soon`` counts auto-renewing Active members charged in the next 7 days.
	"""
	frappe.only_for(READ_ROLES)
	plans = _with_eligibility(frappe.get_all(PLAN, fields=["name", "active", "billing_period", "term_months", "price",
		"auto_renew_default", "grace_enabled", "grace_days", "terms_template", "description", "max_members"],
		order_by="active desc, plan_name asc"))
	_attach_fees(plans)
	for p in plans:
		p.committed = is_committed(p)
	today = getdate(nowdate())
	live = frappe.get_all(DOCTYPE, filters={"status": ("in", (ACTIVE, PAST_DUE))}, fields=RENEWS_FIELDS)
	from ffl_core.membership_benefits import summarize_benefits

	by_plan = {p.name: p for p in plans}
	for p in plans:
		p.members = 0
		p.benefits = summarize_benefits(p.name)
	monthly = renewing = 0
	for m in live:
		p = by_plan.get(m.plan)
		if p:
			p.members += 1
			monthly += _monthly(p.price, p)
		# Charged the day after the period ends: within the next 7 days.
		if m.status == ACTIVE and renews(m) and m.current_period_end \
				and add_days(today, -1) <= getdate(m.current_period_end) <= add_days(today, 6):
			renewing += 1
	can_manage = bool(set(frappe.get_roles()) & set(CUSTOMER_MANAGER_ROLES))
	attention = needs_attention() if can_manage else None
	return {"plans": plans, "attention": attention, "can_manage": can_manage,
		"can_edit_plans": bool(frappe.has_permission(PLAN, "create")),
		"totals": {"active": sum(1 for m in live if m.status == ACTIVE), "monthly": flt(monthly, 2),
			"renewing_soon": renewing, "attention": len(attention["rows"]) if attention else None}}


PAGE_SIZE = 50


@frappe.whitelist()
def page_members(plan: str | None = None, status: str | None = None, search: str | None = None,
		start: int = 0) -> dict:
	"""One page of the Memberships page's member list, by customer name.

	Args:
	    plan: Membership Plan name; blank = every plan.
	    status: Membership status; blank = every status.
	    search: Part of the holder's or a member's name, id or mobile number; blank = everyone.
	    start: Rows to skip (paging, 50 a page).

	Returns:
	    {rows: [{name, customer, customer_name, plan, status, next_charge_date, ends_on, auto_renew,
	    card_summary, members: how many family or group members share it}], more: whether another
	    page follows}. A search also finds the memberships a matching member shares.
	"""
	frappe.only_for(READ_ROLES)
	filters = {}
	if plan:
		filters["plan"] = plan
	if status:
		filters["status"] = status
	search = (search or "").strip()
	if search:
		like = f"%{search}%"
		customers = frappe.get_all("Customer", or_filters={"name": ("like", like), "customer_name": ("like", like),
			"mobile_no": ("like", like)}, pluck="name", limit=500)  # lazy: 500 matching customers, paginate if a store outgrows it
		if not customers:
			return {"rows": [], "more": False}
		# A family or group member finds the membership they share too.
		shared = frappe.get_all(MEMBER_ROW, filters={"customer": ("in", customers), "parenttype": DOCTYPE,
			"parentfield": "members"}, pluck="parent")
		held = frappe.get_all(DOCTYPE, filters={"customer": ("in", customers)}, pluck="name")
		filters["name"] = ("in", sorted(set(held) | set(shared)) or [""])
	found = frappe.get_all(DOCTYPE, filters=filters, fields=[*RENEWS_FIELDS, "customer", "customer_name", "saved_card"],
		order_by="customer_name asc, name asc", limit_start=cint(start), limit_page_length=PAGE_SIZE + 1)
	more = len(found) > PAGE_SIZE
	found = found[:PAGE_SIZE]
	cards = {}
	card_names = sorted({m.saved_card for m in found if m.saved_card})
	if card_names and frappe.db.exists("DocType", "Saved Card"):
		cards = dict(frappe.get_all("Saved Card", filters={"name": ("in", card_names)},
			fields=["name", "card_summary"], as_list=True))
	counts = dict(frappe.db.sql(f"""select parent, count(*) from `tab{MEMBER_ROW}` where parenttype = %s
		and parentfield = 'members' and parent in %s group by parent""", (DOCTYPE, [m.name for m in found])))\
		if found else {}
	today = getdate(nowdate())
	rows = []
	for m in found:
		end = getdate(m.current_period_end) if m.current_period_end else None
		renewing = renews(m) and m.status in (ACTIVE, PAST_DUE)
		ends_on = end if cint(m.cancel_at_period_end) else getdate(m.term_end) if cint(m.cancel_at_term_end) \
			and m.term_end else None
		rows.append({"name": m.name, "customer": m.customer, "customer_name": m.customer_name, "plan": m.plan,
			"status": m.status, "auto_renew": cint(m.auto_renew),
			# An overdue renewal has no next charge to show (Needs attention lists it).
			"next_charge_date": add_days(end, 1) if renewing and end and end >= today else None,
			"ends_on": ends_on if m.status in LIVE else None,
			"card_summary": cards.get(m.saved_card) or "", "members": cint(counts.get(m.name))})
	return {"rows": rows, "more": more}
