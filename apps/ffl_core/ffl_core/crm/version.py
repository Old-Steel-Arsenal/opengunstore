"""Which CRM a person works in: Frappe CRM's own pages (``/crm``) or the store's (``/conversations``).

Both read and write the same records, so a conversation can be opened in either at any time and nothing is
moved. Lead Mail Settings › New CRM (:data:`MODE`) decides for the store: Off (``/conversations`` sends
everyone to ``/crm``, at once, with no release), On request (people start on the old one and may switch) or On
by default (they start on the new one and may switch back). What a person switched to is their own
(:func:`prefs`), with their other choices on those pages.

Links the POS makes to a CRM record (assignment notice, daily reply list, gun holds) go through one address,
``/open-crm/...`` (:func:`link`, ``www/open_crm.py``), which opens the record in the CRM the reader uses when
they click, not the one they used when the link was made.
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote, unquote

import frappe
from frappe import _

from ffl_core.crm import installed
from ffl_core.utils import single_raw

SETTINGS = "Lead Mail Settings"
MODE = "crm_version"
OFF, ON_REQUEST, BY_DEFAULT = "Off", "On request", "On by default"
OLD_HOME, HOME, OPEN = "/crm", "/conversations", "/open-crm"
PREFS = "ffl_crm_prefs"   # a user default: JSON
CHOICES = {
	"version": ("old", "new"),
	"start": ("/inbox", "/mine"),
	"order": ("newest", "oldest"),
	"theme": ("light", "dark"),
}
DEFAULTS = {"start": "/inbox", "order": "newest", "theme": "light"}
# The new CRM in the old one's user menu (FCRM Settings › Dropdown Items).
MENU_ITEM = "ffl_new_crm"
_RECORD = re.compile(r"^/crm/(deals|leads)/([^/?#]+)")


def mode() -> str:
	"""Lead Mail Settings › New CRM; On request on a site that never saved it."""
	value = single_raw(SETTINGS, MODE)
	return value if value in (OFF, BY_DEFAULT) else ON_REQUEST


def prefs(user: str | None = None) -> dict:
	"""*user*'s own choices, each with its default: ``version`` (old / new), ``start``, ``order`` of mails, ``theme``."""
	user = user or frappe.session.user
	try:
		kept = json.loads(frappe.db.get_default(PREFS, user) or "{}")
	except ValueError:
		kept = {}
	kept = {k: v for k, v in kept.items() if v in CHOICES.get(k, ())} if isinstance(kept, dict) else {}
	return {"version": "new" if mode() == BY_DEFAULT else "old", **DEFAULTS, **kept}


def save_prefs(values: dict) -> dict:
	"""Change some of the session user's choices; the others stay. Returns :func:`prefs`."""
	user = frappe.session.user
	for key, value in values.items():
		if key not in CHOICES or value not in CHOICES[key]:
			frappe.throw(_("{0} cannot be {1}.").format(key, value))
	try:
		kept = json.loads(frappe.db.get_default(PREFS, user) or "{}")
	except ValueError:
		kept = {}
	frappe.db.set_default(PREFS, json.dumps({**kept, **values}), user)
	frappe.clear_cache(user=user)
	return prefs(user)


def uses_new(user: str | None = None) -> bool:
	return mode() != OFF and prefs(user)["version"] == "new"


def link(path: str | None) -> str | None:
	"""*path*, a page of the old CRM, as the address that opens it in the reader's CRM. The store has the new
	one off: *path* itself."""
	if not path or not path.startswith(OLD_HOME + "/") or mode() == OFF:
		return path
	return OPEN + path[len(OLD_HOME):]


def new_path(old: str) -> str | None:
	"""The new CRM's page for a page of the old one; None when it has none (the task list, contacts)."""
	if old.rstrip("/") == OLD_HOME:
		return HOME
	found = _RECORD.match(old)
	if not found:
		return None
	kind, name = found.groups()
	return f"{HOME}/{'c' if kind == 'deals' else 'mail'}/{quote(unquote(name), safe='')}"


def destination(app_path: str) -> str:
	"""Where ``/open-crm/<app_path>`` goes for the session user. The browser keeps the ``#emails``."""
	old = "/".join([OLD_HOME, *(quote(unquote(p), safe="") for p in (app_path or "").split("/") if p)])
	return (uses_new() and new_path(old)) or old


def ensure_menu_item() -> bool:
	"""New CRM in the old CRM's user menu, hidden while the store has it off. Migrate and the settings' save.
	Returns whether it changed."""
	if not installed() or not frappe.db.exists("DocType", "CRM Dropdown Item"):
		return False
	hidden = int(mode() == OFF)
	settings = frappe.get_doc("FCRM Settings")
	row = next((r for r in settings.dropdown_items if r.name1 == MENU_ITEM), None)
	if row and (row.hidden or 0) == hidden:
		return False
	if row:
		row.hidden = hidden
	else:
		settings.append("dropdown_items", {"name1": MENU_ITEM, "label": "New CRM", "type": "Route",
			"route": f"{HOME}?switch=1", "open_in_new_window": 0, "hidden": hidden, "icon": "sparkles"})
		settings.dropdown_items.insert(0, settings.dropdown_items.pop())
		for i, item in enumerate(settings.dropdown_items, 1):
			item.idx = i
	settings.save(ignore_permissions=True)   # CRM's menu, written by migrate or the settings' save
	return True
