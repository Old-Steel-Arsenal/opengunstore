"""What the store's CRM pages (``/conversations``, ``crm_ui/``) read and change, beyond what ``api.crm`` and
CRM's own endpoints already do for Frappe CRM's pages.

Nothing is kept for these pages alone: a conversation is a CRM Deal, mail not filed as one a CRM Lead, a mail a
Communication, so both CRMs always show the same thing. Lists go through ``frappe.get_list`` and every record
through ``reply_draft.record``, as the caller: these pages show nobody more than ``/crm`` does. Sending,
scheduling and unsubscribes are the endpoints CRM's own composer calls.

Times leave here with their offset (:func:`_at`): the reader may be in another time zone than the store.
"""
from __future__ import annotations

import json
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, get_fullname, get_system_timezone

from ffl_core.crm import customer as deal_customer
from ffl_core.crm import deals, digest, mail, memory, my_note, notes, pos_link_on, reply_draft, sell_requests, team, unread, version
from ffl_core.crm.deals import DEAL, DONE
from ffl_core.crm.mail import CATEGORY, CATEGORY_FIELD, LEAD, OTHER_MAIL, OWNER_FIELD
from ffl_core.utils import html_to_plain_text

PAGE = 50
MAIL_LIMIT = 200   # lazy: a conversation's newest mails; upgrade path: a Load earlier button
SNIPPET = 160
SEARCH_LIMIT = 8
WAITING = "awaiting_reply_since"
VIEWS = ("inbox", "mine", "sell", "all")
TASK = "CRM Task"
CONTACT = "Contact"
SETTINGS = team.SETTINGS
# What a manager changes on the Settings page; the rest of Lead Mail Settings stays on its desk form.
SETTING_FIELDS = ("crm_version", "crm_default_assignee", "primary_team_address", "blocked_sender_domains", "own_domains",
	"spam_folder", "crm_draft_on_arrival", "crm_wants_from_memory", "crm_daily_digest", "crm_digest_recipients",
	"crm_pos_link", "crm_deal_holds")
SETTING_TABLES = {"crm_mail_handlers": ("user", "handles"), "category_rules": ("domain", "category"),
	"team_addresses": ("address", "address_type", "collector", "assignment")}


def store_name() -> str:
	return reply_draft._store_name() or "CRM"


def _at(value) -> str | None:
	"""A stored time (the site's own, without a zone) as ISO 8601 with its offset."""
	return get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone())).isoformat() if value else None


def _people(users) -> list[dict]:
	return [{"user": u, "name": get_fullname(u)} for u in users]


def _assignees(value: str | None) -> list[str]:
	try:
		return [u for u in json.loads(value or "[]") if u]
	except ValueError:
		return []


def boot() -> dict:
	"""Who is signed in, their choices, and what the pages offer."""
	user = frappe.session.user
	boxes = frappe.get_all("User Email", filters={"parenttype": "User", "parent": user, "enable_outgoing": 1},
		fields=["email_account", "email_id"], order_by="idx asc")
	if len(boxes) == 1 and (boxes[0].email_id or "").lower() == user.lower():
		boxes = []   # as CRM's composer: Frappe sends from the default account
	own = {user, *(b.email_id for b in boxes if b.email_id), *(r.address for r in team.rows())}
	return {"own_addresses": sorted(a.lower() for a in own if a), "user": {"user": user, "name": get_fullname(user)}, "staff": _people(team.staff_users()),
		"store": store_name(), "timezone": get_system_timezone(), "prefs": version.prefs(),
		"mailboxes": [{"label": f"{b.email_account} <{b.email_id}>", "value": b.email_id} for b in boxes if b.email_id],
		"currency": frappe.db.get_default("currency"), "can_manage": bool(frappe.has_permission(SETTINGS, "write")),
		"can_write_templates": bool(frappe.has_permission("Email Template", "write")), "pos_link": pos_link_on(),
		"categories": frappe.get_all(CATEGORY, pluck="name", order_by="name asc")}


# ── lists ──

