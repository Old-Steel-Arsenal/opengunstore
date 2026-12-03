"""FastBound disposition DELETE — orphan-item verification.

FastBound's DELETE /Dispositions/{id} removes the disposition record but can
leave the item status=Disposed with a dangling dispositionId (observed in
prod 2026-07-07: DISP-2026-00986 stayed Disposed after a successful DELETE).
delete_disposition_from_fastbound must verify the item landed back in
inventory and undispose it when needed. HTTP + frappe.db are mocked — no
live calls, no DB writes.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from frappe.tests.utils import FrappeTestCase

from ffl_integrations.fastbound import tasks
from ffl_integrations.fastbound.client import (
	FastBoundClient,
	FastBoundConfig,
	FastBoundError,
)


def _client() -> FastBoundClient:
	cfg = FastBoundConfig(account_num="TEST", api_key="k", base_url="https://example.invalid",
		api_version="1.0", audit_user="u", timeout=5)
	return FastBoundClient(cfg, session=MagicMock())


DISPOSED_ITEM = {"id": "fbitem-1", "status": {"name": "Disposed"}, "dispositionId": "fb-gone"}
AVAILABLE_ITEM = {"id": "fbitem-1", "status": {"name": "Available"}, "dispositionId": None}


def _db_get_value(doctype, name, fieldname, *args, **kwargs):
	if doctype == "FFL Disposition" and fieldname == "fastbound_id":
		return "fb-gone"
	if doctype == "FFL Disposition" and fieldname == "serial":
		return "SN-75314"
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

class UndisposeItemClient(FrappeTestCase):
	def test_puts_undispose_with_note(self):
		client = _client()
		with patch.object(client, "_request", return_value=None) as req:
			client.undispose_item("fbitem-1", note="POS cancel")
		req.assert_called_once_with("PUT", "Items/fbitem-1/Undispose",
			json_body={"note": "POS cancel"})


if __name__ == "__main__":
	unittest.main()
