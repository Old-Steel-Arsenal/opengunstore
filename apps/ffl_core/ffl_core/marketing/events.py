"""Website events: what visitors did on the shop, relayed by its POS bridge
(``ffl_woo_sync.woocommerce.client_api.web_events``).

The shop sends ``{"events": [{id, type, occurred_at, data}]}`` and is answered
``{"accepted": [id, ...], "rejected": [{id, reason}, ...]}``:

* accepted: done, including an id seen before (``Marketing Event.dedupe_key = "web:<id>"``);
* rejected: never taken, for a reason that will not change (``unknown_type``, ``invalid_email``,
  ``invalid_data``); the reason is a code and never echoes the data;
* neither: an unexpected error; logged here, and the shop sends the event again later.

Each event runs in its own savepoint, so one that fails leaves nothing behind and does not stop the
rest. The event types are ``contact.subscribed``, ``contact.unsubscribed`` and ``alert.requested``;
adding one is adding a handler to :data:`HANDLERS`. Nothing here sends mail.

Every field is public input: capped, tags kept only when they are slugs, URLs only when they are
plain http(s) (``track.is_web_url``: a host, no quotes, angle brackets or spaces), and text kept to one line (``contacts.plain_text``).
Text is stored as plain text; whatever renders it (Desk, a mail template) escapes it.
"""
from __future__ import annotations

from collections.abc import Callable

import frappe
from frappe import _

from ffl_core.marketing import CONTACT, EVENT, contacts, enabled, requests, tags
from ffl_core.marketing.track import is_web_url

UNKNOWN_TYPE, INVALID_EMAIL, INVALID_DATA = "unknown_type", "invalid_email", "invalid_data"
WEB = "web"   # the consent channel of everything the website sends
# lazy: 100 events per call (the shop sends one today); upgrade path: raise it with the shop's batch size.
MAX_EVENTS = 100
CAP = {"id": 80, "name": 140, "source": 140, "url": 500, "ip": 45, "code": 60, "label": 140, "key": 140, "reason": 140}
ALERT_KINDS = {"back_in_stock": requests.BACK_IN_STOCK, "model": requests.MODEL_ALERT}
# ``contact.unsubscribed``: the website's word for each suppressed status.
SUPPRESSIONS = {"unsubscribed": contacts.UNSUBSCRIBED, "bounced": contacts.BOUNCED, "complained": contacts.COMPLAINED}


class Rejected(Exception):
	"""A deterministic refusal; ``code`` is what the shop is told."""

	def __init__(self, code: str):
		super().__init__(code)
		self.code = code


def _text(value, cap: str) -> str:
	return contacts.plain_text(value if isinstance(value, (str, int, float)) and not isinstance(value, bool) else "",
		CAP[cap])


def url(value) -> str:
	"""*value* when it is a plain http(s) URL (``track.is_web_url``, the one rule for a web address) of at
	most 500 characters, else ""."""
	text = value.strip() if isinstance(value, str) else ""
	return text if len(text) <= CAP["url"] and is_web_url(text) else ""


def _email(data: dict) -> str:
	address = contacts.normalize_email(data.get("email") if isinstance(data.get("email"), str) else "")
	if not address:
		raise Rejected(INVALID_EMAIL)
	return address


def _list(value) -> list:
	return value if isinstance(value, list) else []


def contact_subscribed(data: dict, key: str, when) -> None:
	"""``contact.subscribed``: someone gave their email on a website form. The contact is made or
	updated and becomes ``Subscribed`` (consent channel ``web``; the form and page stay in ``source`` and
	on the event), takes the event's tags, and the event is logged with its source page, IP and coupon:
	the record of the consent. A form that moved the contact from ``Not Subscribed`` (its first consent)
	carries ``joined`` on its event.

	A contact already unsubscribed, bounced or complained is left exactly as it is: no tags, no status
	change, and the form is logged as a ``Skipped`` event (``reason`` ``suppressed``, ``kept_status``)
	with the same consent fields, so what the visitor did stays on record without counting as consent."""
	email = _email(data)
	source = _text(data.get("source"), "source") or WEB
	wanted = tags.clean(data.get("tags")) + [t for t in map(tags.interest, _list(data.get("interests"))) if t]
	coupon = data.get("coupon") if isinstance(data.get("coupon"), dict) else {}
	contact = contacts.get_or_create(email, first_name=_text(data.get("first_name"), "name"),
		last_name=_text(data.get("last_name"), "name"), source=source)
	form = dict(source=source, page_url=url(data.get("page_url")), ip=_text(data.get("ip"), "ip"),
		coupon=_text(coupon.get("code"), "code"), coupon_amount=_text(coupon.get("amount"), "code"),
		coupon_expires_at=_text(coupon.get("expires_at"), "code"))
	if contacts.is_suppressed(contact.status):
		contacts.log_event(contact.name, contacts.SKIPPED, occurred_at=when, dedupe_key=key,
			detail=contacts.event_detail(**form, reason="suppressed", kept_status=contact.status))
		return
	tags.add(contact.name, *wanted)
	# ``joined``: this form is the contact's first consent (nothing moves a contact back to Not
	# Subscribed), the one the welcome email answers (marketing/welcome.py).
	detail = contacts.event_detail(**form, tags=wanted, joined=contact.status == contacts.NOT_SUBSCRIBED or None)
	if not contacts.set_status(contact, contacts.SUBSCRIBED, channel=WEB, occurred_at=when, detail=detail,
			dedupe_key=key):   # already Subscribed: the consent time is refreshed, the event still logged
		contacts.log_event(contact.name, contacts.SUBSCRIBED, occurred_at=when, detail=detail, dedupe_key=key)


