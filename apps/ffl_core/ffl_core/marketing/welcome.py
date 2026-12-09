"""Welcome email: one per new subscriber, carrying the website's signup coupon when the website gives one.

Who gets one (each rule keeps someone from mail, none adds anyone):

* someone whose website form (``contact.subscribed``, ``events.contact_subscribed``) was their first
  consent: the event that moved the contact from ``Not Subscribed`` to ``Subscribed`` carries
  ``joined``. Submitting the form again, a second form, subscribing again after unsubscribing (which
  no form can undo) and a contact already ``Subscribed`` another way (the store's customers, an import)
  never carry it. Forms whose ``source`` starts with :data:`FLUENT_FORMS` are left out; a model alert or
  back-in-stock form counts as subscribing;
* that form came in while the automation was in its current mode (``automations.since``) and within
  :data:`STALE` of now: switching on never mails the people who subscribed before, and a scheduler
  that stopped for a while does not mail a backlog;
* the contact is ``Subscribed`` when the mail goes (``marketing`` mail) and does not carry the
  ``welcomed`` tag (the previous email plugin's mark of a welcome it sent);
* at most one per address, ever: the dedupe key is ``welcome``.

The coupon. The rules of who may have one stay on the website (``POST ffl-core/v1/signup-coupon``,
one coupon per mailbox, ever); the POS asks once per address and keeps the answer in a Marketing
Signup Coupon, committed before the mail is queued, so a mail that fails is sent again with the same
code. The website is not asked:

* in a dry run, or while live mail is held (``campaigns.cannot_send``): no code is made for a mail that
  does not go;
* for someone the POS already knows as a buyer (:func:`has_orders`): their welcome has no coupon;
* for a contact no longer ``Subscribed``, or one already welcomed.

The website's answer: a code (the mail carries it), a reason it gives none (``disabled``,
``no_amount``, ``already_issued``, ``unavailable``: the mail goes without a coupon, as it does today),
or anything else (``failed``, an HTTP error, a timeout, no website set up): no mail now, the next run
asks again, until the form is :data:`STALE` and nothing is sent at all. :data:`UNANSWERED` of those in
a row end the run's asking (each waits for the client's timeout); those already answered are mailed.
A kept coupon rides the welcome whoever it goes to (a buyer only decides whether the website is
asked); one that has expired by the time the mail goes is left out of it.
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, automations, contacts, mailer, tags, templating
from ffl_core.marketing.contacts import SUBSCRIBED
from ffl_core.marketing.track import is_web_url
from ffl_core.utils import commit

KEY = "welcome"
DEDUPE = "welcome"   # one campaign for every welcome: ``sent:welcome:<email>`` is once per address
COUPON = "Marketing Signup Coupon"
FLUENT_FORMS = "Fluent Forms: "
WELCOMED = "welcomed"
STALE = timedelta(days=3)   # a welcome this late is not sent
# lazy: 100 welcomes per run (every few minutes; a busy shop signs up a few dozen a day); upgrade path: raise it.
BATCH = 100
ROUTE, NAMESPACE = "signup-coupon", "ffl-core/v1"
# The website's reasons for giving no coupon that will not change on asking again: the welcome goes without one.
NO_COUPON = ("disabled", "no_amount", "already_issued", "unavailable")
_SAVEPOINT = "mkt_signup_coupon"
UNANSWERED = 3   # questions in a row the website leaves unanswered that end a run's asking
# A welcome without a coupon: the template's coupon variables, empty.
NO_COUPON_VALUES = {"coupon_code": "", "coupon_label": "", "coupon_last_day": "", "coupon_minimum": "",
	"coupon_has_exclusions": False}

automation = automations.register(automations.Automation(
	key=KEY, label="Welcome", template="welcome", category=mailer.MARKETING,
	default=templating.Stored(
		subject="Welcome to {{ brand.name }}{% if coupon_code %}: {{ coupon_label }} inside{% endif %}",
		preheader="{% if coupon_code %}Your {{ coupon_label }} code is inside.{% else %}First look at what comes in.{% endif %}",
		body=(
			'<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }},</p>\n'
			'<p style="margin:0 0 16px 0;">Thanks for joining the {{ brand.name }} list. You will hear from us '
			'when new pieces come in, before most people see them.</p>\n'
			'{% if coupon_code %}'
			'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 24px 0;'
			'border:2px dashed #111111;"><tr><td align="center" style="padding:20px;">\n'
			'<p style="margin:0 0 8px 0;font-size:18px;font-weight:bold;">{{ coupon_label }} your first order</p>\n'
			'<p style="margin:0 0 8px 0;font-size:24px;font-weight:bold;letter-spacing:2px;font-family:Courier,monospace;">'
			'{{ coupon_code }}</p>\n'
			'{% if coupon_last_day %}<p style="margin:0 0 8px 0;font-weight:bold;">Good through {{ coupon_last_day }}</p>\n{% endif %}'
			'{% if coupon_minimum %}<p style="margin:0 0 4px 0;font-size:13px;">Valid on orders over {{ coupon_minimum }}.</p>\n{% endif %}'
			'{% if coupon_has_exclusions %}<p style="margin:0 0 4px 0;font-size:13px;">A small number of products are excluded.</p>\n{% endif %}'
			'<p style="margin:0;font-size:13px;">Single use, tied to this email address.</p>\n'
			'</td></tr></table>\n'
			'{% endif %}'
			'{% if shop_url %}<p style="margin:0 0 24px 0;"><a href="{{ track(shop_url) }}" style="display:inline-block;'
			'padding:10px 20px;background-color:#111111;color:#ffffff;text-decoration:none;font-weight:bold;'
			'border-radius:4px;">Shop now</a></p>\n{% endif %}'
			'<p style="margin:0;">Questions? Reply to this email.</p>'
		)),
	sample={"shop_url": "https://example.com/shop/", "coupon_code": "ABCD2345", "coupon_label": "$20 off",
		"coupon_last_day": "Saturday, December 12", "coupon_minimum": "$100", "coupon_has_exclusions": True},
))


def due() -> dict:
	"""Scheduler (every few minutes): welcome the new subscribers (module docstring). Returns
	``automations.run``'s counts, or ``{}`` when nothing was looked at."""
	current = automations.active_mode(KEY)
	start = automations.since(KEY)
	if current == automations.OFF or not start:
		return {}
	dry = current == automations.DRY_RUN
	if not dry:
		from ffl_core.marketing.campaigns import cannot_send

		if cannot_send():   # held: nothing asked, nothing written; the next run looks again
			return {}
	picked = pending(dry)
	if not dry:
		unanswered = 0
		for event in picked:
			unanswered = unanswered + 1 if prepare(event) == "asked_later" else 0
			if unanswered >= UNANSWERED:   # the website is not answering: the rest are asked next run
				break
	return automations.run(picked, lambda event: welcome(event, dry=dry), title="Welcome email failed")


