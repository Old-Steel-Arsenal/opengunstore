"""The Notes card of the Lead and Deal pages (``crm.notes``).

Real documents on the test site. Every test runs inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from ffl_core.api import crm as api
from ffl_core.crm import notes
from ffl_core.crm.inquiries import EVENT_FIELD
from ffl_core.tests import test_crm_memory as M
from ffl_core.tests.crm_support import CLERK, CRMTestCase, user


def _note(doc, text: str, **fields) -> str:
	return frappe.get_doc({"doctype": notes.NOTE, "title": text[:20], "content": f"<p>{text}</p>",
		"reference_doctype": doc.doctype, "reference_docname": doc.name, **fields}).insert(ignore_permissions=True).name


class TestNotesCard(CRMTestCase):
	def test_staff_notes_show_pinned_first_then_newest_and_inquiries_are_left_out(self):
		deal = M._deal()
		_note(deal, "older note")
		frappe.db.set_value(notes.NOTE, _note(deal, "pinned note"), {"pinned": 1, "creation": "2020-01-01 00:00:00"})
		_note(deal, "newest note")
		if frappe.db.has_column(notes.NOTE, EVENT_FIELD):
			_note(deal, "customer inquiry", **{EVENT_FIELD: "evt-1"})
		_note(deal, "<p>$100.00</p>", title="Web order 1234 placed")
		_note(deal, "done", title="Recovered by invoice X")
		rows, total = notes.notes(deal)
		texts = [notes._text(n) for n in rows]
		self.assertEqual(total, 3)
		self.assertEqual(texts[0], "pinned note")
		self.assertEqual(set(texts[1:]), {"older note", "newest note"})
		self.assertNotIn("customer inquiry", texts)

	def test_a_deal_shows_its_leads_notes(self):
		lead = M._lead()
		_note(lead, "said on the lead")
		deal = M._deal(lead=lead.name)
		self.assertIn("said on the lead", notes.card(deal)["html"])

	def test_the_card_escapes_what_staff_wrote(self):
		deal = M._deal()
		notes.add(deal, "<img src=x onerror=alert(1)>")
		html = notes.card(deal)["html"]
		self.assertNotIn("<img", html)
		self.assertIn("&lt;img", html)

	def test_add_makes_a_crm_note_with_a_short_title_and_the_whole_text(self):
		deal = M._deal()
		text = "Customer called, wants the " + "long " * 20 + "story\nsecond line"
		card = notes.add(deal, text)
		name = frappe.db.get_value(notes.NOTE, {"reference_doctype": deal.doctype, "reference_docname": deal.name})
		note = frappe.get_doc(notes.NOTE, name)
		self.assertLessEqual(len(note.title), notes.TITLE_LIMIT)
		self.assertIn("second line", note.content)
		self.assertIn("second line", card["html"])

	def test_whoever_may_change_the_record_may_add_a_note(self):
		"""The conversation went to someone else and stayed shared with its last owner: CRM 16.10 files a note only
		under a record its writer owns or is assigned, and would refuse theirs."""
		deal = M._deal()
		user(CLERK, "Sales User")
		frappe.db.set_value("CRM Deal", deal.name, "deal_owner", "Administrator")
		frappe.db.delete("ToDo", {"reference_type": "CRM Deal", "reference_name": deal.name})
		frappe.share.add_docshare("CRM Deal", deal.name, CLERK, read=1, write=1, flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		try:
			self.assertIn("he will call back", api.notes_add("CRM Deal", deal.name, "he will call back")["html"])
			mine = frappe.get_list(notes.NOTE, filters={"reference_docname": deal.name}, pluck="name")
			self.assertEqual(len(mine), 1, "their own note is on CRM's Notes tab")
			note = frappe.get_doc(notes.NOTE, mine[0])
			note.content = "<p>he will not call back</p>"
			note.save()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(notes.NOTE, {"reference_docname": deal.name}, "owner"), CLERK)

	def test_an_empty_or_too_long_note_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			notes.add(M._deal(), "   ")
		with self.assertRaises(frappe.ValidationError):
			notes.add(M._deal(), "x" * (notes.TEXT_LIMIT + 1))

	def test_read_only_sees_the_notes_without_the_box_and_cannot_add(self):
		deal = M._deal()
		_note(deal, "for the team")
		user(CLERK, "Sales User")
		frappe.share.add_docshare("CRM Deal", deal.name, CLERK, read=1, write=0, flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		try:
			html = api.notes_card("CRM Deal", deal.name)["html"]
			self.assertIn("for the team", html)
			self.assertNotIn("data-ffl-note-add", html)
			with self.assertRaises(frappe.PermissionError):
				api.notes_add("CRM Deal", deal.name, "hello")
		finally:
			frappe.set_user("Administrator")

	def test_the_button_names_its_record_and_a_converted_leads_note_stays_on_the_lead(self):
		lead = M._lead()
		M._deal(lead=lead.name)
		frappe.db.set_value("CRM Lead", lead.name, "converted", 1)
		html = api.notes_add("CRM Lead", lead.name, "on the lead")["html"]
		self.assertIn(f'data-ffl-note-name="{lead.name}"', html)
		self.assertTrue(frappe.db.exists(notes.NOTE, {"reference_doctype": "CRM Lead", "reference_docname": lead.name}))

	def test_no_side_panel_yet_is_tried_again_next_migrate(self):
		frappe.defaults.clear_default(notes.PLACED)
		real = frappe.db.exists
		with patch("frappe.db.exists", side_effect=lambda dt, *a, **k: False if dt == "CRM Fields Layout" else real(dt, *a, **k)):
			self.assertFalse(notes.place())
		self.assertFalse(frappe.db.get_default(notes.PLACED))

	def test_a_clerk_who_cannot_read_the_deal_cannot_add_to_it(self):
		deal = M._deal()
		user(CLERK, "Sales User")
		frappe.set_user(CLERK)
		try:
			with self.assertRaises(frappe.PermissionError):
				api.notes_add("CRM Deal", deal.name, "hello")
		finally:
			frappe.set_user("Administrator")

	def test_the_section_goes_right_below_memory_once(self):
		from ffl_core.crm import memory

		name = "CRM Deal-Side Panel"
		if not frappe.db.exists("CRM Fields Layout", name):
			self.skipTest("no side panel layout on this site")
		layout = frappe.get_doc("CRM Fields Layout", name)
		sections = [s for s in json.loads(layout.layout or "[]") if s.get("name") != notes.SECTION]
		sections = [s for s in sections if s.get("name") != memory.SECTION]
		at = 1 if sections and sections[0].get("name") == "contacts_section" else 0
		sections.insert(at, {"name": memory.SECTION, "columns": []})
		layout.layout = json.dumps(sections)
		layout.save(ignore_permissions=True)
		frappe.defaults.clear_default(notes.PLACED)
		notes.place()
		names = [s["name"] for s in json.loads(frappe.db.get_value("CRM Fields Layout", name, "layout"))]
		self.assertEqual(names.index(notes.SECTION), names.index(memory.SECTION) + 1)
		self.assertFalse(notes.place())   # once