def _finished() -> list[str]:
	return [*deals._statuses(closed=True), DONE]


def _view_filters(view: str, status: str = "open", assigned: str = "") -> list:
	if view not in VIEWS:
		frappe.throw(_("There is no such list."))
	ended = ["status", "not in", _finished()]
	if view == "inbox":
		return [["deal_owner", "is", "not set"], ["communication_status", "=", "Open"], ended]
	if view == "mine":
		return [["_assign", "like", f'%"{frappe.session.user}"%'], ended]
	if view == "sell":
		return [[sell_requests.SELL, "=", 1], ended]
	filters = {"open": [ended], "closed": [["status", "in", _finished()]]}.get(status, [])
	if assigned == "nobody":
		filters = [*filters, ["deal_owner", "is", "not set"]]
	elif assigned:
		filters = [*filters, ["_assign", "like", f'%"{assigned}"%']]
	return filters


def _count(doctype: str, filters: list) -> int:
	return cint(frappe.get_list(doctype, filters=filters, fields=[{"COUNT": "name", "as": "n"}], order_by=None)[0].n)


def counts() -> dict:
	"""The numbers beside the sidebar's lists."""
	return {**{view: _count(DEAL, _view_filters(view)) for view in ("inbox", "mine", "sell")},
		"other": _count(LEAD, _mail_filters("unsorted"))}


def _latest_mail(doctype: str, names: list[str]) -> dict[str, frappe._dict]:
	"""Each record's newest mail (``name``, ``subject``, ``communication_date``)."""
	out: dict[str, frappe._dict] = {}
	if names:
		for m in frappe.get_all("Communication", filters={"reference_doctype": doctype, "reference_name": ["in", names],
				"communication_type": "Communication", "communication_medium": "Email"},
				fields=["name", "reference_name", "subject", "communication_date"], order_by="communication_date desc"):
			out.setdefault(m.reference_name, m)
	return out


def _snippet(m) -> str:
	"""The start of what the mail itself says, without the mail it answers."""
	kind = "in" if m.sent_or_received == "Received" else "out"
	return " ".join(reply_draft._body(frappe._dict(kind=kind, sender=m.sender, html=m.content)).split())[:SNIPPET]


def _latest_with_lead(rows: list) -> None:
	"""Each deal's ``mail``: its newest, or its lead's: CRM leaves on the lead what came before the deal."""
	latest, by_lead = _latest_mail(DEAL, [r.name for r in rows]), _latest_mail(LEAD, [r.lead for r in rows if r.lead])
	for r in rows:
		both = [m for m in (latest.get(r.name), by_lead.get(r.lead)) if m]
		r.mail = max(both, key=lambda m: m.communication_date) if both else None


def _with_mail(doctype: str, rows: list) -> list:
	"""Each row's ``subject`` and ``text``: the record's AI summary, else the start of its newest mail."""
	if doctype == DEAL:
		_latest_with_lead(rows)
	else:
		latest = _latest_mail(doctype, [r.name for r in rows])
		for r in rows:
			r.mail = latest.get(r.name)
	bare = {r.mail.name for r in rows if r.mail and not r.get(memory.SUMMARY)}
	bodies = {m.name: _snippet(m) for m in frappe.get_all("Communication", filters={"name": ["in", list(bare)]},
		fields=["name", "content", "sender", "sent_or_received"])} if bare else {}
	for r in rows:
		m = r.mail
		r.subject = (m and m.subject) or ""
		r.text = r.pop(memory.SUMMARY, None) or (m and bodies.get(m.name)) or ""
	return rows


def _waiting(row) -> str | None:
	"""Since when the customer waits for an answer, or None."""
	return _at(row.get(WAITING)) if row.get("communication_status") == "Open" and row.status not in _finished() else None