def pending(dry: bool) -> list[str]:
	"""The ``contact.subscribed`` events due a welcome, oldest first, one per contact, at most
	:data:`BATCH`: a first consent from a form other than Fluent Forms, since the mode changed and within
	:data:`STALE`, whose contact has had no welcome in this mode (sent, skipped or would send)."""
	start = automations.since(KEY)
	if not start:
		return []
	earliest = max(get_datetime(start), now_datetime() - STALE)
	rows = frappe.get_all(EVENT, filters={"kind": SUBSCRIBED, "dedupe_key": ("like", "web:%"),
		"occurred_at": (">=", earliest)}, fields=["name", "contact", "detail"], order_by="occurred_at asc, creation asc")
	seen, picked = set(), []
	for row in rows:
		detail = _json(row.detail)
		if not detail.get("joined") or str(detail.get("source") or "").startswith(FLUENT_FORMS) or row.contact in seen:
			continue
		seen.add(row.contact)
		if not done(row.contact, dry=dry):
			picked.append(row.name)
			if len(picked) >= BATCH:
				break
	return picked


def done(email: str, *, dry: bool) -> bool:
	"""Anything logged for *email*'s welcome in that mode (sent, skipped, would send)."""
	return bool(frappe.db.exists(EVENT, {"contact": email, "campaign": f"{automations.DRY}{DEDUPE}" if dry else DEDUPE}))


def welcomed_before(email: str) -> bool:
	return WELCOMED in tags.of(email)


def prepare(event: str) -> str:
	"""Ask the website for the coupon of *event*'s contact, once, when its welcome may carry one, and keep
	the answer (committed). Returns what happened: ``kept`` (an answer is on file now), ``none`` (no
	coupon to ask for), ``asked_later`` (the website gave no answer to keep). Never raises: a failure
	is logged under the event's name and the welcome waits for the next run."""
	frappe.db.savepoint(_SAVEPOINT)
	try:
		email = frappe.db.get_value(EVENT, event, "contact")
		if not email or not wants_coupon(email):
			return "none"
		if frappe.db.exists(COUPON, email):
			return "kept"
		answer = ask(email)
		if answer is None:
			return "asked_later"
		frappe.get_doc({"doctype": COUPON, "contact": email, "asked_at": now_datetime(), **answer}).insert(
			ignore_permissions=True)
	except frappe.DuplicateEntryError:   # a run beside this one kept it first
		frappe.db.rollback(save_point=_SAVEPOINT)
		frappe.clear_last_message()
		return "kept"
	except Exception:
		frappe.db.rollback(save_point=_SAVEPOINT)
		frappe.log_error(title="Signup coupon not kept", message=f"{event}\n{frappe.get_traceback()}")
		return "asked_later"
	commit()   # kept before any mail is queued: a retry sends this code, and the website is not asked again
	return "kept"


