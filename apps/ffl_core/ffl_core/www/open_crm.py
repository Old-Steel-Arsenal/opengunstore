"""/open-crm/<page> — a CRM record in the CRM the reader uses (``ffl_core.crm.version``): ``/crm/<page>`` or its
page under ``/conversations``. Someone signed out signs in first and comes back."""
from __future__ import annotations

from urllib.parse import quote

import frappe

from ffl_core.crm import version

no_cache = 1
sitemap = 0


def get_context(context):
	path = frappe.form_dict.get("app_path") or ""
	redirect = frappe.Redirect()
	redirect.http_status_code = 302   # the default 301 is kept by the browser: the choice may change
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=" + quote(f"{version.OPEN}/{path}", safe="")
	else:
		frappe.local.flags.redirect_location = version.destination(path)
	raise redirect
