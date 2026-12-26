"""Marketing Campaign: one send of a stored template to an audience.

**Status** moves ``Draft`` → ``Scheduled`` → ``Sending`` ⇄ ``Paused`` → ``Sent``, ``Scheduled`` →
``Draft`` (:func:`back_to_draft`, and :func:`tick` for one that missed its time), and ``Draft`` /
``Scheduled`` / ``Paused`` → ``Cancelled``, only through the functions here (the DocType refuses any
other change).
A campaign can be edited while it is a ``Draft`` and never after.

**The gate.** :func:`preview` answers the audience, the first recipient's mail and a confirmation code.
The code is this site's signature of everything that decides what is sent and to whom: the template's
subject, preheader and body as they are now, the variables, the audience definition, the send time and
the UTM campaign (:func:`confirmation`). :func:`send` and :func:`schedule` take the code and refuse
one that is not the code of the campaign as it is at that moment, so any edit after the preview, to the
campaign or to its template, needs a new preview. They also refuse while bounces and complaints are not
known to reach this site (``providers.ses.feedback_problem``), and they copy the template onto the
campaign: a later edit of the template does not change a send that was confirmed.

**The audience** is read when mail is queued, not when the campaign is previewed: ``Subscribed``
contacts, with any of the include tags (or every subscribed contact, when the campaign says so
explicitly), without any of the exclude tags, and, when ``not_opened`` names a campaign, who were sent
that one and did not open it. A campaign with neither a tag nor "everyone" has no audience and is not
previewed.

**Sending** is :func:`tick`, on the scheduler's ``all`` event. There is no recipient table: for each
``Sending`` campaign (and each ``Scheduled`` one whose time has come) it reads the audience members
with no ``Sent`` or ``Skipped`` event of this campaign yet, and hands up to :data:`BATCH` of them to
``mailer.send``, which claims ``sent:<campaign>:<email>`` before it queues. A run that died, a pause, a
second run at the same time: the next one reads the same question again and the unique key answers
it. When nobody is left the campaign is ``Sent``. A campaign's row is locked while a chunk of it is
queued, and a run that finds it locked leaves that campaign to the run that holds it.

A queued batch does not wait for Frappe's flush: a send job of the campaign (:func:`run`, one at a time)
sends it over one connection to the mail server, no faster than Marketing Settings › Emails per second
(shared among the campaigns sending), and then queues the next batch for the next job, until nobody is
left. The tick leaves a campaign alone while a send job holds it. Frappe's ``Email Queue.send`` claims a row
before it sends it, so a row the flush took first is not sent twice, and a row the job could not send
stays in the queue for the flush to retry.

:func:`tick` also keeps the queue honest: :func:`sweep_suppressed` takes back queued marketing mail of
contacts that are suppressed (a send that failed goes back to "Not Sent" after its contact
unsubscribed), and :func:`record_failures` writes a ``Failed`` event for a marketing mail the queue
gave up on (Frappe sets "Error" with a plain UPDATE, which no document hook sees).

**Content checked when it is sent.** A campaign can carry a kind of content that lives outside it
(the products of a new-arrivals mail are the website's). The code that makes such a campaign names the
kind in its ``content`` field and registers a :class:`Content` for it: a question, "why can this not be
sent right now?", asked by the preview, by every send, schedule and resume and by :func:`tick`; and what
to do in the transaction that makes the campaign ``Sending``. A campaign with no ``content`` is not
asked anything.

"""
from __future__ import annotations

import hmac
import importlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

import frappe
from frappe import _
from frappe.query_builder.functions import Concat, Count
from frappe.utils import cint, escape_html, get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, SETTINGS, contacts, enabled, mailer, templating
from ffl_core.marketing.contacts import (
	FAILED, OPENED, QUEUE, SENT, SKIPPED, STATUSES, SUBSCRIBED, SUPPRESSED, UNSENT, event_detail, log_event,
)
from ffl_core.marketing.providers.ses import feedback_problem
from ffl_core.marketing.signing import sign
from ffl_core.marketing.track import switches
from ffl_core.utils import commit, single_raw

CAMPAIGN = "Marketing Campaign"
DRAFT, SCHEDULED, SENDING, PAUSED, DONE, CANCELLED = "Draft", "Scheduled", "Sending", "Paused", "Sent", "Cancelled"
KEY = re.compile(r"^[a-z0-9-]{1,80}$")
UTM = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
UTM_SOURCE, UTM_MEDIUM = "newsletter", "email"
# What a draft's author sets; what the confirmation code signs (with the template's text).
CONTENT_FIELDS = ("template", "variables", "all_subscribed", "include_tags", "exclude_tags", "not_opened",
	"scheduled_at", "utm_campaign")
# What is set where a campaign is made (``doc.flags.origin``), or taken from the campaign it is sent again
# for (``not_opened``), and never changes: the kind of content (:class:`Content`), and links that are
# never tracked links (``mailer.send``'s ``direct_links``).
ORIGIN_FIELDS = ("content", "direct_links")
# What only this module sets.
SYSTEM_FIELDS = ("status", "sent_subject", "sent_preheader", "sent_body", "confirmed_by", "started_at", "finished_at",
	"last_error", "opens_tracked", "cancelled_remaining")
BATCH = 500   # recipients per campaign queued at a time
CHUNK = 50    # recipients per transaction: a pause, or an unsubscribe of one of them, waits at most this long
MAX_CONSECUTIVE_ERRORS = 5
DEFAULT_RATE = 14   # emails a second when Marketing Settings › Emails per second is not set
HOLD_SECONDS = 15 * 60   # how long a send job's hold on its campaign lasts unless renewed (:func:`run`)
STALE = timedelta(days=1)   # a Scheduled campaign this long past its time is not sent any more (:func:`tick`)
CONFIRM = "campaign-confirm"
CONFIRM_LENGTH = 12
SAMPLE_SIZE = 10
_CHUNK_SAVEPOINT, _CONTACT_SAVEPOINT = "mkt_campaign_chunk", "mkt_campaign_contact"