def listed(view: str, status: str = "open", assigned: str = "", start: int = 0, count: int = PAGE) -> dict:
	"""*count* conversations: the longest waiting first; the whole list newest first."""
	count = max(cint(count), 1)
	order = "modified desc" if view == "all" else f"communication_status asc, {WAITING} asc, modified desc"
	rows = frappe.get_list(DEAL, filters=_view_filters(view, status, assigned), order_by=order, limit_start=cint(start),
		limit_page_length=count + 1, fields=["name", "lead_name", "email", "status", "lead", "deal_owner", "_assign",
			"communication_status", WAITING, "modified", memory.SUMMARY, sell_requests.SELL])
	more, rows = len(rows) > count, _with_mail(DEAL, rows[:count])
	mine, fresh = my_note.texts(DEAL, [r.name for r in rows]), unread.newest(rows)
	return {"more": more, "rows": [{"name": r.name, "title": r.lead_name or r.email or r.name, "subject": r.subject, "text": r.text,
		"status": r.status, "finished": r.status in _finished(), "sell": bool(r.get(sell_requests.SELL)),
		"waiting_since": _waiting(r), "modified": _at(r.modified), "assignees": _people(_assignees(r._assign)),
		"my_note": mine.get(r.name) or "", "unread": r.name in fresh} for r in rows]}


def _mail_filters(category: str = "") -> list:
	"""Mail no conversation was made of: a lead not converted. *category* "unsorted": the ones not filed as Other mail."""
	filters = [["converted", "=", 0]]
	if category == "unsorted":
		still = frappe.get_all("CRM Lead Status", filters={"type": ["in", digest.OPEN_STATUS_TYPES], "name": ["!=", OTHER_MAIL]},
			pluck="name")
		return [*filters, ["status", "in", still or [""]]]
	filters.append(["status", "=", OTHER_MAIL])
	return [*filters, [CATEGORY_FIELD, "=", category]] if category else filters


def other_mail(category: str = "", start: int = 0) -> dict:
	"""A page of mail that is no conversation, newest first."""
	rows = frappe.get_list(LEAD, filters=_mail_filters(category), order_by="modified desc", limit_start=cint(start),
		limit_page_length=PAGE + 1, fields=["name", "lead_name", "email", "status", CATEGORY_FIELD, "modified", memory.SUMMARY])
	more, rows = len(rows) > PAGE, _with_mail(LEAD, rows[:PAGE])
	return {"more": more, "rows": [{"name": r.name, "title": r.lead_name or r.email or r.name, "email": r.email,
		"subject": r.subject, "text": r.text, "category": r.get(CATEGORY_FIELD) if r.status == OTHER_MAIL else None,
		"modified": _at(r.modified)} for r in rows]}


# ── one conversation ──

def _mails(records: list[tuple[str, str]]) -> list[dict]:
	"""The records' emails, oldest first, as CRM's own page finds them (their reference, or a timeline link)."""
	from frappe.desk.form.load import get_communication_data

	found = {}
	for doctype, name in records:
		for m in get_communication_data(doctype, name, 0, MAIL_LIMIT):
			if m.communication_medium == "Email" or m.communication_type == "Automated Message":
				found[m.name] = m
	if not found:
		return []
	names = list(found)
	more = {r.name: r for r in frappe.get_all("Communication", filters={"name": ["in", names]},
		fields=["name", "sent_or_received", "owner", "send_after"])}
	files: dict[str, list] = {}
	for f in frappe.get_all("File", filters={"attached_to_doctype": "Communication", "attached_to_name": ["in", names]},
			fields=["name", "attached_to_name", "file_name", "file_url", "file_size"], order_by="creation asc"):
		files.setdefault(f.attached_to_name, []).append(_file(f))
	out = []
	for m in found.values():
		extra = more[m.name]
		m.sent_or_received = extra.sent_or_received
		scheduled = m.delivery_status == "Scheduled"
		out.append({"name": m.name, "ours": digest._ours(m), "sender": m.sender or "", "sender_name": m.sender_full_name or m.sender or "",
			"to": m.recipients or "", "cc": m.cc or "", "bcc": m.bcc or "", "subject": m.subject or "", "html": m.content or "",
			"at": _at((extra.send_after if scheduled else None) or m.communication_date or m.creation),
			"status": "Opened" if m.read_by_recipient else m.delivery_status or "", "scheduled": scheduled,
			"can_change": scheduled and extra.owner == frappe.session.user, "attachments": files.get(m.name, [])})
	return sorted(out, key=lambda m: m["at"])


