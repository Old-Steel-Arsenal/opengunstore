"""Who may sign in to a connector client a user's MCP client registered by itself (Frappe's dynamic client
registration, ``frappe.integrations.oauth2.register_client``)."""
from __future__ import annotations

import frappe
from frappe.permissions import SYSTEM_USER_ROLE

from ffl_core.ffl_core.doctype.mcp_settings.mcp_settings import WEB_ROLES


def allow_website_roles(doc, method=None):
	"""doc_events OAuth Client before_insert: a connector client (dynamic registration,
	owner Guest) may also be used by a user whose only POS roles are the website
	connector ones. Those roles have no Desk access, and Frappe lets a client with no
	allowed roles serve Desk users only ("Desk User"), so such a user could never
	sign in to the website connector. Desk users keep exactly the access they had;
	what each surface lets a user do is still decided per call (api/connector.py)."""
	if doc.owner != "Guest" or doc.get("allowed_roles"):
		return
	for role in (SYSTEM_USER_ROLE, *(r for r in WEB_ROLES if r != "System Manager")):
		# A role not made yet (new code before its migrate) is left out, never a failed registration.
		if frappe.db.exists("Role", role):
			doc.append("allowed_roles", {"role": role})
