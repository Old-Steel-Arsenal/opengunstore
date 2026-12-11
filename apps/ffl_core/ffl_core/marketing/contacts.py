"""Marketing Contact: one per lowercase email address, its consent status, and the event log.

Status moves one way. ``Not Subscribed`` → ``Subscribed`` (an explicit consent) → ``Unsubscribed`` /
``Bounced`` / ``Complained`` (suppressed; ``Complained`` outranks ``Bounced`` outranks
``Unsubscribed``). No automatic path (a website form, a website event, an import, the store's own
customers) ever moves a contact down that order: :func:`set_status` answers False and changes nothing.
The only way back is a manager, by hand, to ``Subscribed``, with a reason, which leaves a ``Subscribed``
event on the log.

Every status change goes through :func:`set_status`; the DocType's ``validate`` refuses any other.
Entering a suppressed status also files a reference-level ``Email Unsubscribe`` (this contact only,
never global: a global one would stop the same address's receipts and agreement links), which Frappe's
mail queue honours for mail sent with ``reference_doctype="Marketing Contact"``, and takes back the
contact's marketing mail that is queued and not sent yet (:func:`withdraw_queued_mail`): Frappe checks
the unsubscribe only when a mail is queued.

Every change, and anything else worth keeping (a request, a send, an import), is a ``Marketing Event``.
An event may carry a ``dedupe_key``, unique on the table: a second insert of the same key is the same
thing happening again, and is not recorded twice (:func:`log_event`).
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import escape_html, get_datetime, now_datetime, validate_email_address
from frappe.utils.data import get_system_timezone

from ffl_core.marketing import CONTACT, EVENT
from ffl_core.roles import MARKETING_MANAGER_ROLES

NOT_SUBSCRIBED = "Not Subscribed"
SUBSCRIBED = "Subscribed"
UNSUBSCRIBED = "Unsubscribed"
BOUNCED = "Bounced"
COMPLAINED = "Complained"
# In the order a contact may move through them without a manager.
STATUSES = (NOT_SUBSCRIBED, SUBSCRIBED, UNSUBSCRIBED, BOUNCED, COMPLAINED)
RANK = {status: rank for rank, status in enumerate(STATUSES)}
SUPPRESSED = (UNSUBSCRIBED, BOUNCED, COMPLAINED)
# What a customer's new address takes over from the old one: a choice the person made. A bounce belongs
# to the old address (the mailbox), not to the person.
CARRIED = (UNSUBSCRIBED, COMPLAINED)
POS_SOURCE = "pos"   # where a contact came from when the store's own records made it

# Marketing Event kinds besides the five statuses' own names. ``Failed``: a queued mail the mail queue
# gave up on (``campaigns.record_failures``).
REQUESTED, SENT, SKIPPED, OPENED, CLICKED, IMPORTED = "Requested", "Sent", "Skipped", "Opened", "Clicked", "Imported"
FAILED = "Failed"
# ``Delivered``: the receiving server took the mail (Amazon SES, ``providers.ses``). ``Purchased``: a purchase
# credited to a mail (``marketing.attribution``).
DELIVERED, PURCHASED = "Delivered", "Purchased"

UNSUBSCRIBE = "Email Unsubscribe"
QUEUE = "Email Queue"
# The Email Queue statuses a mail still goes out from: at the next flush ("Not Sent"), or when someone
# presses Retry ("Error"). "Sending" is in a worker's hands; "Sent" and, on a mail with one recipient,
# "Partially Sent" have reached the recipient.
UNSENT = ("Not Sent", "Error")
ATTEMPTS = 3   # of a request the database refused over a concurrent change (:func:`retried`)
EMAIL_CAP = 140   # the name column
TEXT_CAP = 140    # a Data field
DETAIL_CAP = 500   # one value in an event's detail
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clip(value, cap: int = TEXT_CAP) -> str:
	"""Text trimmed and capped."""
	return str(value if value is not None else "").strip()[:cap]


def plain_text(value, cap: int = TEXT_CAP) -> str:
	"""Public text as stored: one line (control characters, newlines included, removed), trimmed and
	capped. Stored as plain text; whatever renders it (Desk, a mail template) escapes it."""
	return _CONTROL.sub("", str(value if value is not None else "")).strip()[:cap]


def normalize_email(value) -> str:
	"""The address as stored (trimmed, lowercase), or "" when *value* is not exactly one valid address."""
	address = clip(value, 1000).lower()
	if not address or len(address) > EMAIL_CAP or any(c in address for c in " ,;<>\"()[]\\"):
		return ""
	return address if validate_email_address(address) == address else ""


def to_system_datetime(value) -> datetime | None:
	"""An ISO 8601 time (with or without an offset) as a naive datetime in the site's timezone; None
	when *value* is not one. A time without an offset is taken as already local."""
	if not value:
		return None
	try:
		when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
	except ValueError:
		return None
	if when.tzinfo:
		when = when.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None)
	return when


def event_detail(**fields) -> str | None:
	"""An event's detail: the non-empty fields as JSON, strings as plain one-line text, each capped."""
	out = {k: plain_text(v, DETAIL_CAP) if isinstance(v, str) else v for k, v in fields.items() if v not in (None, "", [], {})}
	return frappe.as_json(out, indent=None) if out else None