def _file(f) -> dict:
	return {"name": f.name, "file_name": f.file_name, "file_url": f.file_url, "size": cint(f.file_size)}


def _notes(doc) -> list[dict]:
	"""Staff notes, website inquiries that came with no mail, and the comments staff left in the old CRM: pinned
	first, then newest first."""
	out = [{"name": n.name, "text": notes._text(n), "by": get_fullname(n.owner), "at": _at(n.creation), "pinned": bool(n.pinned)}
		for n in notes.notes(doc, 0)[0]]
	out += [{"name": m.name, "text": html_to_plain_text(m.html).strip() or m.subject, "by": m.subject or _("Website"), "at": _at(m.creation),
		"pinned": False} for m in reply_draft._messages(doc) if m.kind == "note"]
	for doctype, name in reply_draft._timeline(doc):
		out += [{"name": c.name, "text": html_to_plain_text(c.content or "").strip(), "by": get_fullname(c.owner), "at": _at(c.creation),
			"pinned": False} for c in frappe.get_all("Comment", filters={"reference_doctype": doctype, "reference_name": name,
				"comment_type": "Comment"}, fields=["name", "content", "owner", "creation"])]
	return sorted(out, key=lambda n: (n["pinned"], n["at"]), reverse=True)


def _tasks(records: list[tuple[str, str]]) -> list[dict]:
	return [{"name": t.name, "title": t.title, "due": _at(t.due_date), "assigned_to": get_fullname(t.assigned_to) if t.assigned_to else ""}
		for doctype, name in records for t in frappe.get_list(TASK, filters={"reference_doctype": doctype,
			"reference_docname": name, "status": ["in", digest.OPEN_TASK_STATUSES]},
			fields=["name", "title", "due_date", "assigned_to"], order_by="due_date asc")]


def _sell(deal) -> dict | None:
	"""A sell request's gun, photos and where the buy stands."""
	if not sell_requests.is_sell_request(deal):
		return None
	value = lambda label: deal.get(sell_requests.FIELDS[label]) or ""  # noqa: E731
	stage = "received" if sell_requests.received(deal) else "accepted" if deal.get(sell_requests.ACCEPTED) \
		else "offered" if flt(deal.get(sell_requests.OFFER)) else "new"
	return {"gun": " ".join(v for v in (value("Manufacturer"), value("Model")) if v), "stage": stage,
		"offer": flt(deal.get(sell_requests.OFFER)), "currency": deal.get("currency"),
		"details": [{"label": label, "value": value(label)} for label in sell_requests.FIELDS
			if label not in ("Manufacturer", "Model") and value(label)],
		"photos": [{"url": p.get("file") or p["url"], "copied": bool(p.get("file"))} for p in sell_requests.photos_of(deal)
			if not p.get("gone")]}


def conversation(doctype: str, name: str) -> dict:
	"""Everything the conversation page shows but the customer's cards, which it asks for one by one."""
	doc = reply_draft.record(doctype, name, "read")
	if doctype == LEAD and doc.get("converted"):
		deal = memory._deal_of_lead(name)
		if deal:
			return {"moved_to": deal}
	records = reply_draft._timeline(doc)
	mails = _mails(records)
	deal = doctype == DEAL
	contact = deal_customer._primary_contact(doc) if deal else None
	title = doc.get("lead_name") or doc.get("email") or doc.name
	return {"doctype": doctype, "name": doc.name, "title": title,
		"person": " ".join(filter(None, (doc.get("first_name"), doc.get("last_name")))) or title, "first_name": doc.get("first_name") or "", "email": doc.get("email") or "", "phone": doc.get("mobile_no") or doc.get("phone") or "",
		"contact": contact, "status": doc.status, "finished": deals.is_finished(doc.status) if deal else False,
		"done": deal and doc.status == DONE, "waiting_since": _waiting(doc), "subject": mails[-1]["subject"] if mails else "",
		"category": doc.get(CATEGORY_FIELD) if doctype == LEAD and doc.status == OTHER_MAIL else None,
		"assignees": _people(_assignees(doc.get("_assign"))), "can_write": bool(frappe.has_permission(doctype, "write", doc=doc)),
		"sell": _sell(doc) if deal else None, "mails": mails, "notes": _notes(doc), "tasks": _tasks(records),
		"my_note": my_note.text(doctype, name), "unread_to": unread.newest([doc]).get(doc.name) if deal else None,
		"files": [_file(f) for dt, dn in records for f in frappe.get_all("File", filters={"attached_to_doctype": dt, "attached_to_name": dn,
			"is_folder": 0}, fields=["name", "file_name", "file_url", "file_size"], order_by="creation desc")]}


