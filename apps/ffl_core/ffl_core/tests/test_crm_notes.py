"""The Notes card of the Lead and Deal pages (``crm.notes``).

Real documents on the test site. Every test runs inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import json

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
		texts = [notes._text(n) for n in notes.notes(deal)]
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

	def test_an_empty_note_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			notes.add(M._deal(), "   ")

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
