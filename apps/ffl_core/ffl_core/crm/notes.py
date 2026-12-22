"""Staff notes on the Lead and Deal pages' side panel: what one employee leaves for the next.

A note is CRM's own FCRM Note on the record, so it is also on the page's Notes tab and in its
activity, and can be edited, pinned or deleted there. The card lists the record's notes (a deal's
lead's too, as CRM's Notes tab does), pinned first, then newest first, and adds one to the record on
screen from a box under them (an employee who may change the record). Notes the POS writes itself are
left out: a website inquiry (``crm.inquiries``: an event id, or the title it had before that field) is
the customer's message, and a web order's notes (``crm.web_orders``) are on the activity. Staff notes
are never given to an AI (``crm.reply_draft`` and ``crm.memory`` read inquiry notes only).

The section sits below Memory, placed once at migrate: a section a manager removed stays removed.
"""
from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import escape_html, format_datetime, get_fullname, pretty_date

from ffl_core.utils import html_to_plain_text
from ffl_core.crm.deals import DEAL
from ffl_core.crm.inquiries import EVENT_FIELD
from ffl_core.crm.mail import LEAD

NOTE = "FCRM Note"
CARD_FIELD = "ffl_notes_card"
SECTION = "ffl_notes_section"
DOCTYPES = (LEAD, DEAL)
PLACED = "ffl_crm_notes_placed"   # site default: the section was placed once
SHOWN = 20
TEXT_LIMIT = 4000
TITLE_LIMIT = 60
# lazy: the POS's own notes are told apart by their English titles (web_orders, inquiries before event ids); upgrade
# path: a flag the writers set, if a store translates those titles.
SYSTEM_TITLES = ("Web order %", "Recovered by %", "Website % (%)")
_MUTED = "color:var(--ink-gray-5)"


def _records(doc) -> list[tuple[str, str]]:
	"""The records whose notes the card shows: a deal's lead too, when the user may read it."""
	out = [(doc.doctype, doc.name)]
	lead = doc.doctype == DEAL and doc.get("lead")
	if lead and frappe.db.exists(LEAD, lead) and frappe.has_permission(LEAD, "read", doc=lead):
		out.append((LEAD, lead))
	return out


def _filters(doctype: str, name: str) -> list:
	filters = [[NOTE, "reference_doctype", "=", doctype], [NOTE, "reference_docname", "=", name]]
	filters += [[NOTE, "title", "not like", t] for t in SYSTEM_TITLES]
	if frappe.db.has_column(NOTE, EVENT_FIELD):
		filters.append([NOTE, EVENT_FIELD, "is", "not set"])
	return filters


def notes(doc) -> tuple[list[frappe._dict], int]:
	"""The record's staff notes the card shows (pinned first, then newest first, :data:`SHOWN` at most), and
	how many there are in all."""
	out, total = [], 0
	for doctype, name in _records(doc):
		filters = _filters(doctype, name)
		total += frappe.db.count(NOTE, filters)
		out += frappe.get_all(NOTE, filters=filters, fields=["name", "title", "content", "owner", "creation", "pinned"],
			order_by="pinned desc, creation desc", limit=SHOWN)
	out.sort(key=lambda n: (bool(n.pinned), n.creation), reverse=True)
	return out[:SHOWN], total


def _text(note) -> str:
	text = html_to_plain_text(note.content or "").strip()
	return text or (note.title or "")