def is_suppressed(status: str | None) -> bool:
	return status in SUPPRESSED


def retried(fn, *args, **kwargs):
	"""Call *fn*, which is the whole of its request, and call it again from the start when the database
	refused it over a concurrent change (``frappe.QueryDeadlockError``); :data:`ATTEMPTS` times at most.

	A status change locks the contact and the mail queued for it, and so do a mail being queued and
	the queue sending one. Whichever comes second waits, and MariaDB then refuses it (error 1020: what
	it locked changed after its transaction began) and rolls its transaction back; so does a deadlock.
	Started again it reads what the other one committed. Only for an entry point: anything the
	transaction wrote before *fn* is gone with the rollback."""
	for attempt in range(1, ATTEMPTS + 1):
		try:
			return fn(*args, **kwargs)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			if attempt == ATTEMPTS:
				raise


def _doc(contact):
	if isinstance(contact, str):
		return frappe.get_doc(CONTACT, normalize_email(contact) or contact)
	return contact


def get_or_create(email: str, *, first_name: str | None = None, last_name: str | None = None,
		source: str | None = None, customer: str | None = None):
	"""The Marketing Contact for *email*, made ``Not Subscribed`` when there is none. Fills a blank
	first / last name, customer or source; never overwrites one, never changes the status. Raises
	``frappe.InvalidEmailAddressError`` for an address that is not one."""
	address = normalize_email(email)
	if not address:
		frappe.throw(_("Not a valid email address: {0}").format(escape_html(clip(email))),
			frappe.InvalidEmailAddressError)
	fills = {"first_name": plain_text(first_name), "last_name": plain_text(last_name), "source": plain_text(source),
		"customer": customer or ""}
	if frappe.db.exists(CONTACT, address):
		doc = frappe.get_doc(CONTACT, address)
		blanks = {k: v for k, v in fills.items() if v and not doc.get(k)}
		if blanks:
			doc.update(blanks)
			doc.save(ignore_permissions=True)
		return doc
	doc = frappe.get_doc({"doctype": CONTACT, "email": address, "status": NOT_SUBSCRIBED,
		**{k: v for k, v in fills.items() if v}})
	frappe.db.savepoint("mkt_contact_new")
	try:
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:   # made by a concurrent request since the check
		frappe.db.rollback(save_point="mkt_contact_new")
		frappe.clear_last_message()
		return get_or_create(address, first_name=first_name, last_name=last_name, source=source, customer=customer)
	return doc