def contact_unsubscribed(data: dict, key: str, when) -> None:
	"""``contact.unsubscribed``: someone unsubscribed on the website, or the website marked the address
	bounced or complained (``status`` = ``unsubscribed``, the default, ``bounced`` or ``complained``;
	anything else is refused). The contact is made if new (source ``web``), so that no later path takes
	the address for a new subscriber, and moved to that status at the event's time, with ``via``
	``website`` and the website's ``reason`` on the event.

	A contact already suppressed at that rank or above is left exactly as it is, and nothing is logged."""
	email = _email(data)
	wanted = data.get("status")
	status = contacts.UNSUBSCRIBED if wanted in (None, "") else SUPPRESSIONS.get(wanted if isinstance(wanted, str) else "")
	if not status:
		raise Rejected(INVALID_DATA)
	reason = _text(data.get("reason"), "reason")
	contact = email if frappe.db.exists(CONTACT, email) else contacts.get_or_create(email, source=WEB)
	contacts.set_status(contact, status, reason=reason or "Website", occurred_at=when,
		detail=contacts.event_detail(via="website", reason=reason), dedupe_key=key)


def alert_requested(data: dict, key: str, when) -> None:
	"""``alert.requested``: someone asked to hear when a product is back in stock (``kind`` =
	``back_in_stock``) or a model is listed (``kind`` = ``model``). The contact is made if new (its
	status unchanged), the request filed once per target, and a ``Requested`` event logged."""
	email = _email(data)
	kind = ALERT_KINDS.get(data.get("kind") if isinstance(data.get("kind"), str) else "")
	if not kind:
		raise Rejected(INVALID_DATA)
	product_id = data.get("product_id")
	fields = {
		"sku": _text(data.get("sku"), "label"),
		"web_product_id": str(product_id) if type(product_id) is int and product_id > 0 else "",
		"model_key": _text(data.get("model_key"), "key"),
		"label": _text(data.get("product_name") if kind == requests.BACK_IN_STOCK else data.get("model_label"), "label"),
		"url": url(data.get("url")),
	}
	if (kind == requests.MODEL_ALERT and not fields["model_key"]) or not requests.target(kind, fields):
		raise Rejected(INVALID_DATA)
	contact = contacts.get_or_create(email, source="alert")
	name, _created = requests.add(contact.name, kind, **fields, item=requests.item_for(fields["sku"], fields["web_product_id"]),
		requested_at=when)
	contacts.log_event(contact.name, contacts.REQUESTED, occurred_at=when, dedupe_key=key,
		detail=contacts.event_detail(kind=kind, request=name))


def product_listed(data: dict, key: str, when) -> None:
	"""``product.listed``: the website published a product (``product_id``, and ``sku`` when it was
	written by then). It is recorded on the product's Featured products row (``arrivals.listed``): the
	same listing reported again changes nothing. What can be featured is asked of the website."""
	from ffl_core.marketing import arrivals

	product_id = data.get("product_id")
	if type(product_id) is not int or product_id <= 0:
		raise Rejected(INVALID_DATA)
	arrivals.listed(str(product_id), sku=_text(data.get("sku"), "label"), when=when, event=key)


HANDLERS: dict[str, Callable[[dict, str, object], None]] = {
	"contact.subscribed": contact_subscribed,
	"contact.unsubscribed": contact_unsubscribed,
	"alert.requested": alert_requested,
	"product.listed": product_listed,
}


def receive(events) -> dict:
	"""Process a batch from the shop (see the module docstring); refuses the whole call while
	marketing is off, which the shop retries."""
	if not enabled():
		frappe.throw(_("Marketing is turned off on this POS (Marketing Settings)."), title=_("Marketing is off"))
	if isinstance(events, str):
		try:
			events = frappe.parse_json(events)
		except ValueError:   # orjson's decode error is one
			events = None
	if not isinstance(events, list) or len(events) > MAX_EVENTS:
		frappe.throw(_("Send a list of at most {0} events.").format(MAX_EVENTS), title=_("Events refused"))
	accepted, rejected = [], []
	for event in events:
		event_id = event.get("id") if isinstance(event, dict) else None
		event_id = event_id.strip() if isinstance(event_id, str) else ""
		if not event_id:
			continue   # nothing to answer with
		try:
			if len(event_id) > CAP["id"]:
				raise Rejected(INVALID_DATA)
			_one(event_id, event)
		except Rejected as refusal:
			rejected.append({"id": event_id, "reason": refusal.code})
		except Exception:
			# Neither list: the shop sends it again. The id and type only; the data holds an email.
			frappe.log_error(title="Marketing web event failed",
				message=f"event {event_id} ({_text(event.get('type'), 'label')})\n{frappe.get_traceback()}")
		else:
			accepted.append(event_id)
	return {"accepted": accepted, "rejected": rejected}


def _one(event_id: str, event: dict) -> None:
	key = f"web:{event_id}"
	if frappe.db.exists(EVENT, {"dedupe_key": key}):
		return
	handler = HANDLERS.get(event.get("type") if isinstance(event.get("type"), str) else "")
	if not handler:
		raise Rejected(UNKNOWN_TYPE)
	data = event.get("data")
	if not isinstance(data, dict):
		raise Rejected(INVALID_DATA)
	when = contacts.to_system_datetime(event.get("occurred_at")) or frappe.utils.now_datetime()
	frappe.db.savepoint("mkt_web_event")
	try:
		handler(data, key, when)
	except BaseException:
		frappe.db.rollback(save_point="mkt_web_event")
		frappe.clear_messages()
		raise
