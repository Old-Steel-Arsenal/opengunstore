"""Extension Auto-update (extensions/auto_update.py): the store's switch, the hourly tick that settles the
last auto-update and starts the next one through the Update button's path, and the notices — on
test_extension_sideload's scratch bench with the real upload pipeline, a fake update source."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from unittest.mock import patch

import frappe

from ffl_core import alerts
from ffl_core.api import extensions as api
from ffl_core.extensions import DOCTYPE, auto_update, sideload, updates
from ffl_core.tests.test_extension_sideload import APP, _renamed_zip
from ffl_core.tests.test_extension_upgrade import Installed

STAGE = "ffl_core.extensions.sideload.stage_upgrade"
ALERT_ONCE = alerts.alert_once                 # the real one: setUp replaces it with a capture


class Source:
	"""The update service: the newest of ``packages`` for APP, counting how often it is asked."""

	def __init__(self, packages: dict[str, bytes], requires_core: str = ""):
		self.packages, self.requires_core, self.asked, self.fetched = packages, requires_core, 0, []

	def latest(self):
		self.asked += 1
		v = max(self.packages, key=lambda x: tuple(int(n) for n in x.split(".")))
		return {APP: {"version": v, "sha256": hashlib.sha256(self.packages[v]).hexdigest(), "size": len(self.packages[v]),
			"requires_core": self.requires_core}}

	def fetch(self, ext_id, version):
		self.fetched.append((ext_id, version))
		return self.packages[version]


class AutoUpdate(Installed):
	def setUp(self):
		super().setUp()
		# Installed on this site, as the row says it (registry.installed_apps stays the real site's: with the
		# scratch id in it, the registry would look for its manifest in an import that does not exist).
		frappe.db.set_value(DOCTYPE, APP, "installed_on_site", 1, update_modified=False)
		p = patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False)       # no worker in tests
		p.start()
		self.addCleanup(p.stop)
		self.done, self.failed = [], []
		p = patch.object(alerts, "notify_staff", side_effect=lambda doctype, name, subject, roles, match=None:
			self.done.append((doctype, name, subject, tuple(roles))))
		p.start()
		self.addCleanup(p.stop)
		p = patch.object(alerts, "alert_once", side_effect=lambda *a, **kw: self.failed.append((a, kw)) or True)
		p.start()
		self.addCleanup(p.stop)
		self.switch(1)

	# --- helpers ----------------------------------------------------------
	def switch(self, on: int) -> None:
		frappe.db.set_single_value(*auto_update.SETTING, on)

	def package(self, version: str, *, permissions: list[str] | None = None) -> bytes:
		"""ext_uptest at ``version``; ``permissions`` replaces its manifest's list."""
		tag = "-".join(permissions or [])
		arc = self.tmp / f"auto-{version}-{hashlib.sha1(tag.encode()).hexdigest()[:8]}" / f"{APP}.zip"
		if not arc.exists():
			_renamed_zip(arc.parent, version=version)
			if permissions is not None:
				hooks = f"{APP}/hooks.py"
				with zipfile.ZipFile(arc) as z:
					files = {n: z.read(n) for n in z.namelist()}
				text, n = re.subn(r'"permissions":\s*\[[^\]]*\]', f'"permissions": {json.dumps(permissions)}', files[hooks].decode())
				assert n == 1, "no permissions list in the manifest"
				files[hooks] = text.encode()
				with zipfile.ZipFile(arc, "w") as z:
					for name, data in files.items():
						z.writestr(name, data)
		return arc.read_bytes()

	def tick(self, source):
		with patch.object(updates, "source", return_value=source), patch.object(frappe, "enqueue") as enqueue:
			started = auto_update.tick()
		return started, enqueue

	def staged(self, enqueue):
		"""The staging jobs the tick queued, as (method, kwargs)."""
		return [(c.args[0], c.kwargs) for c in enqueue.call_args_list if c.args and c.args[0] == STAGE]

	def run_upgrade(self, job: dict, version: str, *, ok: bool = True) -> None:
		"""The queued stage job, the agent's restart, the migrate and its outcome."""
		sideload.stage_upgrade(job["sha256"], job["app_id"], job["user"])
		sideload.begin_upgrade(APP)
		self.migrate(version, completes=ok)
		sideload.finish_upgrade(APP, 1 if ok else 0, "" if ok else "migrate broke")

	# --- the switch -------------------------------------------------------
	def test_off_asks_nothing_and_installs_nothing(self):
		self.switch(0)
		src = Source({"0.2.0": self.package("0.2.0")})
		started, enqueue = self.tick(src)
		self.assertIsNone(started)
		self.assertEqual((src.asked, src.fetched, self.staged(enqueue)), (0, [], []))
		self.assertEqual(auto_update.record(APP), {})

	def test_the_switch_is_on_the_page_and_system_manager_only(self):
		self.switch(0)
		self.assertFalse(api.list_extensions()["auto_update"])
		self.assertEqual(api.set_auto_update(1), {"auto_update": True})
		self.assertTrue(api.list_extensions()["auto_update"])
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		for call in (lambda: api.set_auto_update(0), lambda: api.fetch_update(APP), lambda: api.install_upload("ab" * 32, APP)):
			with self.assertRaises(frappe.PermissionError):
				call()
		frappe.set_user("Administrator")
		self.assertTrue(auto_update.enabled(), "a refused call changed nothing")

	# --- starting ---------------------------------------------------------
	def test_a_compatible_newer_version_is_upgraded_and_the_managers_told(self):
		src = Source({"0.2.0": self.package("0.2.0")})
		started, enqueue = self.tick(src)
		self.assertEqual(started, APP)
		[(_m, job)] = self.staged(enqueue)
		self.assertEqual((job["app_id"], job["user"], job["job_id"]), (APP, auto_update.BY, api.stage_job_id(APP)))
		rec = auto_update.record(APP)
		self.assertEqual((rec["state"], rec["from"], rec["to"], rec["sha256"]), ("running", "0.1.0", "0.2.0", job["sha256"]))
		self.assertEqual(self.done, [], "no notice before it is done")

		self.run_upgrade(job, "0.2.0")
		row = frappe.db.get_value(DOCTYPE, APP, ["version", "job_state", "installed_by"], as_dict=True)
		self.assertEqual((row.version, row.job_state, row.installed_by), ("0.2.0", "Idle", auto_update.BY))
		self.assertEqual(self.entry()["installed_by"], auto_update.BY)

		with patch.object(updates, "source", return_value=src):
			self.assertEqual(auto_update.settle(), [APP])
		self.assertEqual(auto_update.record(APP)["state"], "done")
		[(doctype, name, subject, roles)] = self.done
		self.assertEqual((doctype, name, roles), (DOCTYPE, APP, ("System Manager",)))
		self.assertEqual(subject, "Auto-update: Ext Uptest was updated from 0.1.0 to 0.2.0. No new permissions.")
		self.assertEqual(auto_update.settle(), [], "told once")

	def test_new_permissions_are_accepted_and_listed_high_risk_marked(self):
		src = Source({"0.2.0": self.package("0.2.0", permissions=["doc_events:Customer", "pos_ui", "network:api.example.com"])})
		_started, enqueue = self.tick(src)
		[(_m, job)] = self.staged(enqueue)
		rec = auto_update.record(APP)
		self.assertEqual((rec["permissions_added"], rec["high_risk"]), (["network:api.example.com"], ["network:api.example.com"]))
		self.run_upgrade(job, "0.2.0")
		auto_update.settle()
		self.assertIn("New permissions: network:api.example.com (high risk).", self.done[0][2])
		self.assertIn("network:api.example.com", json.loads(frappe.db.get_value(DOCTYPE, APP, "permissions")))

	def test_a_version_this_pos_cannot_run_is_never_installed(self):
		src = Source({"0.2.0": self.package("0.2.0")}, requires_core=">=99,<100")
		started, enqueue = self.tick(src)
		self.assertIsNone(started)
		self.assertEqual((src.asked, src.fetched, self.staged(enqueue)), (1, [], []))
		self.assertEqual(auto_update.record(APP), {})

	def test_a_package_whose_own_requires_core_this_pos_cannot_meet_is_not_staged(self):
		src = Source({"0.2.0": self.package("0.2.0")})                    # announced as fine for this core
		# the offer has no requires_core; the package's own manifest has one, and this core is said not to meet it
		with patch.object(api, "check_compat", side_effect=lambda rc, *a: (False, "needs core >=99") if rc else (True, "")):
			_started, enqueue = self.tick(src)
		self.assertEqual(self.staged(enqueue), [])
		self.assertEqual(auto_update.record(APP)["state"], "failed")

	def test_a_busy_store_is_skipped_this_round(self):
		src = Source({"0.2.0": self.package("0.2.0")})
		sideload.request_restart("install", "ext_other", "Administrator")     # another extension waits for its restart
		started, enqueue = self.tick(src)
		self.assertIsNone(started)
		self.assertEqual((src.asked, self.staged(enqueue)), (0, []))
		sideload._withdraw_request("ext_other")
		started, enqueue = self.tick(src)
		self.assertEqual((started, len(self.staged(enqueue))), (APP, 1), "the next round takes it")

	def test_one_upgrade_at_a_time(self):
		src = Source({"0.2.0": self.package("0.2.0")})
		_started, enqueue = self.tick(src)
		[(_m, job)] = self.staged(enqueue)
		sideload.stage_upgrade(job["sha256"], job["app_id"], job["user"])     # Staged: waiting for the agent
		self.assertEqual(self.tick(src)[0], None)
		self.assertEqual(auto_update.record(APP)["state"], "running", "still in flight: not settled")
		self.assertEqual(self.done + self.failed, [])

	# --- failures ---------------------------------------------------------
	def test_a_version_that_failed_is_not_tried_again_until_a_newer_one(self):
		src = Source({"0.2.0": self.package("0.2.0")})
		src.fetch = lambda ext_id, version: b"not what was announced"
		started, enqueue = self.tick(src)
		self.assertEqual((started, self.staged(enqueue)), (APP, []))
		rec = auto_update.record(APP)
		self.assertEqual((rec["state"], rec["to"]), ("failed", "0.2.0"))
		self.assertIn("not the package the update service announced", rec["message"])
		[(args, kw)] = self.failed
		self.assertEqual(args[:2], (DOCTYPE, APP))
		self.assertTrue(kw["dedupe_on_title"])
		self.assertIn("Auto-update: Ext Uptest could not be updated from 0.1.0 to 0.2.0", kw["message"])
		self.assertIn("It will not try 0.2.0 again", kw["message"])

		started, enqueue = self.tick(src)                                 # next hour: the same version is left alone
		self.assertEqual((started, self.staged(enqueue), len(self.failed)), (None, [], 1))

		newer = Source({"0.3.0": self.package("0.3.0")})
		started, enqueue = self.tick(newer)
		self.assertEqual((started, len(self.staged(enqueue))), (APP, 1), "a newer version is tried")

	def test_an_upgrade_that_fails_on_the_server_is_reported_with_its_reason_and_left_alone(self):
		src = Source({"0.2.0": self.package("0.2.0")})
		_started, enqueue = self.tick(src)
		[(_m, job)] = self.staged(enqueue)
		self.run_upgrade(job, "0.2.0", ok=False)
		self.assertEqual(frappe.db.get_value(DOCTYPE, APP, "job_state"), "Failed")
		started, enqueue = self.tick(src)
		self.assertEqual((started, self.staged(enqueue)), (None, []))
		rec = auto_update.record(APP)
		self.assertEqual(rec["state"], "failed")
		self.assertIn("migrate broke", rec["message"])
		[(_args, kw)] = self.failed
		self.assertIn("could not be updated from 0.1.0 to 0.2.0", kw["message"])
		self.assertIn("No new permissions.", kw["message"])

	def test_a_stage_refused_before_it_claimed_the_row_reports_the_refusal(self):
		"""stage_upgrade refused (the store busy meanwhile) leaves the row alone and says why next to the upload
		(sideload._remember_failure, what its refusal writes: the job itself rolls the test's uncommitted row back)."""
		src = Source({"0.2.0": self.package("0.2.0")})
		_started, enqueue = self.tick(src)
		[(_m, job)] = self.staged(enqueue)
		sideload._remember_failure(job["sha256"], APP, "The store is busy: it is waiting to restart for ext_other (install).")
		self.assertEqual(auto_update.settle(), [APP])
		self.assertIn("waiting to restart for ext_other", auto_update.record(APP)["message"])
		self.assertIn("waiting to restart for ext_other", self.failed[0][1]["message"])

	def test_the_failure_notice_goes_through_the_real_alert(self):
		"""alert_once itself (setUp's capture put back): an Error Log titled per extension and version, raised once."""
		src = Source({"0.2.0": self.package("0.2.0")})
		src.fetch = lambda ext_id, version: b""
		title = f"Extension auto-update failed: {APP} 0.1.0 → 0.2.0"
		with patch.object(alerts, "alert_once", ALERT_ONCE):
			self.tick(src)
			self.assertEqual(frappe.db.count("Error Log", {"method": title}), 1)
			auto_update._fail(APP, "Ext Uptest", auto_update.record(APP), "again")      # a second report of the same failure
		self.assertEqual(frappe.db.count("Error Log", {"method": title}), 1, "deduplicated on the title")



class ManualPath(Installed):
	"""The Update button and an upload keep their own checks: the auto path adds none and removes none."""

	def test_an_upload_still_needs_its_typed_id(self):
		sha = self.upload_version("0.2.0")
		sideload.inspect(sha)
		with patch.object(frappe, "enqueue") as enqueue, self.assertRaises(frappe.ValidationError):
			api.install_upload(sha, "")
		enqueue.assert_not_called()

	def test_the_upload_records_who_clicked(self):
		sha = self.upload_version("0.2.0")
		sideload.inspect(sha)
		with patch.object(frappe, "enqueue") as enqueue:
			api.install_upload(sha, APP)
		self.assertEqual(enqueue.call_args.kwargs["user"], frappe.session.user)
