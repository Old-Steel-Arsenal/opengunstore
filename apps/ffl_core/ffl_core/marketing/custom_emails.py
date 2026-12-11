"""Custom automatic emails: ones staff add in Marketing Settings › Automatic emails (a Marketing Custom
Email), beside the five the code ships.

A custom email is a trigger, a delay in days, an optional filter and a Marketing Template:

* **Joined the list**: a contact's first ``Subscribed`` event, ever: a form sent again, a re-subscribe, a
  list import and the one-off subscribing of the store's existing customers are not joins. Once per
  contact, ever.
* **Web order completed**: a web order this POS saw turn ``completed`` (``completed_at``), still completed,
  not cancelled in the POS, not fully refunded. Once per order.
* **Store purchase**: a submitted counter sale (POS Invoice, not a return, not the pickup ticket of a web,
  GunBroker or counter order) that nothing was returned against, sent to the marketing contacts of its customer (the contact's customer link, or the
  customer's own address). Once per sale and address.
  # lazy: counter sales only; a Sales Invoice made at the counter (special orders) is not a trigger.
  # Upgrade path: read non-consolidated Sales Invoices that are not web, GunBroker or membership ones.

Item groups (purchase triggers only): the order or sale has a line in one of them or below them; that
line's item is ``item_name``. Include / exclude tags: the contact has one of the include tags (when
there are any) and none of the exclude tags.

Every one is ``marketing`` mail, so only ``Subscribed`` contacts get it, and it goes through
``automations.deliver`` (the mode, the dry run, at most one mail per dedupe key). On top of that, it is
not sent (and asked again on the next run, until it is :data:`STALE`):

* while the contact is not ``Subscribed``, or not in the tag audience;
* when the contact bought again (a paid web order or a counter sale) after the trigger: the newer
  purchase has its own turn (for Joined the list, a purchase within :data:`GRACE` of joining is the one
  they joined at, and does not count);
* when the contact was sent any mail from the marketing system (campaigns, automatic emails, service
  notices included) in the last :data:`QUIET` (the frequency cap; in a dry run, its own ``Would send``
  count too).

Like the built-in ones, it answers only what came due (trigger + delay) while it was in its current
mode and within :data:`STALE` of now; saving its settings counts as a new start, so an edit never mails
a backlog either.

Every template sent this way gets the same variables (:data:`SAMPLE`): ``shop_url``, ``item_name`` and
``order_number`` (blank where the trigger has none).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, SETTINGS, automations, mailer, tags, templating
from ffl_core.marketing.contacts import SENT, SUBSCRIBED, normalize_email, plain_text

DOCTYPE = "Marketing Custom Email"
JOINED, WEB_ORDER, STORE_SALE = "Joined the list", "Web order completed", "Store purchase"
TRIGGERS = (JOINED, WEB_ORDER, STORE_SALE)
PREFIX = "custom-"
MAX_DELAY = 365
STALE = timedelta(days=3)    # due longer ago than this: not sent
QUIET = timedelta(hours=16)  # no custom email within this long of any marketing mail to the same contact
# A purchase this soon after joining is the one they joined at (checkout), not a new one; a day, because the
# POS may file a web order hours after it was placed.
GRACE = timedelta(days=1)
# lazy: 100 mails per custom email per run (hourly); upgrade path: raise it.
BATCH = 100
ORDER, COMPLETED, CANCELLED = "Woo Online Order", "completed", "Cancelled"
SAMPLE = {"shop_url": "https://example.com/shop/", "item_name": "Example Rifle", "order_number": "1001"}
_SLUG_CAP = 36   # the key ends up in dedupe keys of at most 80 characters, with an invoice name after it


@dataclass
class Candidate:
	email: str
	at: object                 # when the trigger happened
	dedupe: str
	values: dict = field(default_factory=dict)
	order: str | None = None   # the web order that triggered it
	invoice: str | None = None  # the counter sale that triggered it


# ── the registry's side ────────────────────────────────────────────────────────────────────────────────


def automations_on_file() -> dict[str, automations.Automation]:
	"""Every custom email as an ``automations.Automation``, by key (its name)."""
	if not frappe.db.table_exists(DOCTYPE):
		return {}
	return {row.name: automations.Automation(key=row.name, label=row.label, template=row.template,
		category=mailer.MARKETING, sample=dict(SAMPLE), custom=True)
		for row in frappe.get_all(DOCTYPE, fields=["name", "label", "template"], order_by="creation asc")}


def new_key(label: str) -> str:
	"""``custom-<slug of label>``, made unique against the custom emails on file and the built-in keys."""
	slug = re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-")[:_SLUG_CAP].strip("-") or "email"
	taken = set(automations.registry())
	key, n = f"{PREFIX}{slug}", 2
	# A key a deleted email used is never given again: its mail and events would count as this one's.
	while key in taken or frappe.db.exists(DOCTYPE, key) or frappe.db.exists(EVENT, {"mail": key}):
		key, n = f"{PREFIX}{slug}-{n}", n + 1
	return key


def validate(doc) -> None:
	"""The custom email's form, on save."""
	doc.label = plain_text(doc.label, 60)
	if not doc.label:
		frappe.throw(_("Name the email."), frappe.MandatoryError)
	if doc.trigger not in TRIGGERS:
		frappe.throw(_("Pick a trigger."))
	doc.delay_days = cint(doc.delay_days)
	if not 0 <= doc.delay_days <= MAX_DELAY:
		frappe.throw(_("Days after is 0 to {0}.").format(MAX_DELAY))
	for fieldname in ("include_tags", "exclude_tags"):
		values = [part.strip() for part in str(doc.get(fieldname) or "").split(",") if part.strip()]
		bad = [value for value in values if not tags.is_slug(value)]
		if bad:
			frappe.throw(_("Not a tag: {0}").format(frappe.utils.escape_html(plain_text(bad[0], 60))))
		doc.set(fieldname, ", ".join(dict.fromkeys(values)) or None)
	if doc.trigger == JOINED:
		doc.set("item_groups", [])
	templating.check(templating.stored(doc.template), SAMPLE)