def set_status(contact, status: str, *, reason: str | None = None, channel: str | None = None, manual: bool = False,
		occurred_at=None, detail: str | None = None, dedupe_key: str | None = None, mail: str | None = None,
		campaign: str | None = None) -> bool:
	"""Move *contact* (a Marketing Contact or its email) to *status*; True when it moved.

	Up the order (``STATUSES``) always moves. Down the order moves only with *manual*, only from a
	suppressed status to ``Subscribed``, only for a manager (``MARKETING_MANAGER_ROLES``) and only
	with a *reason*; refused otherwise. Without *manual* a move down is a no-op (False): an automatic
	path never undoes a suppression. Staying ``Subscribed`` with a *channel* refreshes the consent
	time when *occurred_at* is later than the one on file.

	A move writes one Marketing Event of the new status's kind (*detail*, *dedupe_key*, *occurred_at*
	and, when the move answers one mail, that *mail* and its *campaign* go on it) and files
	(suppressed) or removes (put back) the contact's reference-level ``Email Unsubscribe``; a move to a
	suppressed status also takes back the contact's queued marketing mail. *reason* is stored on the
	contact; *channel* is where a consent came from.
	"""
	if status not in RANK:
		frappe.throw(_("Unknown marketing status: {0}").format(escape_html(clip(status))))
	doc = _doc(contact)
	old = doc.status or NOT_SUBSCRIBED
	when = get_datetime(occurred_at) if occurred_at else now_datetime()
	reason = plain_text(reason)
	if status == old:
		if status == SUBSCRIBED and channel and (not doc.consent_at or get_datetime(doc.consent_at) < when):
			doc.consent_at, doc.consent_channel = when, plain_text(channel)
			_save(doc)
		return False
	if RANK[status] < RANK[old]:
		if not manual:
			return False
		if status != SUBSCRIBED or old not in SUPPRESSED:
			frappe.throw(_("A contact can only be put back from Unsubscribed, Bounced or Complained, and only to Subscribed."))
		frappe.only_for(MARKETING_MANAGER_ROLES)
		if not reason:
			frappe.throw(_("Say why this contact may be emailed again."), frappe.MandatoryError)
	doc.status, doc.status_changed_at, doc.status_reason = status, when, reason or None
	if status == SUBSCRIBED:
		doc.consent_at, doc.consent_channel = when, plain_text(channel) or ("manual" if manual else None)
	_save(doc)
	if status in SUPPRESSED:
		_suppress_mail(doc.name)
		withdraw_queued_mail(doc.name)
	else:
		frappe.db.delete(UNSUBSCRIBE, {"email": doc.name, "reference_doctype": CONTACT, "reference_name": doc.name})
	if manual and not detail:
		detail = event_detail(reason=reason, by=frappe.session.user, previous=old)
	log_event(doc.name, status, mail=mail, campaign=campaign, occurred_at=when, detail=detail, dedupe_key=dedupe_key)
	return True


def _save(doc) -> None:
	doc.flags.via_set_status = True
	try:
		doc.save(ignore_permissions=True)
	finally:
		doc.flags.via_set_status = False


def _suppress_mail(email: str) -> None:
	"""The second gate for a suppressed contact: Frappe drops a recipient with an ``Email Unsubscribe``
	for the same reference from mail sent on this contact. Reference-level, never global."""
	if not frappe.db.exists(UNSUBSCRIBE, {"email": email, "reference_doctype": CONTACT, "reference_name": email}):
		frappe.get_doc({"doctype": UNSUBSCRIBE, "email": email, "reference_doctype": CONTACT,
			"reference_name": email, "global_unsubscribe": 0}).insert(ignore_permissions=True)