def mark_read(name: str, read_to: str) -> None:
	reply_draft.record(DEAL, name, "read")
	unread.mark(name, read_to)


# ── who has it, and where it goes ──

def _assign_one(doctype: str, name: str, user: str) -> None:
	from frappe.desk.form.assign_to import _add

	reply_draft.record(doctype, name, "write")
	if frappe.db.exists("ToDo", {"reference_type": doctype, "reference_name": name, "allocated_to": user, "status": "Open"}):
		frappe.db.set_value(doctype, name, OWNER_FIELD[doctype], user, update_modified=False)
		return
	_add({"assign_to": [user], "doctype": doctype, "name": name})   # CRM's ToDo hook makes them the owner


def assign(names: list[str], user: str) -> dict:
	"""Give conversations to *user*, who becomes their owner; anyone already on them stays, as in the old CRM."""
	if user not in team.staff_users():
		frappe.throw(_("Pick someone who answers customers."))
	for name in names:
		_assign_one(DEAL, name, user)
	return {"assigned": len(names)}


def unassign(name: str, user: str | None = None) -> list[dict]:
	"""Take *user* (nobody named: everyone) off a conversation. Its owner stays while they are on it, else
	the person assigned last of those left owns it; nobody left, nobody does, and a waiting customer is back in the Inbox. Returns who is on it now."""
	from frappe.desk.form.assign_to import _remove

	doc = reply_draft.record(DEAL, name, "write")
	on, owner = _assignees(doc.get("_assign")), doc.get("deal_owner")
	for person in [user] if user else on:
		if person in on:   # checked above: a caller who takes themselves off may lose the record on the way
			_remove(DEAL, name, person, ignore_permissions=True)
	left = frappe.get_all("ToDo", filters={"reference_type": DEAL, "reference_name": name, "status": "Open"},
		pluck="allocated_to", order_by="creation desc")
	# CRM's ToDo hook empties the owner whoever was taken off.
	frappe.db.set_value(DEAL, name, "deal_owner", owner if owner in left else left[0] if left else None, update_modified=False)
	return _people(_assignees(frappe.db.get_value(DEAL, name, "_assign")))


def leave(name: str) -> bool:
	"""Take the caller off a conversation someone else is on too. False, with nothing changed, when nobody else is."""
	if not isinstance(name, str):
		return False
	# Locked: of two people leaving at once, the second is the last one on it.
	on = _assignees(frappe.db.get_value(DEAL, name, "_assign", for_update=True))
	if not set(on) - {frappe.session.user}:
		return False
	unassign(name, frappe.session.user)
	return True


def reopen(name: str) -> str:
	"""A conversation closed by hand goes back to the open ones. Returns its stage."""
	reply_draft.record(DEAL, name, "write")
	deals.reopen(name)
	return frappe.db.get_value(DEAL, name, "status")


