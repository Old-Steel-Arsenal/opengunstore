"""Workflow skills for the remote MCP connector, collected from every app that ships them.

An app (core or an extension) puts Agent Skills in ``<app>/connector_skills/<name>/SKILL.md``;
the connector serves them over the MCP skills extension (io.modelcontextprotocol/skills), so
a store's AI learns an extension's workflows where the extension is installed and switched
on, with no connector release.

Frappe's own MCP already reads skills this way (``frappe.mcp.skills``: frontmatter, size
limits, symlink-safe reads, ``skill://<app>/<path>`` URIs with a SHA-256 per file). We reuse
that catalog and point it at a separate folder: ``<app>/skills/`` is synced into Frappe's
built-in agent (Flow), whose tools are not the connector's, so each set names only tools its
own agent has.
"""
from __future__ import annotations

from pathlib import Path

import frappe
from frappe import _
from frappe.mcp.protocol import McpError
from frappe.mcp.skill_files import SkillFiles
from frappe.mcp.skills import SkillCatalog

from ffl_core.extensions import is_enabled

FOLDER = "connector_skills"
CORE_APPS = ("ffl_core", "ffl_integrations", "ffl_woo_sync")


def catalog() -> SkillCatalog:
	"""The core apps and every extension switched on in this store; framework apps
	(frappe, erpnext, ...) ship no connector skills and are left out."""
	cat = SkillCatalog()
	cat.apps = {
		app: SkillFiles(Path(frappe.get_app_source_path(app, FOLDER)))
		for app in cat.apps
		if app in CORE_APPS or is_enabled(app)
	}
	return cat


def _gate() -> None:
	"""Store staff (desk users) only: the connector signs staff in, and a website
	customer has no use for the store's workflows."""
	if frappe.get_cached_value("User", frappe.session.user, "user_type") != "System User":
		frappe.throw(_("Only store staff can read connector skills."), frappe.PermissionError)


def _answer(call):
	try:
		return call()
	except McpError as e:
		frappe.throw(str(e), frappe.DoesNotExistError)


@frappe.whitelist(methods=["GET"])
def list_skills(cursor: str | None = None):
	"""One page of the connector skills this store serves, each with its file manifest.

	Args:
	    cursor: The ``nextCursor`` of the previous page; omit for the first.

	Returns:
	    dict: ``{"skills": [{"uri", "frontmatter", "resources": [{"uri", "digest", "size"}]}],
	    "ttlMs", "cacheScope"}``, plus ``nextCursor`` when more remain.
	"""
	_gate()
	return _answer(lambda: catalog().list_skills(cursor))


@frappe.whitelist(methods=["GET"])
def get_skill(uri: str):
	"""One skill's frontmatter and file manifest.

	Args:
	    uri: The skill's ``skill://<app>/<name>/SKILL.md``.

	Returns:
	    dict: ``{"skill": {"uri", "frontmatter", "resources"}, "ttlMs", "cacheScope"}``.
	"""
	_gate()
	return _answer(lambda: catalog().get_skill(uri))


@frappe.whitelist(methods=["GET"])
def read_skill_file(uri: str):
	"""One file of a skill.

	Args:
	    uri: A ``skill://<app>/<path>`` from a skill's manifest.

	Returns:
	    dict: ``{"contents": [{"uri", "mimeType", "text" | "blob"}], "ttlMs", "cacheScope"}``.
	"""
	_gate()
	return _answer(lambda: catalog().read_resource(uri))