@dataclass(frozen=True)
class Content:
	"""A kind of campaign content that is checked when the campaign is sent (module docstring).

	Attributes:
	    problem: ``problem(doc)``: why *doc* cannot be sent as it is right now, one plain-text sentence
	        for staff, or None. The preview answers it as ``cannot_send``; :func:`send`,
	        :func:`schedule` and :func:`resume` refuse with it; :func:`tick` holds the campaign with it.
	    started: ``started(doc)``: called once, in the transaction that makes *doc* ``Sending``, before
	        any of its audience is queued. A mail it queues under the campaign's key
	        (``mailer.send(..., campaign=doc.name)``) is that recipient's mail of this campaign: the
	        campaign's own is not queued for them.
	"""

	problem: Callable[[object], str | None]
	started: Callable[[object], None]


_CONTENT: dict[str, Content] = {}
# The modules that register a kind of content: imported by :func:`content_kind`, so every process knows them.
CONTENT_MODULES: tuple[str, ...] = ("ffl_core.marketing.arrivals_campaign",)


def register_content(kind: str, content: Content) -> Content:
	"""Register *content* for the campaigns whose ``content`` field is *kind* (at import time of its
	own module, which is listed in :data:`CONTENT_MODULES`); returns it."""
	_CONTENT[kind] = content
	return content


def content_kind(doc) -> Content | None:
	"""The :class:`Content` of *doc*'s kind, or None for a campaign that names none. A campaign whose
	kind nothing is registered for (an extension that is gone) cannot be sent: see :func:`cannot_send`."""
	if not doc.get("content"):
		return None
	for module in CONTENT_MODULES:
		importlib.import_module(module)
	return _CONTENT.get(doc.content) or _UNKNOWN


_UNKNOWN = Content(problem=lambda doc: _("Nothing on this POS can check this campaign's content ({0}) any more.").format(
	contacts.plain_text(doc.get("content"), 60)), started=lambda doc: None)


def direct_links(doc) -> bool:
	"""True when *doc*'s links are never tracked links (``mailer.send``'s ``direct_links``)."""
	return bool(cint(doc.get("direct_links")))


def tag_list(value) -> list[str]:
	"""A campaign's stored tags (comma-separated slugs) as a list."""
	return [tag for tag in (part.strip() for part in str(value or "").split(",")) if tag]


def utm_of(doc) -> dict[str, str]:
	"""The ``utm_*`` parameters of *doc*'s links."""
	return {"utm_source": UTM_SOURCE, "utm_medium": UTM_MEDIUM, "utm_campaign": doc.utm_campaign or doc.name}


def get(name: str, *, for_update: bool = False):
	"""The Marketing Campaign *name*; refused when there is none."""
	if not isinstance(name, str) or not frappe.db.exists(CAMPAIGN, name):
		frappe.throw(_("No marketing campaign {0}.").format(escape_html(contacts.clip(name))), frappe.DoesNotExistError)
	return frappe.get_doc(CAMPAIGN, name, for_update=for_update)


# ── audience ──────────────────────────────────────────────────────────────────────────────────────────


def require_audience(doc) -> None:
	"""Refuse a campaign that names nobody: no include tag and not "everyone subscribed"."""
	if not cint(doc.all_subscribed) and not tag_list(doc.include_tags):
		frappe.throw(_("Choose who gets this campaign: at least one tag, or Everyone subscribed."),
			title=_("No audience"))


def _audience(doc, *, statuses=(SUBSCRIBED,), excluded: bool = True, pending: bool = False, skip: tuple = ()):
	"""(contact table, conditions) for *doc*'s audience: contacts in *statuses* that match its
	definition. *excluded* False leaves the exclude tags out of it; *pending* keeps only those with no
	``Sent`` or ``Skipped`` event of this campaign; *skip* leaves those addresses out."""
	contact, link, event = frappe.qb.DocType(CONTACT), frappe.qb.DocType("Tag Link"), frappe.qb.DocType(EVENT)

	def tagged(names: list[str]):
		return frappe.qb.from_(link).select(link.document_name).where((link.document_type == CONTACT) & link.tag.isin(names))

	def with_event(campaign: str, kinds: tuple[str, ...]):
		return frappe.qb.from_(event).select(event.contact).where((event.campaign == campaign) & event.kind.isin(kinds))

	where = [contact.status.isin(list(statuses))]
	if not cint(doc.all_subscribed):
		where.append(contact.name.isin(tagged(tag_list(doc.include_tags) or [""])))
	if excluded and tag_list(doc.exclude_tags):
		where.append(contact.name.notin(tagged(tag_list(doc.exclude_tags))))
	if doc.not_opened:
		where.append(contact.name.isin(with_event(doc.not_opened, (SENT,))))
		where.append(contact.name.notin(with_event(doc.not_opened, (OPENED,))))
	if pending:
		where.append(contact.name.notin(with_event(doc.name, (SENT, SKIPPED))))
	if skip:
		where.append(contact.name.notin(list(skip)))
	return contact, where


def _count(doc, **kwargs) -> int:
	contact, where = _audience(doc, **kwargs)
	query = frappe.qb.from_(contact).select(Count("*"))
	for condition in where:
		query = query.where(condition)
	return query.run()[0][0]