def withdraw_queued_mail(email: str) -> int:
	"""Take back the marketing mail queued for a contact and not sent yet. Frappe's queue reads
	``Email Unsubscribe`` when a mail is queued and never again, so without this a mail queued before
	the contact was suppressed still goes out at the next flush.

	Only Email Queue rows sent on this Marketing Contact (never other mail to the same address), in a
	status mail still goes out from (:data:`UNSENT`), whose recipient has not been reached. The rows are
	locked as they are read: a worker that claimed one first has made it "Sending" and it is left
	alone; a worker that comes after finds it gone. Each mail's ``Sent`` event (``mailer.send`` wrote
	the queue row's name on it) is replaced by a ``Skipped`` one, ``reason``
	``suppressed_before_send``, so "Sent" on the log stays a mail that was queued and not taken back.

	Returns how many mails were taken back. ``set_status`` calls it as a contact is suppressed;
	``campaigns.sweep_suppressed`` calls it again for a suppressed contact whose mail is back in the queue
	(a send that failed and went back to "Not Sent")."""
	rows = frappe.db.get_values(QUEUE, {"reference_doctype": CONTACT, "reference_name": email,
		"status": ("in", UNSENT)}, "name", for_update=True, pluck=True)
	if not rows:
		return 0
	reached = set(frappe.get_all("Email Queue Recipient", filters={"parent": ("in", rows), "status": "Sent"},
		pluck="parent"))
	rows = [row for row in rows if row not in reached]
	if not rows:
		return 0
	# Frappe clears its queue the same way (``EmailQueue.clear_old_logs``); the document API refuses
	# anyone but Administrator, and an unsubscribe is a Guest request.
	frappe.db.delete("Email Queue Recipient", {"parent": ("in", rows), "parenttype": QUEUE})
	frappe.db.delete(QUEUE, {"name": ("in", rows)})
	for queue, sent in sent_by_queue(email).items():
		if queue not in rows:
			continue
		frappe.db.delete(EVENT, {"name": sent.name})
		log_event(email, SKIPPED, mail=sent.mail, campaign=sent.campaign, dedupe_key=f"skipped:{sent.campaign}:{email}",
			detail=event_detail(reason="suppressed_before_send", category=sent.category))
	return len(rows)


def sent_by_queue(email: str) -> dict[str, dict]:
	"""*email*'s ``Sent`` events (name, mail, campaign, category) by the Email Queue row each one queued
	(``mailer.send`` writes the row's name on the event)."""
	out = {}
	for sent in frappe.get_all(EVENT, filters={"contact": email, "kind": SENT}, fields=["name", "mail", "campaign", "detail"]):
		detail = frappe.parse_json(sent.detail) or {}
		if detail.get("queue"):
			out[detail["queue"]] = frappe._dict(name=sent.name, mail=sent.mail, campaign=sent.campaign,
				category=detail.get("category"))
	return out


def carry_suppression(old_email: str, new_email: str) -> bool:
	"""A customer's new address takes over the old address's ``Unsubscribed`` or ``Complained`` (what the
	person chose follows them; a subscription does not, the new address never consented). A ``Bounced``
	old address carries nothing: the bounce is the old mailbox's. True when the new address's contact was
	suppressed by this call."""
	old = normalize_email(old_email)
	status = frappe.db.get_value(CONTACT, old, "status") if old else None
	if status not in CARRIED or normalize_email(new_email) in ("", old):
		return False
	contact = get_or_create(new_email, source=POS_SOURCE)
	return set_status(contact, status, reason=_("Carried over from {0}").format(old))


def log_event(contact: str, kind: str, *, mail: str | None = None, campaign: str | None = None,
		occurred_at=None, detail: str | None = None, dedupe_key: str | None = None) -> str | None:
	"""Append a Marketing Event; its name, or None when *dedupe_key* is already on file (the same
	thing happened before and was recorded then)."""
	if dedupe_key and frappe.db.exists(EVENT, {"dedupe_key": dedupe_key}):
		return None
	doc = frappe.get_doc({"doctype": EVENT, "contact": contact, "kind": kind, "mail": mail or None,
		"campaign": campaign or None, "occurred_at": occurred_at or now_datetime(), "detail": detail,
		"dedupe_key": dedupe_key or None})
	if not dedupe_key:
		return doc.insert(ignore_permissions=True).name
	frappe.db.savepoint("mkt_event")
	try:
		doc.insert(ignore_permissions=True)
	except (frappe.UniqueValidationError, frappe.DuplicateEntryError):   # a concurrent insert of the same key
		frappe.db.rollback(save_point="mkt_event")
		frappe.clear_last_message()
		return None
	return doc.name
