"""My note: a clerk's own note on a lead or conversation, seen by that clerk alone.

Each clerk keeps one note per lead or deal (a CRM Private Note), written in the **My note** column of
every Leads and Deals list or in the **My note** card on the record's side panel. Saving keeps the text
before it in the note's history, which only its writer sees. No role reads CRM Private Note: every read and
write goes through this module for the session user; Administrator alone can open and export them all.
A note follows its lead onto the deal made from it. Never given to an AI.

The list column is not a field of the lead or deal: ``ffl_core.api.crm.crm_list_data`` takes it out of
what CRM asks for, fills it per row for the caller afterwards, and turns a filter on it into a filter on
the record's name, as CRM does for its Comments filter.
"""
from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import escape_html, format_datetime, pretty_date

from ffl_core.crm.deals import DEAL
from ffl_core.crm.mail import LEAD

NOTE = "CRM Private Note"
VERSION = "CRM Private Note Version"
DOCTYPES = (LEAD, DEAL)
KEY = "ffl_my_note"   # the list column and filter
LABEL = "My note"
COLUMN = {"label": LABEL, "type": "Data", "key": KEY, "width": "14rem"}
FILTER_FIELD = {"fieldname": KEY, "fieldtype": "Data", "label": LABEL}
TEXT_LIMIT = 1000
CARD_FIELD = "ffl_my_note_card"
SECTION = "ffl_my_note_section"
PLACED = "ffl_crm_my_note_placed"   # site default: the section was placed once
_MUTED = "color:var(--ink-gray-5)"
# A filter on the column, by CRM's operator: (operator on the note's text, whether the match is excluded).
_OPERATORS = {"like": ("like", False), "not like": ("like", True), "=": ("=", False), "equals": ("=", False),
	"!=": ("=", True), "not equals": ("=", True), "in": ("in", False), "not in": ("in", True)}


def _user() -> str:
	return frappe.session.user


def text(doctype: str, name: str) -> str:
	"""The session user's note on the record, or ""."""
	return frappe.db.get_value(NOTE, {"user": _user(), "reference_doctype": doctype, "reference_name": name},
		"content") or ""


def texts(doctype: str, names: list[str]) -> dict[str, str]:
	"""The session user's notes on these records, by record name."""
	if not names:
		return {}
	return dict(frappe.get_all(NOTE, filters={"user": _user(), "reference_doctype": doctype,
		"reference_name": ["in", names]}, fields=["reference_name", "content"], as_list=True))


def save(doc, new_text: str) -> str:
	"""Set the session user's note on *doc*; the text it had goes to the note's history. Returns the text."""
	new_text = (new_text or "").strip()
	if len(new_text) > TEXT_LIMIT:
		frappe.throw(_("A note holds {0} characters at most.").format(TEXT_LIMIT), title=_("Not saved"))
	name = frappe.db.get_value(NOTE, {"user": _user(), "reference_doctype": doc.doctype,
		"reference_name": doc.name})
	if not name:
		if new_text:
			frappe.get_doc({"doctype": NOTE, "user": _user(), "reference_doctype": doc.doctype,
				"reference_name": doc.name, "content": new_text}).insert(ignore_permissions=True)   # the caller's own
		return new_text
	note = frappe.get_doc(NOTE, name)
	if (note.content or "") == new_text:
		return new_text
	if note.content:
		note.append("history", {"content": note.content, "saved_on": note.modified})
	note.content = new_text
	note.save(ignore_permissions=True)   # the caller's own
	return new_text


def _history(doctype: str, name: str) -> list[frappe._dict]:
	"""The session user's earlier texts of the note, newest first."""
	note = frappe.db.get_value(NOTE, {"user": _user(), "reference_doctype": doctype, "reference_name": name})
	if not note:
		return []
	return frappe.get_all(VERSION, filters={"parenttype": NOTE, "parent": note}, fields=["content", "saved_on"],
		order_by="idx desc")


def card_html(doc) -> str:
	"""The box with the session user's note, its Save button, and its history; every value escaped (CRM
	renders it as HTML)."""
	current = text(doc.doctype, doc.name)
	parts = [f'<textarea data-ffl-my-note-text rows="3" maxlength="{TEXT_LIMIT}" class="form-textarea w-full'
		f' rounded text-base" style="resize:vertical;min-height:4.5rem">{escape_html(current)}</textarea>'
		'<div style="display:flex;align-items:flex-start;justify-content:space-between;gap:8px;margin-top:6px">']
	earlier = _history(doc.doctype, doc.name)
	parts.append(f'<details style="{_MUTED}"><summary style="cursor:pointer">{escape_html(_("History"))}</summary>'
		+ "".join('<div style="margin-top:8px">'
			f'<div style="white-space:pre-wrap;color:var(--ink-gray-7)">{escape_html(v.content or "")}</div>'
			f'<div title="{escape_html(format_datetime(v.saved_on))}">{escape_html(pretty_date(v.saved_on))}</div>'
			'</div>' for v in earlier)
		+ '</details>' if earlier else "<span></span>")
	parts.append('<button data-ffl-my-note-save type="button"'
		f' data-ffl-my-note-doctype="{escape_html(doc.doctype)}" data-ffl-my-note-name="{escape_html(doc.name)}"'
		' class="inline-flex items-center justify-center gap-2 rounded px-2 h-7 text-base'
		f' bg-surface-gray-2 text-ink-gray-8 hover:bg-surface-gray-3">{escape_html(_("Save"))}</button></div>')
	return "".join(parts)


# ---------------------------------------------------------------- the list column (crm_list_data)