def _grouped(doc, column: str, **kwargs) -> dict[str, int]:
	contact, where = _audience(doc, **kwargs)
	query = frappe.qb.from_(contact).select(contact[column], Count("*")).groupby(contact[column])
	for condition in where:
		query = query.where(condition)
	return {value or "": count for value, count in query.run()}


def pending(doc, limit: int, skip: tuple = ()) -> list[str]:
	"""The next *limit* addresses of *doc*'s audience that have no ``Sent`` or ``Skipped`` event of it,
	in address order."""
	contact, where = _audience(doc, pending=True, skip=skip)
	query = frappe.qb.from_(contact).select(contact.name).orderby(contact.name).limit(limit)
	for condition in where:
		query = query.where(condition)
	return query.run(pluck=True)


def audience(doc) -> dict:
	"""Who *doc* would be queued for if it were sent now.

	``recipients``: how many; ``sample``: the first few addresses; ``by_source`` / ``by_consent_channel``:
	the recipients by where each contact first came from (the part of its source before a colon) and by
	how its consent was recorded; ``skipped``: who matches the tags and gets nothing, by reason: the
	four other statuses (``not_subscribed``, ``unsubscribed``, ``bounced``, ``complained``),
	``excluded_tag`` (subscribed, but has an exclude tag) and ``already_done`` (already has a ``Sent``
	or ``Skipped`` event of this campaign)."""
	require_audience(doc)
	recipients = _count(doc, pending=True)
	by_source: Counter = Counter()
	for source, count in _grouped(doc, "source", pending=True).items():
		by_source[source.partition(":")[0] or "unknown"] += count
	channels = {channel or "unknown": count for channel, count in _grouped(doc, "consent_channel", pending=True).items()}
	others = _grouped(doc, "status", statuses=[status for status in STATUSES if status != SUBSCRIBED])
	skipped = {status.lower().replace(" ", "_"): count for status, count in others.items()}
	if tag_list(doc.exclude_tags):
		skipped["excluded_tag"] = _count(doc, excluded=False) - _count(doc)
	skipped["already_done"] = _count(doc) - recipients
	return {"recipients": recipients, "sample": pending(doc, SAMPLE_SIZE), "by_source": dict(sorted(by_source.items())),
		"by_consent_channel": dict(sorted(channels.items())), "skipped": {k: v for k, v in sorted(skipped.items()) if v}}


# ── content, preview, confirmation ────────────────────────────────────────────────────────────────────


def free_key(base: str) -> str:
	"""*base* as a campaign key (lowercase letters, digits and dashes), or with the first ``-2``, ``-3``… that no
	campaign and no mail has used: a key on events (an imported campaign, a deleted draft's test) would add
	those events to the new campaign's numbers and keep its people from getting it."""
	slug = re.sub(r"[^a-z0-9]+", "-", (base or "").lower()).strip("-") or "campaign"
	n = 1
	while True:
		suffix = "" if n == 1 else f"-{n}"
		key = slug[:80 - len(suffix)].strip("-") + suffix
		if not frappe.db.exists(CAMPAIGN, key) and not frappe.db.exists(EVENT, {"campaign": key}):
			return key
		n += 1


def key_for(title: str, today=None) -> str:
	"""The key of a new campaign named *title*: its slug and the date, ``holiday-sale-20261211``."""
	slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")[:60].strip("-") or "campaign"
	return free_key(f"{slug}-{(today or frappe.utils.now_datetime()):%Y%m%d}")


def content_of(doc) -> templating.Stored:
	"""What *doc* sends: its template as saved now while it is a ``Draft``, its own copy afterwards."""
	if doc.status == DRAFT:
		return templating.stored(doc.template)
	return templating.Stored(doc.sent_subject or "", doc.sent_preheader or "", doc.sent_body or "")


def confirmation(doc, content: templating.Stored) -> str:
	"""The confirmation code of *doc* as it is now, sending *content*."""
	signed = {
		"key": doc.name, "subject": content.subject, "preheader": content.preheader, "body": content.body,
		"variables": templating.variables(doc.variables), "all_subscribed": cint(doc.all_subscribed),
		"include_tags": sorted(tag_list(doc.include_tags)), "exclude_tags": sorted(tag_list(doc.exclude_tags)),
		"not_opened": doc.not_opened or "", "scheduled_at": str(get_datetime(doc.scheduled_at)) if doc.scheduled_at else "",
		"utm_campaign": doc.utm_campaign or "",
	}
	return sign(CONFIRM, json.dumps(signed, sort_keys=True, default=str))[:CONFIRM_LENGTH]


def in_flight(doc) -> list[dict]:
	"""The other campaigns that are ``Sending`` or ``Paused`` and may reach some of the same people as
	*doc*: one of the two goes to everyone subscribed, or they share an include tag.
	``[{"campaign", "status", "scheduled_at"}]``, oldest first. By definition only: nobody is counted,
	and exclude tags and ``not_opened`` are not looked at. A ``Scheduled`` campaign is not one of them
	(an announcement due in ten days would be named on every preview until then). Something to tell
	whoever confirms the send, not a reason to refuse it."""
	mine = set(tag_list(doc.include_tags))
	others = frappe.get_all(CAMPAIGN, filters={"status": ("in", (SENDING, PAUSED)), "name": ("!=", doc.name)},
		fields=["name", "status", "scheduled_at", "all_subscribed", "include_tags"], order_by="creation asc")
	return [{"campaign": other.name, "status": other.status, "scheduled_at": other.scheduled_at} for other in others
		if cint(doc.all_subscribed) or cint(other.all_subscribed) or mine & set(tag_list(other.include_tags))]


