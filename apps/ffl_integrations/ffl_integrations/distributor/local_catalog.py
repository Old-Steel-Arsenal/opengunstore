"""The core's side of the local distributor catalog.

A store reads its distributors' catalogs from a Data Service or, with Data Service
Settings › Catalog source = Local, from its own tables. Those tables, the feeds that
fill them and their schedule are an extension (``osa_local_catalog``), registered under
``gunshop_local_catalog``. Core code that needs one of them asks here. A Local site
without the extension, or with it switched off, has no catalog
(``data_service.capability``), and ``status()`` says what to install.
Contract: docs/extensions/hooks.md.
"""
from __future__ import annotations

import frappe

HOOK = "gunshop_local_catalog"
SETTINGS = "Data Service Settings"
SOURCE_LOCAL = "Local"


def is_local(strict: bool = False) -> bool | None:
	"""Is the site set to read its catalog from its own tables? Read per request
	(``get_single_value`` caches it until the next commit).

	``strict`` (the capability model): None when the setting cannot be read, so a
	database hiccup is "unknown", never a confirmed answer. A site migrated before
	the field existed is not Local either way."""
	if strict:
		try:
			if not frappe.get_meta(SETTINGS).has_field("catalog_source"):
				return False
			return frappe.db.get_single_value(SETTINGS, "catalog_source") == SOURCE_LOCAL
		except Exception:  # noqa: BLE001 — unread, not "not Local"
			return None
	try:
		return frappe.db.get_single_value(SETTINGS, "catalog_source") == SOURCE_LOCAL
	except Exception:  # noqa: BLE001 — a site migrated before the field existed
		return False


def provider():
	"""The local catalog itself; None when its extension is missing, switched off or fails to
	load (logged at most once an hour: every catalog read and desk boot asks)."""
	for path in frappe.get_hooks(HOOK):
		try:
			answer = frappe.get_attr(path)()
		except Exception:  # noqa: BLE001 — a broken extension must not take the settings pages down
			_warn(path)
			continue
		if answer is not None:
			return answer
	return None


def _warn(path: str) -> None:
	from ffl_integrations.notifications import safe_log_error

	key = f"{HOOK}_failed"
	if not frappe.cache().get_value(key):
		frappe.cache().set_value(key, 1, expires_in_sec=3600)
		safe_log_error(f"{HOOK} provider failed: {path}", frappe.get_traceback())


def missing_message() -> str:
	return frappe._("The local catalog needs the OSA Local Catalog extension. Install it or turn it on in Settings → Extensions.")


def _active():
	"""The provider of a Local site; None on any other."""
	return provider() if is_local() else None


def status() -> dict:
	"""For the Distributors page: ``{local, worker_running, warning}``. ``warning`` is the
	line to show, empty when there is nothing to say."""
	if not is_local():
		return {"local": False, "worker_running": None, "warning": ""}
	p = provider()
	return p.status() if p else {"local": True, "worker_running": False, "warning": missing_message()}


def lane_health(house: str) -> dict | None:
	"""A house's feeds and offer counts, for the Distributors page; None when not Local."""
	p = _active()
	return p.lane_health(house) if p else None


def feed_checks(house: str) -> list:
	"""Test Connection's rows for the house's catalog feed: none unless Local."""
	p = _active()
	return p.feed_checks(house) if p else []


def credentials_saved(house: str) -> None:
	"""A distributor's login was saved: a feed held back by a refused login may try again."""
	p = provider()
	if p:
		p.credentials_saved(house)