def wants_coupon(email: str) -> bool:
	"""The welcome to *email* may carry a coupon: the contact is ``Subscribed``, not welcomed before,
	and not a buyer the POS knows (:func:`has_orders`)."""
	return (frappe.db.get_value(CONTACT, email, "status") == SUBSCRIBED and not welcomed_before(email)
		and not has_orders(email))


def has_orders(email: str) -> bool:
	"""True when the POS knows *email* as a buyer: a web order (Woo Online Order) placed with that
	address, in any state; or a submitted Sales Invoice or POS Invoice of a Customer the address belongs
	to (the contact's customer link, or a Customer whose email is the address)."""
	if frappe.db.table_exists("Woo Online Order") and frappe.db.exists("Woo Online Order", {"customer_email": email}):
		return True
	customers = set(frappe.get_all("Customer", filters={"email_id": email}, pluck="name"))
	linked = frappe.db.get_value(CONTACT, email, "customer")
	if linked:
		customers.add(linked)
	if not customers:
		return False
	return any(frappe.db.exists(doctype, {"customer": ("in", list(customers)), "docstatus": 1})
		for doctype in ("Sales Invoice", "POS Invoice"))


def ask(email: str) -> dict | None:
	"""``POST ffl-core/v1/signup-coupon`` for *email*: the fields to keep, or None when the answer is
	not one to keep (``failed``, an unknown reason, an HTTP error, a timeout, no website set up)."""
	try:
		from ffl_woo_sync.woocommerce.client import RETAIL_SITE, WooCommerceClient

		answer = WooCommerceClient.from_settings(RETAIL_SITE).post(ROUTE, namespace=NAMESPACE, json={"email": email})
	except Exception:   # the website is down, slow or not set up: asked again on the next run
		return None
	if not isinstance(answer, dict):
		return None
	code = contacts.plain_text(answer.get("code") if isinstance(answer.get("code"), str) else "", 60)
	if not code:
		reason = answer.get("reason")
		return {"reason": reason} if answer.get("code") is None and reason in NO_COUPON else None
	return {"code": code, "label": contacts.plain_text(answer.get("label"), 60) or None,
		"minimum": contacts.plain_text(answer.get("minimum"), 20) or None,
		"expires_at": contacts.to_system_datetime(answer.get("expires_at")),
		"has_exclusions": 1 if answer.get("has_exclusions") is True else 0}


def coupon_values(row) -> dict:
	"""A kept coupon as the template's variables; ``{}`` when it has no code or has expired."""
	if not row or not row.code or (row.expires_at and get_datetime(row.expires_at) <= now_datetime()):
		return {}
	minimum = flt(row.minimum)
	return {"coupon_code": row.code, "coupon_label": row.label or "A discount",
		"coupon_last_day": last_day(row.expires_at), "coupon_minimum": money(minimum) if minimum > 0 else "",
		"coupon_has_exclusions": bool(row.has_exclusions)}


def last_day(expires_at) -> str:
	"""The last day a coupon works, as the website prints it: one second before it dies, in this site's
	time zone (``expires_at`` is kept in it)."""
	if not expires_at:
		return ""
	day = get_datetime(expires_at) - timedelta(seconds=1)
	return f"{day:%A, %B} {day.day}"


def money(amount: float) -> str:
	return f"${amount:,.0f}" if amount == int(amount) else f"${amount:,.2f}"


def shop_url() -> str:
	"""The store's address (WooCommerce Settings), "" when it is not a web address."""
	if not frappe.db.exists("DocType", "WooCommerce Settings"):
		return ""
	url = (frappe.db.get_single_value("WooCommerce Settings", "store_url") or "").strip().rstrip("/")
	return f"{url}/" if url and is_web_url(url) else ""


def welcome(event: str, *, dry: bool) -> str:
	"""The welcome for *event*'s contact, if it should go (module docstring): ``automations.deliver``'s
	answer, or why not (``gone``, ``welcomed_before``, ``coupon_pending``)."""
	email = frappe.db.get_value(EVENT, event, "contact")
	if not email or not frappe.db.exists(CONTACT, email):
		return "gone"
	if welcomed_before(email):
		return "welcomed_before"
	values = {"shop_url": shop_url(), **NO_COUPON_VALUES}
	if not dry:
		# A kept coupon always rides (whatever happened since it was asked for: it is this person's).
		row = frappe.db.get_value(COUPON, email, ["code", "label", "minimum", "expires_at", "has_exclusions"], as_dict=True)
		if row:
			values.update(coupon_values(row))
		elif wants_coupon(email):
			return "coupon_pending"   # the website has not answered yet: no welcome without its coupon
	return automations.deliver(KEY, email, DEDUPE, values)


def _json(value) -> dict:
	try:
		parsed = frappe.parse_json(value) if value else {}
	except ValueError:
		return {}
	return parsed if isinstance(parsed, dict) else {}
