"""Extension auto-update: the store's Auto-update switch on the Extensions page
(FFL Settings.extension_auto_update, off by default).

On, ``tick`` runs every hour (hooks scheduler ``hourly_long``):

1. ``settle``: the auto-update it started earlier has finished — the row is no
   longer busy, no restart request or staging job is left for it — so the
   System Managers hear how it went (``notify_staff`` for an update that went
   in, ``alert_once`` — Error Log + a ToDo — for one that did not).
2. Nothing else starts while anything holds the extension pipeline
   (sideload.pipeline_busy): one install / upgrade / uninstall at a time.
3. It asks the update service what is newer (updates.check) and starts ONE
   upgrade, the way the page's Update button does (api.extensions
   fetch_offered_update → stage_inspected): the first installed extension
   whose newer version this POS can run and which has not already failed an
   auto-update at that version. The package's new permissions are accepted by
   the switch; the notice lists them, high-risk ones marked. The install record
   (extensions.json ``installed_by``, the row's Installed line) says ``BY``.

Each row's ``auto_update`` field (JSON) is the last auto-update of that
extension: {"state": "running" | "done" | "failed", "from", "to", "sha256",
"permissions_added", "high_risk", "message", "at"}. A ``failed`` version is
never tried again by itself; a newer version, or the Update button, moves on.

Off, the tick only settles what it started while it was on: no update-service
call (the daily updates.check is unchanged) and nothing installed.
"""
from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, escape_html, now_datetime

from ffl_core.extensions import DOCTYPE, updates
from ffl_core.utils import commit

SETTING = ("FFL Settings", "extension_auto_update")
BY = "auto-update"                       # who the install record names for what this module stages
FIELD = "auto_update"                    # POS Extension: the last auto-update of that extension (JSON)
NOTIFY_ROLES = ("System Manager",)       # the role that can act on it (the Extensions page's)


def enabled() -> bool:
	return bool(cint(frappe.db.get_single_value(*SETTING)))


def tick() -> str | None:
	"""Scheduler entry (hourly, long queue). Returns the extension it started, if any."""
	from ffl_core.extensions.registry import reset_stale_jobs
	from ffl_core.extensions.sideload import pipeline_busy

	on = enabled()
	if on:
		reset_stale_jobs()               # what Refresh does: a stage the store never restarted for turns Failed, settled next
	settle()
	if not on or pipeline_busy():
		return None
	checked = updates.check()
	if not checked.get("checked"):
		return None                       # no update service here, or it did not answer: the last offers may be stale
	return start_next()


# --------------------------------------------------------------------------- record
def record(app: str) -> dict:
	try:
		rec = json.loads(frappe.db.get_value(DOCTYPE, app, FIELD) or "{}")
	except ValueError:
		rec = {}
	return rec if isinstance(rec, dict) else {}


def _write(app: str, rec: dict) -> None:
	frappe.db.set_value(DOCTYPE, app, FIELD, json.dumps(rec, indent=1), update_modified=False)
	commit()


# --------------------------------------------------------------------------- start
def candidates() -> list[dict]:
	"""Installed extensions with a newer version this POS can run that has not failed an auto-update — page order."""
	from ffl_core.api.extensions import _rows
	from ffl_core.extensions.jobs import BUSY_STATES

	out = []
	for row in _rows():
		offer = row.get("update")
		if not (row.get("installed_on_site") and offer and offer.get("compatible")) or row.get("job_state") in BUSY_STATES:
			continue
		rec = record(row["name"])
		if rec.get("state") == "running" or (rec.get("state") == "failed" and updates.same_version(rec.get("to"), offer["version"])):
			continue
		out.append(row)
	return out


def start_next() -> str | None:
	"""Start the first candidate's upgrade (one per tick). Returns its id, or None."""
	# lazy: one upgrade per hourly tick, its outcome told on the next; upgrade: settle from finish_upgrade and start the next there
	rows = candidates()
	if not rows:
		return None
	start(rows[0])
	return rows[0]["name"]