def restart(doc) -> None:
	"""After a save: a custom email that is on starts over from now (``since``), so what an edit makes due
	from the past is never sent."""
	if doc.is_new() or automations.mode(doc.name) == automations.OFF:
		return
	frappe.db.set_value(automations.ROW, {"parent": SETTINGS, "parenttype": SETTINGS, "key": doc.name},
		"since", now_datetime())


def removed(doc) -> None:
	"""On delete: its row in Marketing Settings goes with it."""
	frappe.db.delete(automations.ROW, {"parent": SETTINGS, "parenttype": SETTINGS, "key": doc.name})


# ── sending ────────────────────────────────────────────────────────────────────────────────────────────


def due() -> dict:
	"""Scheduler (hourly): each custom email that is on, for what came due (module docstring). Returns
	``{key: automations.run's counts}`` for the ones looked at."""
	if not frappe.db.table_exists(DOCTYPE):
		return {}
	from ffl_core.marketing.campaigns import cannot_send

	out = {}
	held = None
	for key in frappe.get_all(DOCTYPE, pluck="name", order_by="creation asc"):
		current, start = automations.active_mode(key), automations.since(key)
		if current == automations.OFF or not start:
			continue
		dry = current == automations.DRY_RUN
		if not dry:
			held = bool(cannot_send()) if held is None else held
			if held:   # nothing written, the next run looks again
				continue
		out[key] = run(frappe.get_doc(DOCTYPE, key), start, dry=dry)
	return out


def run(doc, start, *, dry: bool) -> dict:
	now = now_datetime()
	delay = timedelta(days=cint(doc.delay_days))
	earliest = max(get_datetime(start), now - STALE) - delay
	found = {JOINED: _joined, WEB_ORDER: _web_orders, STORE_SALE: _store_sales}[doc.trigger](
		doc, earliest, now - delay, dry=dry)
	picked: dict[str, Candidate] = {}
	for candidate in found:
		# Only what can go now takes a place in the batch: what waits (status, audience, bought again,
		# quiet) logs nothing and would otherwise take the same places every run.
		if not _done(candidate, dry=dry) and not blocked(doc, candidate, dry=dry):
			picked[f"{len(picked)}:{candidate.order or candidate.invoice or ''}"] = candidate
			if len(picked) >= BATCH:
				break
	return automations.run(list(picked), lambda ref: send(doc, picked[ref], dry=dry), title=f"{doc.label} email failed")


