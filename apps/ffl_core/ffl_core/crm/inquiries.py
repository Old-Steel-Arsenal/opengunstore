"""A website inquiry on CRM: a price request on a hidden-price gun, a sell-your-gun form, a question.

The website relays public form input through ``ffl_woo_sync``'s ``web_inquiry`` endpoint. It is filed
on the newest open deal a contact with that email is on; with none, a Contact of a Customer gets a new
deal, and anyone else goes on their existing CRM Lead (not converted, not other mail), or a new one. What a new lead or deal makes is shared with the
team (``share_with_team``); an existing record keeps its owner, status and sharing. The inquiry is an
FCRM Note, and the gun asked about (a SKU of an Item the POS knows) a line of the record's products.
The same text is also a received mail from the customer on the record (:func:`_file_mail`: a
Communication with no Email Account, so the mail rules leave it alone): it shows with the record's
mail, Reply answers the customer, CRM counts it as a message waiting for an answer, and a record nobody
owns is assigned as a customer's incoming mail is (``crm.routing``). Nothing is emailed to the customer.

A sell-your-gun request is the exception: it always makes a deal of its own (``crm.sell_requests``), the
form's known fields on it and the rest in its note, titled with the reference the seller was shown.

Every field is public input: capped, and stored escaped. The note keeps the website's event id
(:data:`EVENT_FIELD`, indexed), which is how a repeat of the same event is told from a new one.
"""
from __future__ import annotations

import hashlib

import frappe
from frappe import _
from frappe.utils import escape_html, validate_email_address
from frappe.utils.synchronization import filelock

from ffl_core.crm import arrival_draft, installed, memory, routing, sell_requests, team
from ffl_core.crm.deal import add_product_row
from ffl_core.crm.deals import DEAL, open_deal_for, reopen
from ffl_core.crm.mail import LEAD, OTHER_MAIL, _customer_contact, _new_lead, share_with_team, to_deal
from ffl_core.crm.web_orders import NOTE, _open_deal
from ffl_core.utils import commit

MAP_PRICE, SELL_GUN, ASK = "map_price", "sell_gun", "ask"
KINDS = {MAP_PRICE: "price request", SELL_GUN: "sell-your-gun request", ASK: "question"}
# FCRM Note: the website's event id (crm.setup.CUSTOM_FIELDS).
EVENT_FIELD = "ffl_event_id"
_SAVEPOINT = "ffl_crm_inquiry_mail"
MAX_DETAILS, MAX_PHOTOS = 40, 12
# Field caps: the longest a real form value is, with room.
CAP = {"event_id": 80, "name": 140, "phone": 40, "message": 5000, "sku": 140, "url": 500, "label": 80, "value": 1000}


def _text(value, cap: str) -> str:
	return str(value if value is not None else "").strip()[:CAP[cap]]


def _html_lines(*lines: str) -> str:
	return "".join(f"<p>{line}</p>" for line in lines if line)


def _note_html(phone: str, message: str, sku: str, url: str, details: dict, photos: list[str]) -> str:
	lines = [escape_html(message).replace("\n", "<br>")]
	if phone:
		lines.append(escape_html(_("Phone: {0}").format(phone)))
	if sku or url:
		label = escape_html(sku or url)
		lines.append(escape_html(_("Product")) + ": " + (f'<a href="{escape_html(url)}">{label}</a>' if url else label))
	html = _html_lines(*lines)
	if details:
		html += "<ul>" + "".join(f"<li><b>{escape_html(k)}</b>: {escape_html(v)}</li>" for k, v in details.items()) + "</ul>"
	if photos:
		html += _html_lines(escape_html(_("Photos")) + ": " + ", ".join(
			f'<a href="{escape_html(u)}">{i}</a>' for i, u in enumerate(photos, 1)))
	return html


def _file_mail(doctype: str, name: str, event_id: str, address: str, full_name: str, subject: str,
		content: str):
	"""The inquiry as a received mail from the customer on the record, returned (None when it was not
	filed). To the team's address, as CRM's Reply opens an empty composer on a mail with no recipient; its
	Message-ID is the website's event id, which is how the note of the same inquiry is told from another
	(``reply_draft._messages``).
	Never fails the inquiry: a failure is rolled back and logged, and the note is still filed."""
	frappe.db.savepoint(_SAVEPOINT)
	try:
		return frappe.get_doc({"doctype": "Communication", "communication_type": "Communication",
			"communication_medium": "Email", "sent_or_received": "Received", "sender": address,
			"sender_full_name": full_name or None, "recipients": team.primary() or None,
			"subject": subject, "content": content, "message_id": event_id,
			"reference_doctype": doctype, "reference_name": name}).insert(ignore_permissions=True)
	except Exception:
		frappe.db.rollback(save_point=_SAVEPOINT)
		frappe.log_error(title=f"[CRM] Inquiry not filed as mail: {doctype} {name}", message=frappe.get_traceback())
		return None


def _gun_of(sku: str) -> tuple[str, str | None]:
	"""A SKU as (item code, serial number or None): ``item_code`` or ``item_code::serial``."""
	item, _sep, serial = sku.partition("::")
	return item.strip(), serial.strip() or None