def preview(doc) -> dict:
	"""*doc*'s audience (:func:`audience`), its mail as the first recipient gets it (the sample contact
	when there is none), ``in_flight`` (:func:`in_flight`), ``cannot_send`` (why a send would be refused
	right now, or None: :func:`cannot_send`) and, for a ``Draft``, the confirmation code :func:`send` and :func:`schedule`
	take. Refused when the campaign has no audience, or when its template may not be sent as it is with
	this campaign's variables (``templating.check``)."""
	content, values = content_of(doc), templating.variables(doc.variables)
	report = audience(doc)
	first = report["sample"][0] if report["sample"] else None
	contact = frappe.db.get_value(CONTACT, first, ["email", "first_name", "last_name"], as_dict=True) if first \
		else frappe._dict(templating.SAMPLE_CONTACT)
	templating.check(content, values, contact=contact)
	subject, html = mailer.render_stored(content, values, email=contact.email, campaign=doc.name, utm=utm_of(doc),
		contact=contact, direct_links=direct_links(doc))
	return {"campaign": doc.name, "status": doc.status, "scheduled_at": doc.scheduled_at, **report,
		"subject": subject, "to": contact.email, "html": html, "text": mailer.text_part(html, contact.email, doc.name),
		"in_flight": in_flight(doc), "cannot_send": cannot_send(doc),
		"confirm": confirmation(doc, content) if doc.status == DRAFT else None}


def _confirmed(doc, confirm) -> templating.Stored:
	"""*doc*'s content, after checking that *confirm* is the code of the campaign as it is now."""
	content = content_of(doc)
	if not isinstance(confirm, str) or not hmac.compare_digest(confirmation(doc, content), confirm.strip()):
		frappe.throw(_("This confirmation code is not the code of the campaign as it is now. Preview it again: "
			"the campaign or its template changed since the preview."), title=_("Preview again"))
	return content


def _require_sendable(doc) -> None:
	"""Refuse when mail could not go out, or its bounces and complaints could not come back, or when
	*doc*'s kind of content says it cannot be sent as it is (:class:`Content`)."""
	problem = feedback_problem()
	if problem:
		frappe.throw(problem, title=_("Not sent"))
	mailer.sending_address()
	kind = content_kind(doc)
	problem = kind.problem(doc) if kind else None
	if problem:
		frappe.throw(escape_html(problem), title=_("Not sent"))


def _set(doc, status: str, **fields) -> None:
	doc.update({"status": status, **fields})
	doc.flags.via_campaigns = True
	try:
		doc.save(ignore_permissions=True)
	finally:
		doc.flags.via_campaigns = False


def _only_from(doc, *statuses: str) -> None:
	if doc.status not in statuses:
		frappe.throw(_("Campaign {0} is {1}.").format(escape_html(doc.name), _(doc.status)), title=_("Not changed"))


def _confirm(name: str, confirm, status: str, **fields):
	doc = get(name, for_update=True)
	_only_from(doc, DRAFT)
	require_audience(doc)
	content = _confirmed(doc, confirm)
	templating.check(content, templating.variables(doc.variables))
	_require_sendable(doc)
	_set(doc, status, sent_subject=content.subject, sent_preheader=content.preheader, sent_body=content.body,
		confirmed_by=frappe.session.user, last_error=None, **fields)
	if status == SENDING:
		_started(doc)
	return doc


def _started(doc) -> None:
	"""*doc* has just become ``Sending``, in this transaction: its kind of content takes its turn first."""
	kind = content_kind(doc)
	if kind:
		kind.started(doc)


# ── the status changes ────────────────────────────────────────────────────────────────────────────────


def send(name: str, confirm: str):
	"""Start sending a ``Draft`` now: it becomes ``Sending`` and the next :func:`tick` queues its first
	batch. Needs the confirmation code of a preview of the campaign as it is. Refused for a campaign
	with a send time (:func:`schedule` is for those)."""
	if frappe.db.get_value(CAMPAIGN, name, "scheduled_at"):
		frappe.throw(_("This campaign has a send time. Schedule it, or clear the time and preview again."),
			title=_("Not sent"))
	return _confirm(name, confirm, SENDING, started_at=now_datetime(), opens_tracked=_opens_tracked())


def _opens_tracked() -> int:
	"""1 when mail built now carries the open pixel: kept on a campaign as it starts, so that "who did
	not open it" is asked later only of a campaign whose opens were recorded."""
	return cint(switches()["track_opens"])


def schedule(name: str, confirm: str):
	"""Leave a ``Draft`` to be sent at its send time: it becomes ``Scheduled``, and nothing is queued
	until a :func:`tick` at or after that time. Needs the confirmation code of a preview of the campaign
	as it is, send time included; the time must be ahead."""
	at = frappe.db.get_value(CAMPAIGN, name, "scheduled_at")
	if not at or get_datetime(at) <= now_datetime():
		frappe.throw(_("Set a send time that is still ahead, then preview again."), title=_("Not scheduled"))
	return _confirm(name, confirm, SCHEDULED)


def pause(name: str):
	"""Stop queueing a ``Sending`` campaign: ``Paused``. Mail already in the queue still goes out."""
	doc = get(name, for_update=True)
	_only_from(doc, SENDING)
	_set(doc, PAUSED)
	return doc


def resume(name: str):
	"""Go on queueing a ``Paused`` campaign: ``Sending``. Whoever already has a ``Sent`` or ``Skipped``
	event of it is not queued again."""
	doc = get(name, for_update=True)
	_only_from(doc, PAUSED)
	_require_sendable(doc)
	_set(doc, SENDING, last_error=None)
	return doc