def blocked(doc, candidate: Candidate, *, dry: bool) -> str | None:
	"""Why *candidate*'s mail waits (``not_subscribed``, ``not_in_audience``, ``bought_again``, ``quiet``),
	or None when it can go."""
	email = candidate.email
	if frappe.db.get_value(CONTACT, email, "status") != SUBSCRIBED:
		return "not_subscribed"
	if not in_audience(doc, email):
		return "not_in_audience"
	# Someone who subscribes at checkout buys at the same moment: that purchase is not "again".
	after = get_datetime(candidate.at) + (GRACE if doc.trigger == JOINED else timedelta())
	if bought_since(email, after, order=candidate.order, invoice=candidate.invoice):
		return "bought_again"
	recent = {"contact": email, "occurred_at": (">=", now_datetime() - QUIET)}
	if frappe.db.exists(EVENT, {**recent, "kind": SENT}) or (dry and frappe.db.exists(EVENT,
			{**recent, "kind": automations.WOULD_SEND, "campaign": ("like", f"{automations.DRY}%")})):
		return "quiet"
	return None


def send(doc, candidate: Candidate, *, dry: bool) -> str:
	"""One mail, if it should go now: ``automations.deliver``'s answer, or why it waits (:func:`blocked`)."""
	why = blocked(doc, candidate, dry=dry)
	if why:
		return why
	from ffl_core.marketing.welcome import shop_url

	values = {"shop_url": shop_url(), "item_name": "", "order_number": "", **candidate.values}
	return automations.deliver(doc.name, candidate.email, candidate.dedupe, values)


def _done(candidate: Candidate, *, dry: bool) -> bool:
	campaign = f"{automations.DRY}{candidate.dedupe}" if dry else candidate.dedupe
	return bool(frappe.db.exists(EVENT, {"contact": candidate.email, "campaign": campaign}))


def in_audience(doc, email: str) -> bool:
	have = set(tags.of(email))
	include, exclude = _tags(doc.include_tags), _tags(doc.exclude_tags)
	return (not include or bool(have & include)) and not have & exclude


def _tags(value) -> set[str]:
	return {part.strip() for part in str(value or "").split(",") if part.strip()}


# ── the triggers ───────────────────────────────────────────────────────────────────────────────────────


def _joined(doc, start, end, *, dry: bool) -> list[Candidate]:
	rows = frappe.get_all(EVENT, filters={"kind": SUBSCRIBED, "occurred_at": ("between", (start, end))},
		fields=["name", "contact", "occurred_at", "detail"], order_by="occurred_at asc, creation asc")
	seen, out = set(), []
	for row in rows:
		if not row.contact or row.contact in seen:
			continue
		seen.add(row.contact)
		if is_join(row):
			out.append(Candidate(row.contact, row.occurred_at, doc.name))
	return out


def is_join(event) -> bool:
	"""*event* (a ``Subscribed`` event) is its contact's first, and not from a list import or the one-off
	subscribing of existing store customers."""
	from ffl_core.marketing.lists import IMPORT

	detail = _json(event.detail)
	if str(detail.get("source") or "").startswith(IMPORT) or detail.get("backfill"):
		return False
	return not frappe.db.exists(EVENT, {"contact": event.contact, "kind": SUBSCRIBED, "name": ("!=", event.name),
		"occurred_at": ("<=", event.occurred_at)})


def _json(value) -> dict:
	try:
		parsed = frappe.parse_json(value) if value else {}
	except ValueError:
		return {}
	return parsed if isinstance(parsed, dict) else {}


def _web_orders(doc, start, end, *, dry: bool) -> list[Candidate]:
	if not frappe.db.table_exists(ORDER):
		return []
	from ffl_core.marketing.reviews import fully_refunded

	groups = allowed_groups(doc)
	out = []
	for row in frappe.get_all(ORDER, filters={"completed_at": ("between", (start, end)), "woo_status": COMPLETED,
			"order_status": ("!=", CANCELLED)}, fields=["name", "woo_order_id", "customer_email", "completed_at"],
			order_by="completed_at asc"):
		email = normalize_email(row.customer_email)
		if not row.woo_order_id or not email or not frappe.db.exists(CONTACT, email):
			continue
		candidate = Candidate(email, row.completed_at, f"{doc.name}:w{row.woo_order_id}", order=row.name)
		if _done(candidate, dry=dry):
			continue
		order = frappe.get_doc(ORDER, row.name)
		if fully_refunded(order):
			continue
		codes = [line.item_code for line in order.lines if line.item_code]
		items = {item.name: item for item in frappe.get_all("Item", filters={"name": ("in", codes or [""])},
			fields=["name", "item_name", "item_group"])}
		item = _first_item([items[code] for code in codes if code in items], groups)
		if item is None:
			continue
		candidate.values = {"item_name": item.item_name or "", "order_number": str(row.woo_order_id)}
		out.append(candidate)
	return out