def card_html(doc, rows: list, total: int) -> str:
	"""Each note's text, then who wrote it and when, then the box to add one to *doc*; every value escaped (CRM
	renders it as HTML)."""
	parts = []
	for n in rows:
		pin = "📌 " if n.pinned else ""
		parts.append('<div style="margin-bottom:10px">'
			f'<div style="white-space:pre-wrap">{pin}{escape_html(_text(n))}</div>'
			f'<div style="{_MUTED}" title="{escape_html(format_datetime(n.creation))}">'
			f'{escape_html(get_fullname(n.owner))} · {escape_html(pretty_date(n.creation))}</div></div>')
	if total > len(rows):
		parts.append(f'<div style="{_MUTED};margin-bottom:10px">'
			f'{escape_html(_("{0} more on the Notes tab").format(total - len(rows)))}</div>')
	if not frappe.has_permission(doc.doctype, "write", doc=doc.name):
		return "".join(parts)
	parts.append(f'<textarea data-ffl-note-text rows="2" maxlength="{TEXT_LIMIT}" class="form-textarea w-full rounded'
		' text-base" style="resize:vertical"></textarea>'
		f'<div style="text-align:right;margin-top:6px"><button data-ffl-note-add type="button"'
		f' data-ffl-note-doctype="{escape_html(doc.doctype)}" data-ffl-note-name="{escape_html(doc.name)}"'
		' class="inline-flex items-center justify-center gap-2 rounded px-2 h-7 text-base'
		f' bg-surface-gray-2 text-ink-gray-8 hover:bg-surface-gray-3">{escape_html(_("Add note"))}</button></div>')
	return "".join(parts)


def card(doc) -> dict:
	return {"html": card_html(doc, *notes(doc))}


def add(doc, text: str) -> dict:
	"""A new note on *doc* from the card's box; the card as it is now. The caller has checked that the user may
	change *doc* (``api.crm.notes_add``)."""
	text = (text or "").strip()
	if not text:
		frappe.throw(_("Write a note first."), title=_("Not added"))
	if len(text) > TEXT_LIMIT:
		frappe.throw(_("A note holds {0} characters at most.").format(TEXT_LIMIT), title=_("Not added"))
	# Frappe strips markup from a Data field and refuses an empty title: angle brackets go from the title.
	first = text.splitlines()[0].replace("<", "").replace(">", "").strip() or _("Note")
	title = first if len(first) <= TITLE_LIMIT else first[:TITLE_LIMIT - 1].rstrip() + "…"
	content = "".join(f"<p>{escape_html(line)}</p>" for line in text.splitlines()) or "<p></p>"
	note = frappe.get_doc({"doctype": NOTE, "title": title, "content": content,
		# Not under the user's own rights: from CRM 16.10 a note goes only under a record the user owns or is assigned,
		# and an employee a conversation was taken over from still has it open (shared with them, to change too).
		"reference_doctype": doc.doctype, "reference_docname": doc.name}).insert(ignore_permissions=True)
	if not frappe.has_permission(NOTE, "write", doc=note):   # theirs to read and correct on the Notes tab all the same
		frappe.share.add_docshare(NOTE, note.name, frappe.session.user, read=1, write=1, flags={"ignore_share_permission": 1})
	return card(doc)


def place() -> bool:
	"""The Notes section in the Lead and Deal side panels, right below Memory. Placed once. Returns whether
	a layout changed."""
	from ffl_core.crm import memory
	from ffl_core.crm.setup import CARD_SECTION, SELL_SECTION

	if frappe.db.get_default(PLACED):
		return False
	changed = found = False
	for doctype in DOCTYPES:
		name = f"{doctype}-Side Panel"
		if not frappe.db.exists("CRM Fields Layout", name):
			continue
		found = True
		layout = frappe.get_doc("CRM Fields Layout", name)
		sections = json.loads(layout.layout or "[]")
		if any(s.get("name") == SECTION for s in sections):
			continue
		above = ("contacts_section", CARD_SECTION, SELL_SECTION, memory.SECTION)
		at = 0
		while at < len(sections) and sections[at].get("name") in above:
			at += 1
		sections.insert(at, {"name": SECTION, "label": "Notes", "opened": True,
			"columns": [{"name": "ffl_notes_column", "fields": [CARD_FIELD]}]})
		layout.layout = json.dumps(sections)
		layout.save(ignore_permissions=True)   # the CRM page layout, written by migrate
		changed = True
	if found:   # no side panel yet (CRM's default layouts not made): tried again on the next migrate
		frappe.db.set_default(PLACED, "1")
	return changed
