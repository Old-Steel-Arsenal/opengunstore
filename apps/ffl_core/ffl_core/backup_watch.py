"""Tells the managers when the server's database backups stop.

The server runs ``bench backup`` on a timer (deploy/prod: every 6 hours). A run that fails tells nobody,
and it has deleted the dumps older than a day before it fails, so a full disk ends with none at all.
"""
from __future__ import annotations

import os
import time
from glob import glob

import frappe
from frappe import _

TITLE = "No recent database backup"
MAX_AGE_HOURS = 26          # a store may dump once a day instead of every 6 hours


def alert_if_stale() -> bool:
	"""Scheduler entry (daily): an alert when the newest database dump in the site's backup folder is over
	``MAX_AGE_HOURS`` old, or there is none. Returns True when it raised one."""
	from frappe.utils import add_to_date, now_datetime
	from frappe.utils.backups import get_backup_path

	from ffl_core.alerts import alert_once

	# A dev or CI bench has no backup job; a site made today may have had no run yet.
	if frappe.conf.developer_mode or frappe.db.get_value("User", "Administrator", "creation") > add_to_date(now_datetime(), days=-1):
		return False
	folder = get_backup_path()
	newest = max((os.path.getmtime(path) for path in glob(os.path.join(folder, "*-database*.sql.gz"))), default=0)
	hours = int((time.time() - newest) // 3600)
	if newest and hours < MAX_AGE_HOURS:
		return False
	state = _("The newest database backup is {0} hours old.").format(hours) if newest else _("The server holds no database backup.")
	return alert_once("FFL Settings", "FFL Settings", title=TITLE,
		message=f"{state}\n{os.path.abspath(folder)}\nSee the log of the backup container: ./deploy/prod/up.sh logs cron",
		description=state + " " + _("Ask whoever runs the server to check the free disk space and the backup job."),
		dedupe_on_title=True, since=add_to_date(now_datetime(), hours=-20))