def _store_sales(doc, start, end, *, dry: bool) -> list[Candidate]:
	groups = allowed_groups(doc)
	sales = frappe.db.sql(f"""select p.name, p.customer, timestamp(p.posting_date, p.posting_time) as at
		from `tabPOS Invoice` p
		where p.docstatus = 1 and p.is_return = 0 and p.customer is not null{counter_sale("p")}
			and p.posting_date between date(%(start)s) and date(%(end)s)
			and timestamp(p.posting_date, p.posting_time) between %(start)s and %(end)s
			and not exists (select 1 from `tabPOS Invoice` r
				where r.return_against = p.name and r.is_return = 1 and r.docstatus = 1)
		order by at asc""", {"start": start, "end": end}, as_dict=True)
	out = []
	for sale in sales:
		lines = frappe.get_all("POS Invoice Item", filters={"parent": sale.name, "parenttype": "POS Invoice"},
			fields=["item_name", "item_group"], order_by="idx asc")
		item = _first_item(lines, groups)
		if item is None:
			continue
		for email in contacts_of(sale.customer):
			out.append(Candidate(email, sale.at, f"{doc.name}:s{sale.name}", invoice=sale.name,
				values={"item_name": item.item_name or ""}))
	return out


def _first_item(items, groups: set[str] | None):
	"""The first of *items* in *groups*; None when none is. Without a filter the first item, or one with no
	name when there is none (an order of lines the POS has no Item for still counts)."""
	if groups is None:
		return items[0] if items else frappe._dict(item_name="")
	return next((item for item in items if item.item_group in groups), None)


def allowed_groups(doc) -> set[str] | None:
	"""The item groups the email's filter names, with every group below them; None when it has no filter."""
	names = [row.item_group for row in doc.get("item_groups") or [] if row.item_group]
	if doc.trigger == JOINED or not names:
		return None
	out = set()
	for group in frappe.get_all("Item Group", filters={"name": ("in", names)}, fields=["lft", "rgt"]):
		out.update(frappe.get_all("Item Group", filters={"lft": (">=", group.lft), "rgt": ("<=", group.rgt)},
			pluck="name"))
	return out


def contacts_of(customer: str) -> list[str]:
	"""The marketing contacts of *customer*: linked to it, or the customer's own address."""
	found = frappe.get_all(CONTACT, filters={"customer": customer}, pluck="name", order_by="creation asc")
	own = normalize_email(frappe.db.get_value("Customer", customer, "email_id"))
	if own and own not in found and frappe.db.exists(CONTACT, own):
		found.append(own)
	return found


def bought_since(email: str, at, *, order: str | None = None, invoice: str | None = None) -> bool:
	"""True when *email* placed a web order that is paid (:data:`PAID`, not cancelled), or its customer made
	a counter sale, after *at* (other than the *order* or *invoice* that triggered the mail)."""
	if frappe.db.table_exists(ORDER) and frappe.db.exists(ORDER, {"customer_email": email,
			"creation": (">", at), "woo_status": ("in", paid_statuses()), "order_status": ("!=", CANCELLED),
			"name": ("!=", order or "")}):
		return True
	from ffl_core.marketing.customers import customers_of

	customers = customers_of(email)
	if not customers:
		return False
	return bool(frappe.db.sql(f"""select 1 from `tabPOS Invoice` p
		where p.customer in %(customers)s and p.docstatus = 1 and p.is_return = 0 and p.name != %(invoice)s{counter_sale("p")}
			and p.posting_date >= date(%(at)s) and timestamp(p.posting_date, p.posting_time) > %(at)s limit 1""",
		{"customers": tuple(customers), "invoice": invoice or "", "at": at}))


def counter_sale(alias: str) -> str:
	"""SQL that keeps out the POS Invoices that are not a sale made at the counter: the pickup ticket of a
	web or GunBroker order (``channel_invoice``) or of a counter order (``ffl_counter_order``), whose
	purchase is that order's."""
	from ffl_core.compliance.channel_invoice import CHANNEL_INVOICE_FIELDS

	return "".join(f" and coalesce({alias}.`{field}`, '') = ''"
		for field in (*CHANNEL_INVOICE_FIELDS, "ffl_counter_order") if frappe.db.has_column("POS Invoice", field))


def paid_statuses() -> list[str]:
	"""The WooCommerce statuses of a paid web order, as the web-order fulfilment reads them (only asked
	where Woo Online Order exists, so ffl_woo_sync is installed)."""
	from ffl_woo_sync.woocommerce.fulfillment import _PAID_STATUSES

	return sorted(_PAID_STATUSES)