def start(row: dict) -> bool:
	"""Download, check and stage ``row``'s offered version as the Update button would, new
	permissions accepted. False (and the managers told) when it could not start."""
	from ffl_core.api import extensions as api
	from ffl_core.extensions.jobs import describe_error

	app = row["name"]
	rec = {"state": "running", "from": row.get("version") or "", "to": row["update"]["version"],
		"at": str(now_datetime())[:19]}
	try:
		report = api.fetch_offered_update(app)
		up = report.get("upgrade") or {}
		added = list(up.get("permissions_added") or [])
		rec.update({"from": up.get("from") or rec["from"], "to": report.get("version") or rec["to"],
			"sha256": report["sha256"], "permissions_added": added, "high_risk": api._high_risk(added)})
		_write(app, rec)                  # before the job is queued: settle must never see a stage it does not know of
		api.stage_inspected(report["sha256"], app, user=BY)
		return True
	except Exception as e:
		# Nothing to roll back: fetching and checking write files only, and the check's latest_* must stay.
		reason = describe_error(e)
		frappe.local.message_log = []     # frappe.throw's dialog text: nobody to show it to
		_fail(app, row.get("title") or app, rec, reason)
		return False


# --------------------------------------------------------------------------- settle
def _in_flight(app: str, job_state: str | None) -> bool:
	"""Is the upgrade this module started for ``app`` still going? (Busy row, its restart request, its staging job.)"""
	from frappe.utils.background_jobs import is_job_enqueued

	from ffl_core.api.extensions import stage_job_id
	from ffl_core.extensions.jobs import BUSY_STATES
	from ffl_core.extensions.sideload import pending_request

	if job_state in BUSY_STATES or (pending_request() or {}).get("app") == app:
		return True
	try:
		return is_job_enqueued(stage_job_id(app))
	except Exception:
		return True                       # cannot tell: wait, never report an outcome that may not be one


def settle() -> list[str]:
	"""Record and announce every auto-update that has finished since the last tick. Returns their ids."""
	from ffl_core.extensions.sideload import failure_for

	done = []
	for row in frappe.get_all(DOCTYPE, filters={FIELD: ["is", "set"]},
			fields=["name", "title", "version", "job_state", "job_message", FIELD]):
		try:
			rec = json.loads(row.get(FIELD) or "{}")
		except ValueError:
			continue
		if not isinstance(rec, dict) or rec.get("state") != "running" or _in_flight(row.name, row.job_state):
			continue
		title = row.title or row.name
		if row.job_state != "Failed" and updates.same_version(row.version, rec.get("to")):
			rec["state"] = "done"
			_write(row.name, rec)
			_notify_done(row.name, title, rec)
		else:
			# Refused before it claimed the row (busy, an unfinished earlier upgrade): the reason is
			# next to the upload; otherwise the row's Failed message says it.
			try:
				refused = failure_for(rec.get("sha256") or "") if rec.get("sha256") else None
			except Exception:
				refused = None
			reason = (refused or {}).get("message") or (row.job_message if row.job_state == "Failed" else "") \
				or _("The upgrade did not finish.")
			_fail(row.name, title, rec, reason)
		done.append(row.name)
	return done


# --------------------------------------------------------------------------- notices
def _permissions_text(rec: dict) -> str:
	added = rec.get("permissions_added") or []
	if not added:
		return _("No new permissions.")
	high = set(rec.get("high_risk") or [])
	return _("New permissions: {0}.").format(", ".join(_("{0} (high risk)").format(p) if p in high else p for p in added))


def done_text(title: str, rec: dict) -> str:
	return _("Auto-update: {0} was updated from {1} to {2}. {3}").format(
		title, rec.get("from") or "?", rec.get("to") or "?",
		_permissions_text(rec))


def failed_text(title: str, rec: dict) -> str:
	text = _("Auto-update: {0} could not be updated from {1} to {2}: {3}").format(title, rec.get("from") or "?",
		rec.get("to") or "?", (rec.get("message") or "").rstrip("."))
	perms = f" {_permissions_text(rec)}" if "sha256" in rec else ""      # known only once the package was read
	return f"{text}.{perms} " + _("It will not try {0} again by itself. Update it on the Extensions page once the "
		"cause is fixed, or wait for a newer version.").format(rec.get("to") or "?")


def _notify_done(app: str, title: str, rec: dict) -> None:
	from ffl_core.alerts import notify_staff

	notify_staff(DOCTYPE, app, done_text(title, rec), NOTIFY_ROLES)


def _fail(app: str, title: str, rec: dict, reason: str) -> None:
	from ffl_core.alerts import alert_assignees, alert_once

	rec.update({"state": "failed", "message": " ".join(str(reason or "").split())[:500]})
	_write(app, rec)
	text = failed_text(title, rec)
	alert_once(DOCTYPE, app, title=f"Extension auto-update failed: {app} {rec.get('from') or '?'} → {rec.get('to') or '?'}"[:140],
		message=text, description=escape_html(text), assignees=alert_assignees(NOTIFY_ROLES), dedupe_on_title=True)