def strip_column(kwargs: dict) -> None:
	"""Take the column out of the columns and rows CRM's page sends: no such field on the record."""
	for arg in ("columns", "rows"):
		value = frappe.parse_json(kwargs.get(arg) or "[]") or []
		kept = [v for v in value if (v.get("key") if isinstance(v, dict) else v) != KEY]
		if len(kept) != len(value):
			kwargs[arg] = kept


def apply_filter(doctype: str, filters: dict) -> None:
	"""A filter on the column becomes one on the record's name: the records whose note by the session user
	matches (CRM's own way for its Comments filter, crm.api.doc.apply_comments_filter)."""
	value = filters.pop(KEY, None)
	if value is None:
		return
	operator, operand = (str(value[0]).lower(), value[1]) if isinstance(value, list | tuple) and len(value) == 2 \
		else ("=", value)
	if operator == "is":
		on, out = ("!=", ""), operand != "set"
	elif operator in _OPERATORS:
		match, out = _OPERATORS[operator]
		on = (match, operand)
	else:
		frappe.throw(_("Filter {0} with Like, Equals, In or Is.").format(_(LABEL)))
	matched = frappe.get_all(NOTE, filters={"user": _user(), "reference_doctype": doctype, "content": list(on)},
		pluck="reference_name", limit_page_length=0)
	if "name" not in filters:
		filters["name"] = ["not in" if out else "in", matched]
		return
	scoped = set(frappe.get_all(doctype, filters={"name": filters["name"]}, pluck="name", limit_page_length=0))
	filters["name"] = ["in", list(scoped - set(matched) if out else scoped & set(matched))]


def strip_export(form: dict) -> None:
	"""CRM's Export on a Leads or Deals list asks for the columns on screen and the list's filters: the column
	is left out of the file, and a filter on it becomes one on the record's name (``ffl_core.api.crm.
	crm_export_query``)."""
	doctype = form.get("doctype")
	if doctype not in DOCTYPES:
		return
	fields = frappe.parse_json(form.get("fields") or "[]") or []
	if isinstance(fields, list) and KEY in fields:
		form["fields"] = json.dumps([f for f in fields if f != KEY])
	filters = frappe.parse_json(form.get("filters") or "{}") or {}
	if isinstance(filters, dict) and KEY in filters:
		apply_filter(doctype, filters)
		form["filters"] = json.dumps(filters)


def add_column(doctype: str, data: dict) -> dict:
	"""The column, last, on a list's answer, with the session user's note on each row. A kanban board has no
	columns to add it to."""
	if data.get("view_type") == "kanban" or not isinstance(data.get("data"), list):
		return data
	rows = data["data"]
	notes = texts(doctype, [r.get("name") for r in rows if r.get("name")])
	for r in rows:
		r[KEY] = notes.get(r.get("name"), "")
	data["columns"] = [c for c in data.get("columns") or [] if c.get("key") != KEY] + [dict(COLUMN, label=_(LABEL))]
	data["rows"] = [r for r in data.get("rows") or [] if r != KEY] + [KEY]
	return data


def filterable_fields(doctype: str, fields: list) -> list:
	"""CRM's filterable fields of a Leads or Deals list, with the column."""
	if doctype in DOCTYPES and not any(f.get("fieldname") == KEY for f in fields):
		fields.append(dict(FILTER_FIELD, name=KEY, value=KEY, label=_(LABEL), is_tree=False))
	return fields


def view_on_validate(doc, method=None) -> None:
	"""A list view saved with the column (CRM's page sends back the columns it was given) is saved without
	it: it is no field of the record, and the list adds it again (doc_events, CRM View Settings)."""
	if doc.dt not in DOCTYPES:
		return
	for field in ("columns", "rows"):
		value = json.loads(doc.get(field) or "[]") if isinstance(doc.get(field), str) else doc.get(field)
		if not isinstance(value, list):
			continue
		kept = [v for v in value if (v.get("key") if isinstance(v, dict) else v) != KEY]
		if len(kept) != len(value):
			doc.set(field, json.dumps(kept))


# ---------------------------------------------------------------- lead to deal, deleted records


def deal_inserted(doc, method=None) -> None:
	"""A deal made from a lead takes the lead's notes, their history with them (doc_events, after_insert)."""
	if doc.get("lead"):
		frappe.db.set_value(NOTE, {"reference_doctype": LEAD, "reference_name": doc.lead},
			{"reference_doctype": DEAL, "reference_name": doc.name}, update_modified=False)


def record_trashed(doc, method=None) -> None:
	"""A deleted lead or deal takes its notes with it (doc_events, on_trash)."""
	names = frappe.get_all(NOTE, filters={"reference_doctype": doc.doctype, "reference_name": doc.name}, pluck="name")
	if names:
		frappe.db.delete(VERSION, {"parenttype": NOTE, "parent": ["in", names]})
		frappe.db.delete(NOTE, {"name": ["in", names]})


# ---------------------------------------------------------------- the side panel


def place() -> bool:
	"""The My note section in the Lead and Deal side panels, right above Notes. Placed once: a section a
	manager removed stays removed. Returns whether a layout changed."""
	from ffl_core.crm import notes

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
		at = next((i for i, s in enumerate(sections) if s.get("name") == notes.SECTION), len(sections))
		sections.insert(at, {"name": SECTION, "label": LABEL, "opened": True,
			"columns": [{"name": "ffl_my_note_column", "fields": [CARD_FIELD]}]})
		layout.layout = json.dumps(sections)
		layout.save(ignore_permissions=True)   # the CRM page layout, written by migrate
		changed = True
	if found:   # no side panel yet (CRM's default layouts not made): tried again on the next migrate
		frappe.db.set_default(PLACED, "1")
	return changed