def make_conversation(lead: str, user: str | None = None) -> str:
	"""Mail filed as other mail, or not sorted yet, becomes a conversation, given to *user* when named."""
	doc = reply_draft.record(LEAD, lead, "write")
	if not doc.converted and frappe.db.get_value("CRM Lead Status", doc.status, "type") not in digest.OPEN_STATUS_TYPES \
			or doc.status == OTHER_MAIL:
		doc.status = mail._open_lead_status()
		doc.save()
	doctype, name = mail.to_deal(LEAD, lead)
	if doctype != DEAL:
		frappe.throw(_("This mail could not be made a conversation."))
	if user:
		assign([name], user)
	return name


def file_mail(lead: str, category: str) -> None:
	"""File mail as other mail of *category*."""
	doc = reply_draft.record(LEAD, lead, "write")
	if doc.converted:
		frappe.throw(_("This mail is a conversation already."))
	if not frappe.db.exists(CATEGORY, category):
		frappe.throw(_("Pick a category."))
	doc.status = OTHER_MAIL
	doc.set(CATEGORY_FIELD, category)
	doc.save()


def finish_task(task: str) -> None:
	doc = frappe.get_doc(TASK, task)
	doc.check_permission("write")
	doc.status = "Done"
	doc.save()


# ── people ──

def _open_counts(contacts: list[str]) -> dict[str, int]:
	"""How many of each contact's conversations the caller may read are open."""
	rows = frappe.get_all("CRM Contacts", filters={"parenttype": DEAL, "contact": ["in", contacts or [""]]}, fields=["contact", "parent"])
	still = set(frappe.get_list(DEAL, filters={"name": ["in", [r.parent for r in rows] or [""]], "status": ["not in", _finished()]},
		pluck="name", limit_page_length=0))
	out: dict[str, int] = {}
	for contact, parent in {(r.contact, r.parent) for r in rows}:
		out[contact] = out.get(contact, 0) + (parent in still)
	return out


def people(q: str = "", start: int = 0) -> dict:
	"""A page of the people who have a conversation; with *q*, of every contact it finds."""
	filters, either = [], None
	q = (q or "").strip()
	if q:
		either = [[field, "like", f"%{q}%"] for field in ("full_name", "email_id", "mobile_no", "phone")]
	else:
		filters = [["name", "in", frappe.get_all("CRM Contacts", filters={"parenttype": DEAL}, pluck="contact", distinct=True) or [""]]]
	rows = frappe.get_list(CONTACT, filters=filters, or_filters=either, order_by="modified desc", limit_start=cint(start),
		limit_page_length=PAGE + 1, fields=["name", "full_name", "email_id", "mobile_no", "phone"])
	more, rows = len(rows) > PAGE, rows[:PAGE]
	still = _open_counts([r.name for r in rows])
	return {"more": more, "rows": [{"name": r.name, "title": r.full_name or r.email_id or r.name, "email": r.email_id or "",
		"phone": r.mobile_no or r.phone or "", "open": still.get(r.name, 0)} for r in rows]}


def person(contact: str) -> dict:
	"""One contact: their conversations, and their POS customer's card when they are one."""
	if not frappe.db.exists(CONTACT, contact):
		frappe.throw(_("This contact no longer exists."), frappe.DoesNotExistError)
	frappe.has_permission(CONTACT, "read", doc=contact, throw=True)
	c = frappe.db.get_value(CONTACT, contact, ["full_name", "email_id", "mobile_no", "phone"], as_dict=True)
	on = frappe.get_all("CRM Contacts", filters={"parenttype": DEAL, "contact": contact}, pluck="parent")
	rows = frappe.get_list(DEAL, filters={"name": ["in", on or [""]]}, order_by="modified desc", limit_page_length=PAGE,
		fields=["name", "lead_name", "status", "lead", "_assign", "modified", memory.SUMMARY])
	customer = deals.customer_of(contact) if pos_link_on() else None
	# The card is a deal's (deal_customer_summary): for someone who may read one of theirs, or the store's own records.
	if customer and not rows and not (frappe.has_permission("Customer", "read", doc=customer) and frappe.has_permission("Sales Invoice", "read")):
		customer = None
	return {"name": contact, "title": c.full_name or c.email_id or contact, "email": c.email_id or "", "phone": c.mobile_no or c.phone or "",
		"customer": deal_customer.about(customer) if customer else None,
		"conversations": [{"name": r.name, "subject": r.subject or r.lead_name, "text": r.text, "status": r.status,
			"finished": r.status in _finished(), "modified": _at(r.modified), "assignees": _people(_assignees(r._assign))}
			for r in _with_mail(DEAL, rows)]}