def back_to_draft(name: str):
	"""Take a ``Scheduled`` campaign back to ``Draft`` before its time, so it can be edited: the copy of
	the template made when it was confirmed, and who confirmed it, are cleared; the send time stays. It
	needs a new preview and confirmation to be scheduled or sent again."""
	doc = get(name, for_update=True)
	_only_from(doc, SCHEDULED)
	_unconfirm(doc)
	return doc


def _unconfirm(doc, last_error: str | None = None) -> None:
	_set(doc, DRAFT, sent_subject=None, sent_preheader=None, sent_body=None, confirmed_by=None, last_error=last_error)


def _missed(name: str) -> str:
	"""Take campaign *name* back to ``Draft`` when it is still ``Scheduled`` for a time more than
	:data:`STALE` ago: what it says may be over. Returns its status."""
	doc = get(name, for_update=True)
	if doc.status == SCHEDULED and get_datetime(doc.scheduled_at) < now_datetime() - STALE:
		_unconfirm(doc, _("This campaign missed its send time and was not sent. Set a new time and send it again."))
	return doc.status


def cancel(name: str):
	"""Give up a campaign: ``Cancelled``, for good. A ``Draft`` or ``Scheduled`` one, before anything
	is queued; or a ``Paused`` one, for everyone not queued yet (``finished_at`` is set, and
	``cancelled_remaining`` keeps how many that was; mail already in the queue still goes out, as with a
	pause). A ``Sending`` campaign is paused first."""
	doc = get(name, for_update=True)
	_only_from(doc, DRAFT, SCHEDULED, PAUSED)
	_set(doc, CANCELLED, **({"finished_at": now_datetime(), "cancelled_remaining": _count(doc, pending=True)}
		if doc.status == PAUSED else {}))
	return doc


def send_test(content: templating.Stored, values: dict, *, mail: str, utm: dict | None = None,
		direct_links: bool = False) -> dict:
	"""Queue *content* once to the signed-in user's own address, the way every marketing mail goes,
	under a campaign key of its own (``test:<time>:<random>``): it takes nothing from a real campaign's
	key. A test reaches its sender unless that address unsubscribed, bounced or complained.
	*direct_links*: the campaign's (:func:`direct_links`), so the test's links are the campaign's."""
	user = frappe.db.get_value("User", frappe.session.user, ["email", "first_name", "last_name"], as_dict=True)
	email = contacts.normalize_email(user.email if user else "")
	if not email:
		frappe.throw(_("Your user account has no valid email address to send the test to."))
	contact = contacts.get_or_create(email, first_name=user.first_name, last_name=user.last_name, source="staff-test")
	templating.check(content, values, contact=contact.as_dict())
	campaign = f"test:{now_datetime():%Y%m%d%H%M%S}:{frappe.generate_hash(length=8)}"
	queued = mailer.send(contact, mail, None, content, values, category=mailer.SERVICE, campaign=campaign, utm=utm,
		direct_links=direct_links)
	return {"queued": queued, "email": email, "status": frappe.db.get_value(CONTACT, email, "status")}


# ── the scheduler ─────────────────────────────────────────────────────────────────────────────────────


def tick() -> dict:
	"""Scheduler (``all``): take back queued mail of suppressed contacts, record the mail the queue gave
	up on, then queue the next batch of every campaign that is ``Sending`` or ``Scheduled`` and due.

	Returns ``{"withdrawn", "failed", "campaigns": {key: {"queued", "skipped", "errors", "status"}}}``.
	A campaign is left as it is, with the reason in its ``last_error``, while marketing mail cannot be
	sent or its bounces cannot come back, or while its kind of content says it cannot be sent
	(:func:`cannot_send`). One still ``Scheduled`` :data:`STALE` after its time goes back to ``Draft``
	with that in its ``last_error``, whatever held it."""
	out = {"withdrawn": sweep_suppressed(), "failed": record_failures(), "campaigns": {}}
	commit()
	due = frappe.get_all(CAMPAIGN, or_filters=[["status", "=", SENDING],
		["status", "=", SCHEDULED]], fields=["name", "status", "scheduled_at", "last_error", "content"], order_by="creation asc")
	now = now_datetime()
	due = [row for row in due if row.status == SENDING or (row.scheduled_at and get_datetime(row.scheduled_at) <= now)]
	everywhere = cannot_send() if due else None
	for row in due:
		if row.status == SCHEDULED and get_datetime(row.scheduled_at) < now - STALE:
			out["campaigns"][row.name] = {"queued": 0, "skipped": 0, "errors": 0, "status": _missed(row.name)}
			commit()
			continue
		problem = everywhere or (cannot_send(frappe.get_doc(CAMPAIGN, row.name)) if row.content else None)
		if problem:
			if row.last_error != problem:
				frappe.db.set_value(CAMPAIGN, row.name, "last_error", problem, update_modified=False)
			out["campaigns"][row.name] = {"queued": 0, "skipped": 0, "errors": 0, "status": row.status}
		else:
			out["campaigns"][row.name] = _batch(row.name)
		commit()
	return out


def _batch(name: str) -> dict:
	"""The tick's part in campaign *name*: nothing while its send job holds it (:func:`run`); otherwise
	:func:`push` one batch and start a send job for what it queued. Returns :func:`push`'s report
	(``status`` None when a send job holds the campaign)."""
	if not _take(name):
		return {"queued": 0, "skipped": 0, "errors": 0, "status": None}
	try:
		rows, more, report = _next(name)
		if rows or more:
			_start(name, rows, more)
		else:
			_release(name)
	except BaseException:
		_release(name)
		raise
	return report


