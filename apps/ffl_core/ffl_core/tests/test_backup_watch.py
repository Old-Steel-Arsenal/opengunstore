"""ffl_core.backup_watch — the managers hear when the server's database backups stop."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from ffl_core import backup_watch


class TestBackupWatch(FrappeTestCase):
	def setUp(self):
		self.dir = tempfile.mkdtemp()
		self.addCleanup(shutil.rmtree, self.dir)
		# a store's site: no developer mode, frappe's own backup folder setting, created long ago
		p = patch.dict(frappe.local.conf, {"backup_path": self.dir, "developer_mode": 0})
		p.start()
		self.addCleanup(p.stop)
		frappe.db.set_value("User", "Administrator", "creation", add_to_date(now_datetime(), days=-30))
		frappe.db.delete("Error Log", {"method": backup_watch.TITLE})
		frappe.db.delete("ToDo", {"reference_type": "FFL Settings"})
		self.manager = self._manager()

	def _manager(self):
		user = frappe.get_doc({"doctype": "User", "email": f"backup-{frappe.generate_hash(length=8)}@example.com",
			"first_name": "Backup", "send_welcome_email": 0, "roles": [{"role": "System Manager"}]}).insert(ignore_permissions=True)
		frappe.db.set_single_value("FFL Settings", "alert_assignees", user.name)
		return user.name

	def _dump(self, name, hours_old):
		path = os.path.join(self.dir, name)
		with open(path, "w") as f:
			f.write("dump")
		then = time.time() - hours_old * 3600
		os.utime(path, (then, then))

	def _todos(self):
		return frappe.get_all("ToDo", filters={"reference_type": "FFL Settings", "allocated_to": self.manager,
			"status": "Open"}, pluck="description")

	def test_an_empty_backup_folder_is_told(self):
		self.assertTrue(backup_watch.alert_if_stale())
		self.assertEqual(self._todos(), ["The server holds no database backup. Ask whoever runs the server to check the free disk space and the backup job."])
		self.assertTrue(frappe.db.exists("Error Log", {"method": backup_watch.TITLE}))

	def test_a_missing_backup_folder_is_told(self):
		with patch.dict(frappe.local.conf, {"backup_path": self.dir + "/gone"}):
			self.assertTrue(backup_watch.alert_if_stale())

	def test_the_newest_dump_is_too_old(self):
		self._dump("20260101_000000-pos-database.sql.gz", 60)
		self._dump("20260102_000000-pos-database.sql.gz", 31.5)
		self._dump("20260103_000000-pos-files.tar", 1)                   # not a database
		self.assertTrue(backup_watch.alert_if_stale())
		self.assertIn("is 31 hours old", self._todos()[0])

	def test_a_recent_dump_is_fine(self):
		# a store that dumps once a day; the encrypted name counts too
		for name in ("20260101_000000-pos-database.sql.gz", "20260101_000000-pos-database-enc.sql.gz"):
			with self.subTest(name):
				self._dump(name, 25)
				self.assertFalse(backup_watch.alert_if_stale())
				os.remove(os.path.join(self.dir, name))
		self.assertEqual(self._todos(), [])

	def test_one_alert_a_day_and_an_unrelated_todo_does_not_swallow_it(self):
		frappe.get_doc({"doctype": "ToDo", "description": "Something else", "reference_type": "FFL Settings",
			"reference_name": "FFL Settings", "allocated_to": "Administrator"}).insert(ignore_permissions=True)
		self.assertTrue(backup_watch.alert_if_stale())
		self.assertFalse(backup_watch.alert_if_stale())
		self.assertEqual(len(self._todos()), 1)

	def test_a_bench_without_the_backup_job_stays_quiet(self):
		with patch.dict(frappe.local.conf, {"developer_mode": 1}):
			self.assertFalse(backup_watch.alert_if_stale())
		frappe.db.set_value("User", "Administrator", "creation", add_to_date(now_datetime(), hours=-5))
		self.assertFalse(backup_watch.alert_if_stale(), "a site made today has had no backup yet")

	def test_it_runs_daily(self):
		self.assertIn("ffl_core.backup_watch.alert_if_stale", frappe.get_hooks("scheduler_events", app_name="ffl_core")["daily"])
