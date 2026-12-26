"""Notes and tasks on a conversation the user has open only through a share (``crm.filing``).

Plain document inserts and saves as the clerk, which is what the REST API and CRM's own page do. Every test
runs inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import frappe

from ffl_core.api import crm as api
from ffl_core.tests import test_crm_memory as M
from ffl_core.tests.crm_support import CLERK, CRMTestCase, user

OTHER = "crm-filing-other@example.com"
NOTE, TASK, DEAL = "FCRM Note", "CRM Task", "CRM Deal"


class TestFiledOnASharedRecord(CRMTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(OTHER, "Sales User")

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.set_user, "Administrator")

	def _deal(self, share: str | None = None) -> str:
		"""A deal of someone else's, shared with the clerk for reading or writing, or not at all."""
		frappe.set_user("Administrator")
		name = M._deal().name
		frappe.db.set_value(DEAL, name, "deal_owner", "Administrator")
		frappe.db.delete("ToDo", {"reference_type": DEAL, "reference_name": name})
		frappe.db.delete("DocShare", {"share_doctype": DEAL, "share_name": name})
		if share:
			frappe.share.add_docshare(DEAL, name, CLERK, read=1, write=int(share == "write"),
				flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		return name

	def _new(self, doctype: str, deal: str, **fields):
		return frappe.get_doc({"doctype": doctype, "title": "Call back", "reference_doctype": DEAL,
			"reference_docname": deal, **fields})

	def test_a_note_and_a_task_are_filed_read_and_edited(self):
		deal = self._deal("write")
		for doctype in (NOTE, TASK):
			with self.subTest(doctype):
				doc = self._new(doctype, deal).insert()
				self.assertFalse(doc.flags.ignore_permissions, "the user's own rights are back after the save")
				self.assertEqual(frappe.get_list(doctype, {"reference_docname": deal}, pluck="name"), [doc.name])
				again = frappe.get_doc(doctype, doc.name)
				again.check_permission("read")
				again.title = "Call back Friday"
				again.save()
				self.assertEqual(frappe.db.get_value(doctype, doc.name, ["title", "owner"]), ("Call back Friday", CLERK))

	def test_the_notes_card_adds_one(self):
		deal = self._deal("write")
		self.assertIn("he will call back", api.notes_add(DEAL, deal, "he will call back")["html"])

	def test_a_task_for_a_colleague_is_assigned_to_them(self):
		task = self._new(TASK, self._deal("write"), assigned_to=OTHER).insert()
		self.assertEqual(task.assigned_to, OTHER)
		self.assertEqual(frappe.db.get_value(TASK, task.name, "assigned_to"), OTHER)
		self.assertTrue(frappe.db.exists("ToDo", {"reference_type": TASK, "reference_name": task.name,
			"allocated_to": OTHER, "status": "Open"}))
		self.assertTrue(frappe.has_permission(TASK, "read", doc=task.name, user=OTHER))

	def test_read_only_and_no_access_are_refused(self):
		for share in ("read", None):
			deal = self._deal(share)
			for doctype in (NOTE, TASK):
				with self.subTest(share=share, doctype=doctype), self.assertRaises(frappe.PermissionError):
					self._new(doctype, deal).insert()

	def test_no_right_to_make_notes_is_still_refused(self):
		deal = self._deal("write")
		frappe.set_user("Administrator")
		user(CLERK, "Stock User")
		frappe.set_user(CLERK)
		with self.assertRaises(frappe.PermissionError):
			self._new(NOTE, deal).insert()

	def test_a_note_moves_only_to_a_record_the_user_may_change(self):
		note = self._new(NOTE, self._deal("write")).insert()
		closed, shared = self._deal(), self._deal("write")
		note = frappe.get_doc(NOTE, note.name)
		note.reference_docname = closed
		with self.assertRaises(frappe.PermissionError):
			note.save()
		note = frappe.get_doc(NOTE, note.name)
		note.reference_docname = shared
		note.save()
		self.assertEqual(frappe.db.get_value(NOTE, note.name, "reference_docname"), shared)

	def test_the_row_closes_with_the_record_or_when_moved_away(self):
		deal = self._deal("write")
		note, task = (self._new(dt, deal).insert() for dt in (NOTE, TASK))
		moved = self._new(NOTE, deal).insert()
		closed = self._deal()
		frappe.set_user("Administrator")
		moved = frappe.get_doc(NOTE, moved.name)
		moved.reference_docname = closed
		moved.save()
		self.assertFalse(frappe.has_permission(NOTE, "read", doc=moved.name, user=CLERK))
		self.assertTrue(frappe.has_permission(NOTE, "read", doc=note.name, user=CLERK))
		frappe.share.remove(DEAL, deal, CLERK)
		for doc in (note, task):
			self.assertFalse(frappe.has_permission(doc.doctype, "read", doc=doc.name, user=CLERK), doc.doctype)

	def test_a_colleagues_note_moved_here_closes_with_the_record_too(self):
		deal = self._deal("write")
		frappe.set_user("Administrator")
		note = self._new(NOTE, M._deal().name).insert()
		frappe.share.add_docshare(NOTE, note.name, CLERK, read=1, write=1, flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		note = frappe.get_doc(NOTE, note.name)
		note.reference_docname = deal
		note.save()
		self.assertTrue(frappe.has_permission(NOTE, "write", doc=note.name))
		frappe.set_user("Administrator")
		frappe.share.remove(DEAL, deal, CLERK)
		self.assertFalse(frappe.has_permission(NOTE, "read", doc=note.name, user=CLERK))

	def test_a_record_shared_with_everyone_closes_its_rows_too(self):
		deal = self._deal()
		frappe.set_user("Administrator")
		frappe.share.add_docshare(DEAL, deal, None, read=1, write=1, everyone=1, flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		note = self._new(NOTE, deal).insert()
		frappe.set_user("Administrator")
		frappe.delete_doc("DocShare", frappe.db.get_value("DocShare", {"share_doctype": DEAL, "share_name": deal, "everyone": 1}))
		self.assertFalse(frappe.has_permission(NOTE, "read", doc=note.name, user=CLERK))

	def test_an_assignee_keeps_a_task_that_is_moved(self):
		from frappe.desk.form.assign_to import add

		frappe.set_user("Administrator")
		user(OTHER, "Stock User")   # no CRM role: the share Frappe gives with the assignment is all they have
		task = self._new(TASK, M._deal().name).insert()
		add({"assign_to": [OTHER], "doctype": TASK, "name": task.name})
		self.assertTrue(frappe.has_permission(TASK, "read", doc=task.name, user=OTHER))
		task = frappe.get_doc(TASK, task.name)
		task.reference_docname = M._deal().name
		task.save()
		self.assertTrue(frappe.has_permission(TASK, "read", doc=task.name, user=OTHER))

	def test_a_failed_save_does_not_leave_the_way_open(self):
		closed, shared = self._deal(), self._deal("write")
		note = self._new(NOTE, shared, title="")
		with self.assertRaises(frappe.MandatoryError):
			note.insert()
		note.update({"reference_docname": closed, "title": "Call back"})
		with self.assertRaises(frappe.PermissionError):
			note.insert()