def run(name: str, rows: list[str], more: bool) -> None:
	"""Background job, one batch of campaign *name*: send the queued mails *rows* (:func:`deliver`), then,
	while *more* may be pending and the campaign can be sent, queue the next batch and start the job that
	sends it.

	A batch is queued only once the last one has been handed to the mail server, so a pause leaves at most
	one batch in the queue, and one job at a time sends a campaign: the job holds it (:func:`_take`) until
	nobody is left, and the tick leaves it alone meanwhile. A job that dies lets go when the hold runs
	out (:data:`HOLD_SECONDS`) or the cache is cleared (a deploy)."""
	_hold(name)
	handed_on = False
	try:
		deliver(rows, _share(), renew=lambda: _hold(name))
		doc = frappe.get_doc(CAMPAIGN, name)
		if more and doc.status == SENDING and not cannot_send(doc if doc.content else None):
			rows, more, _report = _next(name)
			if rows or more:
				_start(name, rows, more)
				handed_on = True
		frappe.clear_last_message()
	finally:
		if not handed_on:
			_release(name)


def _next(name: str) -> tuple[list[str], bool, dict]:
	""":func:`push` one batch of campaign *name* and commit it: (the Email Queue rows queued, whether
	more may be pending, the report). More may be pending after a full batch that went through."""
	rows: list[str] = []
	report = push(name, queued=rows)
	commit()
	more = report["status"] == SENDING and not report["errors"] and report["queued"] + report["skipped"] >= BATCH
	return rows, more, report


def _start(name: str, rows: list[str], more: bool) -> None:
	_hold(name)
	_enqueue("ffl_core.marketing.campaigns.run", queue="long", timeout=int(len(rows) / _share() * 2) + 900,
		name=name, rows=rows, more=more)


def _share() -> float:
	"""A campaign's share of :func:`send_rate`: an equal part with every campaign that is sending."""
	return send_rate() / max(1, frappe.db.count(CAMPAIGN, {"status": SENDING}))


def _hold_key(name: str) -> str:
	return frappe.cache.make_key(f"marketing-campaign-send::{name}")


def _take(name: str) -> bool:
	"""Hold campaign *name* for its send job; False when one holds it already."""
	return bool(frappe.cache.set(_hold_key(name), 1, nx=True, ex=HOLD_SECONDS))


def _hold(name: str) -> None:
	frappe.cache.set(_hold_key(name), 1, ex=HOLD_SECONDS)


def _release(name: str) -> None:
	frappe.cache.delete(_hold_key(name))


def send_rate() -> int:
	"""Emails a second all campaigns together may send (Marketing Settings › Emails per second); a
	campaign's send job takes an equal share with the others that are sending."""
	return cint(single_raw(SETTINGS, "send_rate")) or DEFAULT_RATE


def _enqueue(method: str, **kwargs) -> None:
	frappe.enqueue(method, **kwargs)


def deliver(names: list[str], rate: float, renew: Callable[[], None] | None = None) -> int:
	"""Send the queued mails *names* over one connection to the mail server, at most *rate* a second,
	calling *renew* every minute or so. Returns on how many ``Email Queue.send`` was called.

	A row that is gone (taken back from an unsubscribed contact) or no longer waiting is passed over. A
	row whose send raises keeps the error and its place in the queue (Frappe's flush retries it);
	:data:`MAX_CONSECUTIVE_ERRORS` in a row end the job and leave the rest to the flush."""
	interval = 1 / rate if rate > 0 else 0
	server = client = None
	handed = consecutive = 0
	due = renewed = time.monotonic()
	try:
		for name in names:
			if renew and time.monotonic() - renewed > 60:
				renew()
				renewed = time.monotonic()
			try:
				row = frappe.get_doc(QUEUE, name)
			except frappe.DoesNotExistError:
				continue
			if not row.can_send_now():
				continue
			if server is None and client is None:
				account = row.get_email_account(raise_error=True)
				if account.service == "Frappe Mail":
					client = account.get_frappe_mail_client()
				else:
					server = account.get_smtp_server()
			wait = due - time.monotonic()
			if wait > 0:
				time.sleep(wait)
			due = max(due, time.monotonic()) + interval
			try:
				row.send(smtp_server_instance=server, frappe_mail_client=client)
			except Exception:
				if not consecutive:
					frappe.log_error(title="Marketing mail not sent", reference_doctype=QUEUE, reference_name=name)
				consecutive += 1
				if consecutive >= MAX_CONSECUTIVE_ERRORS:
					break
				continue
			consecutive = 0
			handed += 1
	finally:
		if server:
			server.quit()
	return handed


def cannot_send(doc=None) -> str | None:
	"""Why no campaign mail can be queued right now, or None: marketing is off, bounces and complaints
	are not known to reach this site, or the mailer is not set up (``mailer.sending_address``). With
	*doc* (a campaign), also why that one cannot be sent as it is: what its kind of content says
	(:class:`Content`)."""
	if not enabled():
		return _("Marketing is switched off (Marketing Settings › Enabled).")
	problem = feedback_problem()
	if problem:
		return problem
	try:
		mailer.sending_address()
	except mailer.MarketingMailError as error:
		frappe.clear_last_message()
		return contacts.plain_text(frappe.utils.strip_html(str(error)), 300)
	kind = content_kind(doc) if doc is not None else None
	return kind.problem(doc) if kind else None


