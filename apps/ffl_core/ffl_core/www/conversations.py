"""/conversations — the store's own CRM pages, on Frappe CRM's records (source: ``apps/ffl_core/crm_ui``, a Vue
app Vite builds into ``public/crm_ui``). ``/crm`` stays as it is; ``ffl_core.crm.version`` says who works where.

The page is a shell: who is signed in, their choices and the build's files. Everything it shows comes from
``ffl_core.api.crm_app``, ``ffl_core.api.crm`` and CRM's own endpoints, each checking the caller's rights.
"""
from __future__ import annotations

import json
import os
from urllib.parse import quote

import frappe
from frappe import _

from ffl_core.crm import installed, version
from ffl_core.roles import CRM_ROLES

no_cache = 1
sitemap = 0
ENTRY = "src/main.js"


def get_context(context):
	redirect = frappe.Redirect()
	redirect.http_status_code = 302
	if frappe.session.user == "Guest":
		path = "/".join(p for p in (version.HOME, frappe.form_dict.get("app_path")) if p)
		frappe.local.flags.redirect_location = "/login?redirect-to=" + quote(path, safe="")
		raise redirect
	if not installed() or not set(frappe.get_roles()) & set(CRM_ROLES):
		frappe.throw(_("You do not have access to CRM."), frappe.PermissionError)
	if version.mode() == version.OFF:
		frappe.local.flags.redirect_location = version.OLD_HOME
		raise redirect
	from ffl_core.crm import conversations

	# First, on a fresh read: the session's first token is saved with the session, and another page of the same
	# person loading at that moment would fail this one ("Record has changed since last read").
	frappe.db.rollback()
	csrf_token = frappe.sessions.get_csrf_token()
	frappe.db.commit()   # a GET is not committed: the token has to be kept
	context.no_header = 1
	context.no_breadcrumbs = 1
	context.title = conversations.store_name()
	context.theme = version.prefs()["theme"]
	# In a script tag: "</script>" in a name must not end it.
	context.boot = json.dumps({**conversations.boot(), "csrf_token": csrf_token},
		default=str).replace("<", "\\u003c")
	context.js, context.css = _build()
	return context


def _build() -> tuple[str, list[str]]:
	"""The build's script and style sheets, by their hashed names (Vite's manifest)."""
	path = frappe.get_app_path("ffl_core", "public", "crm_ui", ".vite", "manifest.json")
	if not os.path.exists(path):
		frappe.throw(_("The CRM pages are not built on this server. Use the old CRM at /crm."), title=_("Not built"))
	with open(path) as f:
		entry = json.load(f)[ENTRY]
	base = "/assets/ffl_core/crm_ui/"
	return base + entry["file"], [base + css for css in entry.get("css", [])]