def _target(email: str, full_name: str) -> tuple[str, str, bool]:
	"""(doctype, name, created): where this address's inquiry goes."""
	deal = _open_deal(email)   # a customer's, or the one a lead of theirs became
	if deal:
		return DEAL, deal, False
	contact = _customer_contact(email)
	if contact:
		deal = open_deal_for(contact, new=True)   # their only open deals, if any, are sell requests
		share_with_team(DEAL, deal)
		return DEAL, deal, True
	lead = frappe.db.get_value(LEAD, {"email": email, "converted": 0, "status": ["!=", OTHER_MAIL]}, "name",
		order_by="modified desc")
	if lead:
		return LEAD, lead, False
	lead = _new_lead(email, full_name, source="Website")
	share_with_team(LEAD, lead)
	return LEAD, lead, True


def file_inquiry(kind: str, event_id: str, email: str, full_name: str = "", phone: str = "", message: str = "",
		sku: str = "", url: str = "", details: dict | None = None, photos: list | None = None) -> dict:
	"""File a website inquiry on CRM. Returns {"filed": True, "doctype", "name", "created"} (*created*:
	the record is new; False for a repeat of *event_id* too), or {"filed": False, "reason"} when CRM is
	not installed. Refuses (``frappe.ValidationError``) an unknown *kind*, a missing event id or an
	invalid email. *details* is a flat dict of label -> value (the sell-your-gun form), *photos* a list
	of https URLs (others are dropped), *sku* the Item the inquiry is about (``item_code`` or
	``item_code::serial``) and *url* its page."""
	if not installed():
		return {"filed": False, "reason": "CRM is not installed"}
	if kind not in KINDS:
		frappe.throw(_("Unknown inquiry kind: {0}").format(_text(kind, "label")), title=_("Inquiry refused"))
	event_id = _text(event_id, "event_id")
	address = _text(email, "name").lower()
	if not event_id or not address or any(c in address for c in " ,;<>") \
			or validate_email_address(address, throw=False) != address:
		frappe.throw(_("An inquiry needs an event id and a valid email address."), title=_("Inquiry refused"))
	sku, url = _text(sku, "sku"), _text(url, "url")
	details = {_text(k, "label"): _text(v, "value") for k, v in
		list(details.items() if isinstance(details, dict) else [])[:MAX_DETAILS]}
	photos = [u for u in (_text(p, "url") for p in (photos if isinstance(photos, list) else []))
		if u.startswith("https://")][:MAX_PHOTOS]
	legacy = f"Website {KINDS[kind]} ({event_id})"   # the repeat key before EVENT_FIELD: not translated
	keyed = frappe.db.has_column(NOTE, EVENT_FIELD)   # False only before the migrate that adds it
	sell = kind == SELL_GUN and sell_requests.ready()
	with filelock("ffl_web_inquiry_" + hashlib.md5(event_id.encode()).hexdigest(), timeout=60):
		commit()   # a fresh snapshot: a repeat that held the lock before us is visible
		again = frappe.db.get_value(NOTE, {EVENT_FIELD: event_id} if keyed else {"title": legacy},
			["reference_doctype", "reference_docname"])
		if again:
			return {"filed": True, "doctype": again[0], "name": again[1], "created": False}
		phone, name_ = _text(phone, "phone"), _text(full_name, "name")
		if sell:
			values, details = sell_requests.known_fields(details)
			doctype, name, created = DEAL, sell_requests.new_deal(address, name_, phone, values, photos), True
			title = " ".join(("Sell-your-gun request", values.get(sell_requests.FIELDS["Reference"], ""))).strip()
		else:
			doctype, name, created = _target(address, name_)
			doctype, name = to_deal(doctype, name)   # a customer's conversation is a deal (crm.mail)
			if doctype == DEAL:
				reopen(name)
			title = f"Website {KINDS[kind]}"
		content = _note_html(phone, _text(message, "message"), sku,
			url if url.startswith(("http://", "https://")) else "", details, [] if sell else photos)
		frappe.get_doc({"doctype": NOTE, "title": title if keyed else legacy, EVENT_FIELD: event_id,
			"reference_doctype": doctype, "reference_docname": name, "content": content,
			}).insert(ignore_permissions=True)
		item, serial = _gun_of(sku)
		gun = item and frappe.db.get_value("Item", item, "item_name")
		filed = _file_mail(doctype, name, event_id, address, name_, f"{title}: {gun}" if gun else title, content)
		if filed and kind != SELL_GUN:   # a sell request's form details never go to the router
			routing.mail_routed(filed, (doctype, name))   # assigned by Who handles what when nobody owns it
		if item and not sell:   # a gun of the store's on the store buying one would be a sale
			add_product_row(doctype, name, item, serial)
		if sell and photos:
			sell_requests.queue_photos(name)   # runs once this commits
		memory.mark_due(doctype, name)   # never raises
		arrival_draft.mark_due(doctype, name)   # never raises
		commit()   # before the lock goes: the repeat waiting on it must see this note
	return {"filed": True, "doctype": doctype, "name": name, "created": created}