def push(name: str, limit: int | None = None, queued: list[str] | None = None) -> dict:
	"""Queue up to *limit* (:data:`BATCH` by default) of campaign *name*'s pending recipients,
	:data:`CHUNK` to a transaction.

	Each chunk locks the campaign's row and reads its status again, so a pause between chunks is
	honoured and two runs never queue the same campaign at once (a run that finds the row locked stops).
	A ``Scheduled`` campaign whose time has come becomes ``Sending`` here; when nobody is left it
	becomes ``Sent``. A recipient whose mail raises is left pending and the error kept in
	``last_error``; :data:`MAX_CONSECUTIVE_ERRORS` in a row, or nobody left but failures, pauses the
	campaign. A chunk the database refused because a contact in it changed meanwhile (an unsubscribe, a
	bounce: ``frappe.QueryDeadlockError``) is rolled back whole and the next chunk reads who is pending
	again; a chunk that fails as a whole in any other way is rolled back, logged, and ends this run.

	Returns ``{"queued", "skipped", "errors", "status"}`` (``status`` None when the row was locked). The
	Email Queue rows of the chunks that went through are added to *queued*."""
	report = {"queued": 0, "skipped": 0, "errors": 0, "status": None}
	failed: list[str] = []
	limit = BATCH if limit is None else limit
	while limit > 0:
		frappe.db.savepoint(_CHUNK_SAVEPOINT)
		try:
			done = _push_chunk(name, min(CHUNK, limit), report, failed, queued)
		except frappe.QueryDeadlockError:
			# A contact of this chunk (or the campaign) changed after the chunk began, an unsubscribe
			# or a bounce say, and the database rolled the chunk back. The next chunk reads afresh.
			frappe.db.rollback()
			done = False
		except Exception:
			trace = frappe.get_traceback()
			try:
				frappe.db.rollback(save_point=_CHUNK_SAVEPOINT)
			except Exception:   # the transaction itself is gone, and the savepoint with it
				frappe.db.rollback()
			frappe.log_error(title=f"Marketing campaign {name}: batch not queued", message=trace)
			break
		commit()
		limit -= CHUNK
		if done:
			break
	return report


def _push_chunk(name: str, size: int, report: dict, failed: list[str], queued: list[str] | None = None) -> bool:
	"""One transaction of :func:`push`; True when this run is finished with the campaign. *report*,
	*failed* (the addresses whose mail raised in this run) and *queued* (Email Queue rows) are added to
	only when the chunk is through."""
	if not frappe.db.get_value(CAMPAIGN, name, "name", for_update=True, skip_locked=True):
		return True   # another run holds it (or it is gone)
	doc = frappe.get_doc(CAMPAIGN, name)
	report["status"] = doc.status
	if doc.status == SCHEDULED and doc.scheduled_at and get_datetime(doc.scheduled_at) <= now_datetime():
		_set(doc, SENDING, started_at=now_datetime(), opens_tracked=_opens_tracked())
		_started(doc)
	if doc.status != SENDING:
		return True
	emails = pending(doc, size, skip=tuple(failed))
	if not emails:
		if failed:
			_set(doc, PAUSED)
		else:
			_set(doc, DONE, finished_at=now_datetime(), last_error=None)
		report["status"] = doc.status
		return True
	content, values, utm = content_of(doc), templating.variables(doc.variables), utm_of(doc)
	counts, raised, claims, consecutive, error = Counter(), [], [], 0, None
	for email in emails:
		frappe.db.savepoint(_CONTACT_SAVEPOINT)
		try:
			queued_one = mailer.send(email, doc.template, None, content, values, category=mailer.MARKETING,
				campaign=doc.name, utm=utm, direct_links=direct_links(doc))
		except frappe.QueryDeadlockError:
			raise   # the transaction is rolled back, this chunk's earlier mails with it: push starts the chunk again
		except Exception as failure:
			trace = frappe.get_traceback()
			frappe.db.rollback(save_point=_CONTACT_SAVEPOINT)
			frappe.clear_last_message()
			if error is None:   # one Error Log a chunk, written after the rollback so that it stays
				frappe.log_error(title=f"Marketing campaign {name}: mail not queued", message=trace)
			error = contacts.plain_text(frappe.utils.strip_html(str(failure)) or type(failure).__name__, 300)
			raised.append(email)
			consecutive += 1
			if consecutive >= MAX_CONSECUTIVE_ERRORS:
				break
			continue
		consecutive = 0
		counts["queued" if queued_one else "skipped"] += 1
		if queued_one:
			claims.append(f"sent:{doc.name}:{email}")
	if consecutive >= MAX_CONSECUTIVE_ERRORS:
		_set(doc, PAUSED, last_error=error)
	elif (error or None) != (doc.last_error or None):
		_set(doc, SENDING, last_error=error)
	failed.extend(raised)
	if queued is not None and claims:   # each claim names the Email Queue row it queued
		queued.extend(json.loads(detail)["queue"] for detail in frappe.get_all(EVENT,
			filters={"dedupe_key": ("in", claims)}, pluck="detail", order_by="creation asc"))
	report.update(queued=report["queued"] + counts["queued"], skipped=report["skipped"] + counts["skipped"],
		errors=report["errors"] + len(raised), status=doc.status)
	return doc.status != SENDING


def sweep_suppressed() -> int:
	"""Take back the queued marketing mail of every contact that is suppressed; how many mails.

	``contacts.set_status`` already does this at the moment a contact is suppressed. A mail a worker
	was sending at that moment is left alone then, and comes back: Frappe returns it to "Not Sent" when
	the send fails, or 15 minutes after the worker died (``retry_sending_emails``). This finds those,
	and anything else that ended up queued for a suppressed contact, by the same rule
	(``contacts.withdraw_queued_mail``)."""
	queue, contact = frappe.qb.DocType(QUEUE), frappe.qb.DocType(CONTACT)
	emails = (frappe.qb.from_(queue).join(contact).on(contact.name == queue.reference_name)
		.select(queue.reference_name).distinct()
		.where((queue.reference_doctype == CONTACT) & queue.status.isin(list(UNSENT))
			& contact.status.isin(list(SUPPRESSED)))).run(pluck=True)
	withdrawn = 0
	for email in emails:
		try:
			withdrawn += contacts.withdraw_queued_mail(email)
		except frappe.QueryDeadlockError:   # a worker took one of the rows this moment: the next sweep looks again
			frappe.db.rollback()
			continue
		commit()
	return withdrawn


