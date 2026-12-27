"""FastBound disposition DELETE — orphan-item verification.

FastBound's DELETE /Dispositions/{id} removes the disposition record but can
leave the item status=Disposed with a dangling dispositionId (observed in
prod 2026-07-07: DISP-2026-90001 stayed Disposed after a successful DELETE).
delete_disposition_from_fastbound must verify the item landed back in
inventory and undispose it when needed. HTTP + frappe.db are mocked — no
live calls, no DB writes.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations.fastbound import tasks
from ffl_integrations.fastbound.client import (
	FastBoundClient,
	FastBoundConfig,
	FastBoundError,
)
from ffl_integrations.tests.fastbound_stub import FastBoundStub
from ffl_integrations.tests.site_fixtures import another_session


def _client() -> FastBoundClient:
	cfg = FastBoundConfig(account_num="TEST", api_key="k", base_url="https://example.invalid",
		api_version="1.0", audit_user="u", timeout=5)
	return FastBoundClient(cfg, session=MagicMock())


TRANSFER_ITEM = "FB-OUTAGE-ITEM"


def _submitted_transfer(company: str, serial: str, item_id: str = ""):
	"""A submitted dealer transfer of a new gun."""
	if not frappe.db.exists("Item", TRANSFER_ITEM):
		frappe.get_doc({"doctype": "Item", "item_code": TRANSFER_ITEM, "item_name": TRANSFER_ITEM, "item_group": "Rifle",
			"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1}).insert(
			ignore_permissions=True)
	if not frappe.db.exists("Serial No", serial):
		frappe.get_doc({"doctype": "Serial No", "serial_no": serial, "item_code": TRANSFER_ITEM,
			"fastbound_item_id": item_id}).insert(ignore_permissions=True)
	dest = "1-12-345-67-8K-99999"
	if not frappe.db.exists("ATF FFL Record", dest):
		frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": dest, "loaded_from": "test"}).insert(
			ignore_permissions=True)
	disp = frappe.get_doc({"doctype": "FFL Disposition", "disposition_date": frappe.utils.now_datetime(),
		"disposition_type": "Dealer Transfer", "destination_ffl": dest, "company": company,
		"item": TRANSFER_ITEM, "serial": serial}).insert(ignore_permissions=True)
	disp.submit()
	return disp


DISPOSED_ITEM = {"id": "fbitem-1", "status": {"name": "Disposed"}, "dispositionId": "fb-gone"}
AVAILABLE_ITEM = {"id": "fbitem-1", "status": {"name": "Available"}, "dispositionId": None}


def _db_get_value(doctype, name, fieldname, *args, **kwargs):
	if doctype == "FFL Disposition" and fieldname == "fastbound_id":
		return "fb-gone"
	if doctype == "FFL Disposition" and fieldname == "serial":
		return "SN-90314"
	if doctype == "Serial No" and fieldname == "fastbound_item_id":
		return "fbitem-1"
	return None


class DeleteVerifiesUndisposed(FrappeTestCase):
	def _run(self, client):
		with patch.object(FastBoundClient, "from_settings", return_value=client), \
				patch("frappe.db.get_value", side_effect=_db_get_value), \
				patch("frappe.db.set_value") as set_value:
			tasks.delete_disposition_from_fastbound(
				"DISP-T-1", "fb-gone", _retries=0, _commit=False)
		return set_value

	def test_orphaned_item_is_undisposed(self):
		client = _client()
		with patch.object(client, "delete_disposition") as delete, \
				patch.object(client, "get_item", return_value=dict(DISPOSED_ITEM)), \
				patch.object(client, "undispose_item") as undo:
			set_value = self._run(client)
		delete.assert_called_once_with("fb-gone")
		undo.assert_called_once()
		self.assertEqual(undo.call_args.args[0], "fbitem-1")
		cleared = [c for c in set_value.call_args_list
			if c.args[:2] == ("FFL Disposition", "DISP-T-1")
			and isinstance(c.args[2], dict) and c.args[2].get("fastbound_id") == ""]
		self.assertTrue(cleared, "success path must still clear fastbound_id")

	def test_already_available_item_is_left_alone(self):
		client = _client()
		with patch.object(client, "delete_disposition"), \
				patch.object(client, "get_item", return_value=dict(AVAILABLE_ITEM)), \
				patch.object(client, "undispose_item") as undo:
			self._run(client)
		undo.assert_not_called()

	def test_undispose_failure_marks_sync_error(self):
		client = _client()
		with patch.object(client, "delete_disposition"), \
				patch.object(client, "get_item", return_value=dict(DISPOSED_ITEM)), \
				patch.object(client, "undispose_item", side_effect=FastBoundError("boom")):
			set_value = self._run(client)
		marked = [c for c in set_value.call_args_list
			if c.args[:2] == ("FFL Disposition", "DISP-T-1")
			and c.args[2] == "fastbound_sync_error"
			and str(c.args[3]).startswith("DELETE failed:")]
		self.assertTrue(marked, "undispose failure must keep the 'DELETE failed:' "
			"marker prefix that reconcile_failed_deletes() retries")

	def test_missing_serial_skips_verification(self):
		client = _client()
		with patch.object(client, "delete_disposition"), \
				patch.object(client, "get_item") as get_item, \
				patch.object(client, "undispose_item") as undo, \
				patch.object(FastBoundClient, "from_settings", return_value=client), \
				patch("frappe.db.get_value", side_effect=[
					"fb-gone", None
				]), \
				patch("frappe.db.set_value"):
			tasks.delete_disposition_from_fastbound(
				"DISP-T-1", "fb-gone", _retries=0, _commit=False)
		get_item.assert_not_called()
		undo.assert_not_called()

	def test_stale_delete_does_not_contact_fastbound(self):
		with patch.object(FastBoundClient, "from_settings") as client, \
				patch("frappe.db.get_value", return_value=""):
			tasks.delete_disposition_from_fastbound(
				"DISP-T-1", "fb-gone", _retries=0, _commit=False)
		client.assert_not_called()

	def test_does_not_undispose_a_different_remote_disposition(self):
		client = _client()
		replacement = dict(DISPOSED_ITEM, dispositionId="fb-replacement")
		with patch.object(client, "delete_disposition"), \
				patch.object(client, "get_item", return_value=replacement), \
				patch.object(client, "undispose_item") as undo:
			with patch("frappe.get_doc") as get_doc, \
					patch.object(tasks, "notify_admins") as notify:
				set_value = self._run(client)
		undo.assert_not_called()
		written = set_value.call_args.args[2]
		self.assertEqual(written, {"fastbound_id": "", "fastbound_sync_error": ""},
			"the DELETE landed; a sync error here would block the return with nothing to clear it")
		self.assertIn("disposed under another disposition", notify.call_args.args[1])
		get_doc.return_value.add_comment.assert_called_once()



class PushRacesCancel(FrappeTestCase):
	"""A cancel that commits while the POST is in flight sees no id and enqueues no
	DELETE; the push must reverse the record it just created."""

	def _push(self, docstatus_after_post):
		doc = MagicMock(docstatus=1, fastbound_id="", disposition_type="FFL Transfer")
		client = MagicMock()
		client.post_disposition.return_value = "fb-new"
		with patch.object(tasks, "fastbound_enabled", return_value=True), \
				patch.object(tasks, "_off_book", return_value=False), \
				patch.object(tasks.frappe, "get_doc", return_value=doc) as get_doc, \
				patch.object(tasks, "now_datetime", return_value="2026-12-02 12:00:00"), \
				patch.object(FastBoundClient, "from_settings", return_value=client), \
				patch("frappe.db.get_value", return_value=docstatus_after_post) as get_value, \
				patch("frappe.db.set_value") as set_value, \
				patch("frappe.enqueue") as enqueue:
			tasks.push_disposition_to_fastbound("DISP-T-2", _retries=0, _commit=False)
		self.assertNotIn("for_update", get_doc.call_args.kwargs, "no row lock across the HTTP call")
		self.assertTrue(get_value.call_args.kwargs.get("for_update"))
		self.assertEqual(set_value.call_args.args[2]["fastbound_id"], "fb-new")
		return enqueue

	def test_cancelled_mid_push_enqueues_the_delete(self):
		enqueue = self._push(2)
		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["fastbound_id"], "fb-new")
		self.assertEqual(enqueue.call_args.kwargs["disposition_name"], "DISP-T-2")

	def test_still_submitted_records_the_id_only(self):
		self._push(1).assert_not_called()


class PushRacesACancelInAnotherSession(FrappeTestCase):
	"""The cancel is somebody else's, so it commits after the push took its snapshot, and MariaDB refuses
	to read the row again in it (1020). Commits on purpose (another session sees only committed rows) and
	deletes what it made."""

	def _push_cancelled_meanwhile(self, doctype: str, make, push, post: str, answer):
		"""Submit a record, cancel it from the other session inside the POST, and return the row and the
		jobs the push queued."""
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")
		serial = f"FB-RACE-{frappe.generate_hash(length=8)}"

		def clean_up():
			frappe.db.rollback()
			frappe.db.delete("Comment", {"reference_doctype": doctype, "reference_name": name})
			frappe.db.delete(doctype, {"name": name})
			frappe.db.delete("Serial No", {"name": serial})
			frappe.delete_doc("Item", TRANSFER_ITEM, force=True, ignore_permissions=True)
			frappe.db.commit()

		def cancelled_meanwhile(_doc):
			with another_session():
				frappe.db.set_value(doctype, name, "docstatus", 2)
			return answer

		client = MagicMock(**{f"{post}.side_effect": cancelled_meanwhile})
		with patch("frappe.enqueue") as enqueue, patch.object(tasks, "commit", side_effect=lambda: frappe.db.commit()):
			name = make(company, serial)
			frappe.db.commit()
			self.addCleanup(clean_up)
			enqueue.reset_mock()
			with patch.object(FastBoundClient, "from_settings", return_value=client):
				push(name)
		return (frappe.db.get_value(doctype, name, ["docstatus", "fastbound_id"]),
			[(c.args[0].rsplit(".", 1)[-1], c.kwargs["fastbound_id"]) for c in enqueue.call_args_list])

	def test_an_acquisition_is_taken_back_out(self):
		from ffl_integrations.tests.test_fastbound_acquisition_push import _shared_sku_acquisition

		row, jobs = self._push_cancelled_meanwhile("FFL Acquisition",
			lambda company, serial: _shared_sku_acquisition(company, TRANSFER_ITEM, serial),
			tasks.push_acquisition_to_fastbound, "post_acquisition", {"acquisitionId": "fb-late", "items": []})
		self.assertEqual(row, (2, "fb-late"))
		self.assertEqual(jobs, [("delete_acquisition_from_fastbound", "fb-late")])

	def test_a_disposition_is_reversed(self):
		row, jobs = self._push_cancelled_meanwhile("FFL Disposition",
			lambda company, serial: _submitted_transfer(company, serial).name,
			tasks.push_disposition_to_fastbound, "post_disposition", "fb-late")
		self.assertEqual(row, (2, "fb-late"))
		self.assertEqual(jobs, [("delete_disposition_from_fastbound", "fb-late")])


class DeleteDuringAnOutage(FrappeTestCase):
	"""FastBound down, timing out or rate limiting while a transfer is cancelled: the
	DELETE must leave its marker, or the daily retry and the stuck digest never see it.
	Real records and the real client against a FastBound stub on 127.0.0.1."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		cls.company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")

	def _cancelled_transfer(self, serial: str, fb_id: str = "fb-disp", item_id: str = "", **values) -> str:
		"""A dealer transfer FastBound has, cancelled in the POS."""
		disp = _submitted_transfer(self.company, serial, item_id)
		frappe.db.set_value("FFL Disposition", disp.name, "fastbound_id", fb_id, update_modified=False)
		disp.reload()
		disp.cancel()
		if values:
			frappe.db.set_value("FFL Disposition", disp.name, values, update_modified=False)
		return disp.name

	def _error(self, name: str) -> str:
		return frappe.db.get_value("FFL Disposition", name, "fastbound_sync_error") or ""

	def _retried(self) -> list[str]:
		with patch("frappe.enqueue") as enqueue:
			tasks.reconcile_failed_deletes()
		return [c.kwargs.get("disposition_name") for c in enqueue.call_args_list]

	def test_a_delete_that_meets_an_outage_is_marked_and_retried_daily(self):
		with FastBoundStub() as fb:
			fb.fail["DELETE"] = 503
			answering = self._cancelled_transfer("FB-OUT-1")
			tasks.delete_disposition_from_fastbound(answering, "fb-disp", _commit=False)
			fb.stop()
			unreachable = self._cancelled_transfer("FB-OUT-2")
			tasks.delete_disposition_from_fastbound(unreachable, "fb-disp", _commit=False)
		retried = self._retried()
		for name in (answering, unreachable):
			self.assertTrue(self._error(name).startswith("DELETE failed:"), self._error(name))
			self.assertIn(name, retried)

	def test_each_job_goes_through_the_sessions_retries_once(self):
		"""FastBound accepts the connection and never answers. The session makes 6 tries (one for a POST), and
		the job must not multiply them: it holds the long queue, where web stock updates wait."""
		from ffl_integrations.tests.test_fastbound_acquisition_push import _shared_sku_acquisition

		with FastBoundStub() as fb, patch("frappe.enqueue"):
			bought = _shared_sku_acquisition(self.company, TRANSFER_ITEM, "FB-OUT-9")
			item = fb.add_item(serial="FB-OUT-10")
			shipped = _submitted_transfer(self.company, "FB-OUT-10", item["id"]).name
			cancelled = self._cancelled_transfer("FB-OUT-11")
			for doctype, name, job, args, verb, tries in (
				("FFL Acquisition", bought, tasks.push_acquisition_to_fastbound, (), "POST", 1),
				("FFL Disposition", shipped, tasks.push_disposition_to_fastbound, (), "POST", 1),
				("FFL Acquisition", bought, tasks.delete_acquisition_from_fastbound, ("fb-acq",), "DELETE", 6),
				("FFL Disposition", cancelled, tasks.delete_disposition_from_fastbound, ("fb-disp",), "DELETE", 6),
			):
				fb.calls.clear()
				fb.fail = {verb: 0}
				job(name, *args, _commit=False)
				self.assertEqual(len(fb.sent(verb)), tries, job.__name__)
				self.assertIn("did not answer", frappe.db.get_value(doctype, name, "fastbound_sync_error"))

	def test_a_delete_whose_job_died_without_a_word_is_picked_up(self):
		"""Rows an outage already lost: cancelled, still linked, no error stored."""
		two_hours_ago = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-2)
		lost = self._cancelled_transfer("FB-OUT-3", modified=two_hours_ago)
		just_cancelled = self._cancelled_transfer("FB-OUT-4")
		# A Retail Sale's fastbound_id is the buyer's 4473: never ours to delete.
		retail = self._cancelled_transfer("FB-OUT-5", modified=two_hours_ago, disposition_type="Retail Sale")
		retried = self._retried()
		self.assertIn(lost, retried)
		self.assertNotIn(just_cancelled, retried)
		self.assertNotIn(retail, retried)

	def test_the_retry_reverses_the_bound_book_once_fastbound_answers(self):
		with FastBoundStub() as fb:
			item = fb.add_item(serial="FB-OUT-6", status={"id": 3, "name": "Disposed"}, dispositionId="fb-disp")
			fb.dispositions.add("fb-disp")
			name = self._cancelled_transfer("FB-OUT-6", item_id=item["id"])
			tasks.delete_disposition_from_fastbound(name, "fb-disp", _commit=False)
			self.assertEqual(item["status"]["name"], "Available")
		self.assertFalse(frappe.db.get_value("FFL Disposition", name, "fastbound_id"))
		self.assertEqual(self._error(name), "")


	def _disposed(self, fb, serial: str, fb_id: str) -> dict:
		fb.dispositions.add(fb_id)
		return fb.add_item(serial=serial, status={"id": 3, "name": "Disposed"}, dispositionId=fb_id)

	def test_the_retry_leaves_an_entry_that_a_replacement_took_over(self):
		"""The gun shipped after all: its new transfer was linked to the entry of the cancelled one."""
		with FastBoundStub() as fb:
			item = self._disposed(fb, "FB-OUT-7", "fb-taken")
			cancelled = self._cancelled_transfer("FB-OUT-7", "fb-taken", item["id"],
				modified=frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-2))
			shipped = _submitted_transfer(self.company, "FB-OUT-7").name
			frappe.db.set_value("FFL Disposition", shipped, "fastbound_id", "fb-taken", update_modified=False)
			self.assertIn(cancelled, self._retried())
			tasks.delete_disposition_from_fastbound(cancelled, "fb-taken", _commit=False)
			self.assertEqual((item["status"]["name"], fb.sent("DELETE"), fb.sent("PUT")), ("Disposed", [], []))
		self.assertFalse(frappe.db.get_value("FFL Disposition", cancelled, "fastbound_id"))
		self.assertEqual(frappe.db.get_value("FFL Disposition", shipped, "fastbound_id"), "fb-taken")
		self.assertNotIn(cancelled, self._retried())

	def test_only_the_cancelled_gun_leaves_an_entry_that_holds_several(self):
		with FastBoundStub() as fb:
			back, gone = (self._disposed(fb, f"FB-OUT-8{n}", "fb-two-guns") for n in "AB")
			shipped = _submitted_transfer(self.company, "FB-OUT-8B", gone["id"]).name
			frappe.db.set_value("FFL Disposition", shipped, "fastbound_id", "fb-two-guns", update_modified=False)
			cancelled = self._cancelled_transfer("FB-OUT-8A", "fb-two-guns", back["id"])
			tasks.delete_disposition_from_fastbound(cancelled, "fb-two-guns", _commit=False)
			self.assertEqual((back["status"]["name"], gone["status"]["name"]), ("Available", "Disposed"))
			self.assertEqual(fb.sent("DELETE"), [])
		self.assertFalse(frappe.db.get_value("FFL Disposition", cancelled, "fastbound_id"))


class UndisposeItemClient(FrappeTestCase):
	def test_puts_undispose_with_note(self):
		client = _client()
		with patch.object(client, "_request", return_value=None) as req:
			client.undispose_item("fbitem-1", note="POS cancel")
		req.assert_called_once_with("PUT", "Items/fbitem-1/Undispose",
			json_body={"note": "POS cancel"})


if __name__ == "__main__":
	unittest.main()