def search(q: str) -> dict:
	"""People, conversations and mail subjects that hold *q*."""
	q = (q or "").strip()
	if len(q) < 2:
		return {"people": [], "conversations": []}
	like = f"%{q}%"
	fields = ["name", "lead_name", "email", "status", "lead"]
	found = {r.name: r for r in frappe.get_list(DEAL, or_filters=[[f, "like", like] for f in ("lead_name", "email", "mobile_no", "name")],
		fields=fields, order_by="modified desc", limit_page_length=SEARCH_LIMIT)}
	if len(found) < SEARCH_LIMIT:
		on = {}   # a deal's own mail, and what its customer wrote before it was one (it stays on the lead)
		for doctype in (DEAL, LEAD):
			on[doctype] = frappe.get_all("Communication", filters={"reference_doctype": doctype, "communication_medium": "Email",
				"subject": ["like", like]}, pluck="reference_name", order_by="creation desc", limit=100) or [""]
		for r in frappe.get_list(DEAL, or_filters=[["name", "in", on[DEAL]], ["lead", "in", on[LEAD]]], fields=fields,
				order_by="modified desc", limit_page_length=2 * SEARCH_LIMIT):
			if len(found) < SEARCH_LIMIT:
				found.setdefault(r.name, r)
	_latest_with_lead(list(found.values()))
	return {"people": people(q)["rows"][:SEARCH_LIMIT], "conversations": [{"name": r.name, "title": r.lead_name or r.email or r.name,
		"subject": r.mail.subject if r.mail else "", "status": r.status} for r in found.values()]}


# ── the store's settings ──

def settings() -> dict:
	"""Lead Mail Settings as the Settings page edits them, and what its pickers offer."""
	frappe.has_permission(SETTINGS, "read", throw=True)
	doc = frappe.get_doc(SETTINGS)
	meta = doc.meta
	values = {f: cint(doc.get(f)) if meta.get_field(f).fieldtype == "Check" else doc.get(f) or "" for f in SETTING_FIELDS}
	values["crm_version"] = version.mode()
	for table, fields in SETTING_TABLES.items():
		values[table] = [{f: row.get(f) or "" for f in fields} for row in doc.get(table)]
	return {"values": values, "locked": _locked(doc), "collectors": frappe.get_all("Email Account", filters={"enable_incoming": 1}, pluck="name", order_by="name asc")}


def _locked(doc) -> list[str]:
	"""The settings of the page the caller may not change, which a save would leave as they were without a word."""
	return [f for f in (*SETTING_FIELDS, *SETTING_TABLES) if not doc.has_permlevel_access_to(f, permission_type="write")]


def save_settings(values: dict) -> dict:
	"""Change the settings named in *values* (a table: all its rows); the DocType's own checks apply."""
	doc = frappe.get_doc(SETTINGS)
	doc.check_permission("write")
	unknown = set(values) - set(SETTING_FIELDS) - set(SETTING_TABLES)
	if unknown:
		frappe.throw(_("{0} is not a setting of this page.").format(", ".join(sorted(unknown))))
	locked = set(values) & set(_locked(doc))
	if locked:
		frappe.throw(_("Only a System Manager can change {0}.").format(", ".join(_(doc.meta.get_label(f)) for f in sorted(locked))),
			frappe.PermissionError)
	for field, value in values.items():
		if field not in SETTING_TABLES:
			doc.set(field, value)
			continue
		fields = SETTING_TABLES[field]
		if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
			frappe.throw(_("A table needs its rows."))
		doc.set(field, [{f: row.get(f) or None for f in fields} for row in value if row.get(fields[0])])
	doc.save()
	return settings()