def record_failures() -> int:
	"""Write a ``Failed`` event for each marketing mail the queue gave up on ("Error": Frappe's retries
	ran out); how many were written. Once per queue row (``failed:<row>``), on the mail and campaign of
	the row's ``Sent`` event. A ``Failed`` event whose mail went out after all (someone pressed Retry
	in the queue) is removed, so the count is of mail that is still not sent."""
	queue, event, contact = frappe.qb.DocType(QUEUE), frappe.qb.DocType(EVENT), frappe.qb.DocType(CONTACT)
	rows = (frappe.qb.from_(queue).join(contact).on(contact.name == queue.reference_name)
		.left_join(event).on(event.dedupe_key == Concat("failed:", queue.name))
		.select(queue.name, queue.reference_name, queue.error)
		.where((queue.reference_doctype == CONTACT) & (queue.status == "Error") & event.name.isnull())).run(as_dict=True)
	for row in rows:
		sent = contacts.sent_by_queue(row.reference_name).get(row.name) or frappe._dict()
		lines = [line.strip() for line in (row.error or "").splitlines() if line.strip()]
		log_event(row.reference_name, FAILED, mail=sent.get("mail"), campaign=sent.get("campaign"),
			dedupe_key=f"failed:{row.name}", detail=event_detail(queue=row.name, error=lines[-1] if lines else None))
	recovered = (frappe.qb.from_(event).join(queue).on(event.dedupe_key == Concat("failed:", queue.name))
		.select(event.name).where((event.kind == FAILED) & (queue.status == "Sent"))).run(pluck=True)
	if recovered:
		frappe.db.delete(EVENT, {"name": ("in", recovered)})
	return len(rows)


# ── statistics ────────────────────────────────────────────────────────────────────────────────────────


# lazy: counted from Marketing Event on every call (indexed by campaign); upgrade path: cache per
# campaign once a list reaches tens of thousands.
def stats(campaign: str) -> dict:
	"""What happened with *campaign* (a campaign key), counted from its Marketing Events.

	``sent``: mails queued and not taken back; ``skipped`` with ``skip_reasons``: recipients it was not
	queued for (``status``: no longer subscribed when their turn came; ``dropped_by_queue``;
	``suppressed_before_send``: queued, then taken back because they unsubscribed before it went out);
	``failed``: queued mails the mail queue gave up on; ``delivered``: mails the recipient's server took
	(Amazon SES delivery events); ``opened`` / ``clicked``: recipients who opened it / clicked a link,
	``clicks``: links clicked; ``bounced`` / ``complained`` / ``unsubscribed``: recipients whose bounce,
	complaint or unsubscribe names this campaign; ``orders`` / ``revenue``: purchases credited to it
	(``marketing.attribution``) and their amount."""
	event = frappe.qb.DocType(EVENT)
	rows = (frappe.qb.from_(event).select(event.kind, Count("*"), Count(event.contact).distinct())
		.where(event.campaign == campaign).groupby(event.kind)).run()
	events = {kind: total for kind, total, _people in rows}
	people = {kind: distinct for kind, _total, distinct in rows}
	reasons: Counter = Counter()
	for detail in frappe.get_all(EVENT, filters={"campaign": campaign, "kind": SKIPPED}, pluck="detail"):
		reasons[(frappe.parse_json(detail) or {}).get("reason") or "unknown"] += 1
	return {"campaign": campaign, "sent": events.get(SENT, 0), "skipped": events.get(SKIPPED, 0),
		"skip_reasons": dict(sorted(reasons.items())), "failed": events.get(FAILED, 0),
		"opened": people.get(OPENED, 0), "clicked": people.get(contacts.CLICKED, 0), "clicks": events.get(contacts.CLICKED, 0),
		"bounced": people.get(contacts.BOUNCED, 0), "complained": people.get(contacts.COMPLAINED, 0),
		"unsubscribed": people.get(contacts.UNSUBSCRIBED, 0), "delivered": events.get(contacts.DELIVERED, 0),
		**purchases({"campaign": campaign})}


def purchases(filters: dict) -> dict:
	"""``{orders, revenue}``: the ``Purchased`` events matching *filters* and their amounts."""
	details = frappe.get_all(EVENT, filters={**filters, "kind": contacts.PURCHASED}, pluck="detail")
	revenue = sum(amount_of(detail) for detail in details)
	return {"orders": len(details), "revenue": round(revenue, 2)}


def amount_of(detail) -> float:
	"""The ``amount`` in a ``Purchased`` event's detail (0 when there is none)."""
	try:
		parsed = frappe.parse_json(detail) if detail else {}
	except ValueError:
		return 0.0
	value = parsed.get("amount") if isinstance(parsed, dict) else None
	return float(value) if isinstance(value, (int, float)) else 0.0


def progress(doc) -> dict:
	"""*doc*'s :func:`stats`, plus ``remaining``: how many of its audience are still to be queued (None
	once it is ``Sent`` or ``Cancelled``, and for a campaign with no audience)."""
	open_ = doc.status not in (DONE, CANCELLED) and (cint(doc.all_subscribed) or tag_list(doc.include_tags))
	return {**stats(doc.name), "remaining": _count(doc, pending=True) if open_ else None}
