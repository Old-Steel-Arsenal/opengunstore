"""My note: a clerk's own note on a lead or deal, in every list's My note column and the side panel
(``crm.my_note``).

Real documents on the test site. Every test runs inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import json

import frappe

from ffl_core.api import crm as api
from ffl_core.crm import my_note
from ffl_core.tests import test_crm_memory as M
from ffl_core.tests.crm_support import CLERK, MANAGER, CRMTestCase, user

OTHER = "crm-clerk-two@example.com"


def _list(doctype: str = "CRM Deal", **kwargs) -> dict:
	args = {"doctype": doctype, "filters": {}, "order_by": "modified desc", "page_length": 500,
		"page_length_count": 500, "view": {"custom_view_name": "", "view_type": "list"},
		"columns": json.dumps([{"key": "name"}]), "rows": json.dumps(["name"]), **kwargs}
	return api.crm_list_data(**args)


def _as(email: str):
	frappe.set_user(email)


class TestMyNote(CRMTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(CLERK, "Sales Manager")
		user(OTHER, "Sales Manager")

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.set_user, "Administrator")

	def test_save_keeps_the_earlier_text_in_history_and_empty_clears(self):
		deal = M._deal()
		_as(CLERK)
		my_note.save(deal, "quoted $549, calls Friday")
		my_note.save(deal, "quoted $549, calls Friday")   # unchanged: no history
		my_note.save(deal, "no call Friday, try Monday")
		my_note.save(deal, "  ")
		self.assertEqual(my_note.text(deal.doctype, deal.name), "")
		self.assertEqual([v.content for v in my_note._history(deal.doctype, deal.name)],
			["no call Friday, try Monday", "quoted $549, calls Friday"])
		with self.assertRaises(frappe.ValidationError):
			my_note.save(deal, "x" * (my_note.TEXT_LIMIT + 1))

	def test_a_note_is_seen_by_its_writer_alone(self):
		deal = M._deal()
		_as(CLERK)
		api.my_note_save("CRM Deal", deal.name, "mine")
		_as(OTHER)
		self.assertEqual(api.my_note("CRM Deal", deal.name)["text"], "")
		self.assertNotIn("mine", api.my_note_card("CRM Deal", deal.name)["html"])
		# No role reads the notes themselves, a manager with System Manager neither.
		_as("Administrator")
		user(MANAGER, "Sales Manager", "System Manager")
		_as(MANAGER)
		self.assertFalse(frappe.has_permission(my_note.NOTE, "read"))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list(my_note.NOTE, fields=["content"])
		_as("Administrator")   # to export them
		self.assertEqual(frappe.get_all(my_note.NOTE, filters={"reference_name": deal.name}, pluck="content"), ["mine"])

	def test_one_note_per_clerk_per_record(self):
		deal = M._deal()
		_as(CLERK)
		my_note.save(deal, "first")
		with self.assertRaises(frappe.UniqueValidationError):
			frappe.get_doc({"doctype": my_note.NOTE, "user": CLERK, "reference_doctype": deal.doctype,
				"reference_name": deal.name, "content": "second"}).insert(ignore_permissions=True)

	def test_every_list_ends_with_the_callers_own_note(self):
		deal, other = M._deal(), M._deal()
		_as(CLERK)
		my_note.save(deal, "calls Friday")
		data = _list()
		self.assertEqual(data["columns"][-1]["key"], my_note.KEY)
		self.assertIn(my_note.KEY, data["rows"])
		rows = {r["name"]: r[my_note.KEY] for r in data["data"]}
		self.assertEqual((rows[deal.name], rows[other.name]), ("calls Friday", ""))
		_as(OTHER)
		self.assertEqual({r["name"]: r[my_note.KEY] for r in _list()["data"]}[deal.name], "")

	def test_the_column_sent_back_by_the_page_is_no_field(self):
		deal = M._deal()
		_as(CLERK)
		my_note.save(deal, "x")
		data = _list(columns=json.dumps([{"key": "name"}, dict(my_note.COLUMN)]), rows=json.dumps(["name", my_note.KEY]))
		self.assertEqual([c["key"] for c in data["columns"]].count(my_note.KEY), 1)
		self.assertIn(deal.name, [r["name"] for r in data["data"]])
		leads = _list("CRM Lead", columns=json.dumps([{"key": "name"}, dict(my_note.COLUMN)]))
		self.assertEqual(leads["columns"][-1]["key"], my_note.KEY)

	def test_a_filter_finds_the_callers_notes_only(self):
		friday, monday, bare = M._deal(), M._deal(), M._deal()
		_as(CLERK)
		my_note.save(friday, "calls Friday")
		my_note.save(monday, "calls Monday")

		def names(value, **more):
			return {r["name"] for r in _list(filters={my_note.KEY: value, **more})["data"]} & {friday.name, monday.name, bare.name}

		self.assertEqual(names(["LIKE", "%friday%"]), {friday.name})
		self.assertEqual(names(["NOT LIKE", "%friday%"]), {monday.name, bare.name})
		self.assertEqual(names(["is", "set"]), {friday.name, monday.name})
		self.assertEqual(names(["is", "not set"]), {bare.name})
		self.assertEqual(names(["in", ["calls Monday", "nothing"]]), {monday.name})
		self.assertEqual(names(["not in", ["calls Monday"]]), {friday.name, bare.name})
		self.assertEqual(names(["LIKE", "%calls%"], name=["in", [monday.name, bare.name]]), {monday.name})
		_as(OTHER)
		self.assertEqual(names(["LIKE", "%friday%"]), set())

	def test_the_filter_lists_my_note_on_leads_and_deals_only(self):
		for doctype in ("CRM Deal", "CRM Lead"):
			self.assertIn(my_note.KEY, [f["fieldname"] for f in api.crm_filterable_fields(doctype)])
		self.assertNotIn(my_note.KEY, [f["fieldname"] for f in api.crm_filterable_fields("CRM Organization")])

	def test_a_saved_view_keeps_no_my_note_column(self):
		view = frappe.get_doc({"doctype": "CRM View Settings", "label": "_T my note view", "dt": "CRM Deal",
			"type": "list", "columns": json.dumps([{"key": "name"}, dict(my_note.COLUMN)]),
			"rows": json.dumps(["name", my_note.KEY])}).insert(ignore_permissions=True)
		self.assertEqual([c["key"] for c in json.loads(view.columns)], ["name"])
		self.assertEqual(json.loads(view.rows), ["name"])

	def test_a_leads_notes_go_to_the_deal_made_from_it(self):
		from crm.fcrm.doctype.crm_lead.crm_lead import convert_to_deal

		lead = M._lead()
		_as(CLERK)
		my_note.save(lead, "wants to sell a 1911")
		my_note.save(lead, "wants to sell a 1911, has the box")
		_as("Administrator")
		deal = convert_to_deal(lead=lead.name)
		_as(CLERK)
		self.assertEqual(my_note.text("CRM Deal", deal), "wants to sell a 1911, has the box")
		self.assertEqual([v.content for v in my_note._history("CRM Deal", deal)], ["wants to sell a 1911"])
		self.assertEqual(my_note.text("CRM Lead", lead.name), "")

	def test_a_deleted_deal_takes_its_notes(self):
		deal = M._deal()
		_as(CLERK)
		my_note.save(deal, "one")
		my_note.save(deal, "two")
		_as("Administrator")
		note = frappe.db.get_value(my_note.NOTE, {"reference_name": deal.name})
		frappe.delete_doc("CRM Deal", deal.name, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(my_note.NOTE, note))
		self.assertFalse(frappe.db.exists(my_note.VERSION, {"parent": note}))

	def test_the_card_escapes_the_note_and_its_history(self):
		deal = M._deal()
		_as(CLERK)
		my_note.save(deal, "<img src=x onerror=alert(1)>")
		html = api.my_note_save("CRM Deal", deal.name, "<b>bold</b>")["html"]
		self.assertNotIn("<img", html)
		self.assertNotIn("<b>", html)
		self.assertIn("&lt;img", html)
		self.assertIn(f'data-ffl-my-note-name="{deal.name}"', html)

	def test_a_clerk_who_cannot_open_the_record_cannot_note_it(self):
		deal = M._deal()
		user(CLERK, "Sales User")
		_as(CLERK)
		with self.assertRaises(frappe.PermissionError):
			api.my_note_save("CRM Deal", deal.name, "hello")
		with self.assertRaises(frappe.PermissionError):
			api.my_note("CRM Deal", deal.name)

	def test_the_section_goes_right_above_notes_once(self):
		from ffl_core.crm import notes

		name = "CRM Deal-Side Panel"
		if not frappe.db.exists("CRM Fields Layout", name):
			self.skipTest("no side panel layout on this site")
		layout = frappe.get_doc("CRM Fields Layout", name)
		sections = [s for s in json.loads(layout.layout or "[]") if s.get("name") not in (my_note.SECTION, notes.SECTION)]
		sections.append({"name": notes.SECTION, "columns": []})
		layout.layout = json.dumps(sections)
		layout.save(ignore_permissions=True)
		frappe.defaults.clear_default(my_note.PLACED)
		my_note.place()
		names = [s["name"] for s in json.loads(frappe.db.get_value("CRM Fields Layout", name, "layout"))]
		self.assertEqual(names.index(my_note.SECTION) + 1, names.index(notes.SECTION))
		self.assertFalse(my_note.place())   # once

	def test_crm_export_leaves_the_column_out_and_keeps_its_filter(self):
		friday, other = M._deal(), M._deal()
		_as(CLERK)
		my_note.save(friday, "calls Friday")
		form = frappe._dict(doctype="CRM Deal", fields=json.dumps(["name", my_note.KEY]),
			filters=json.dumps({my_note.KEY: ["LIKE", "%friday%"]}))
		my_note.strip_export(form)
		self.assertEqual(json.loads(form.fields), ["name"])
		self.assertEqual(json.loads(form.filters), {"name": ["in", [friday.name]]})
		untouched = frappe._dict(doctype="Item", fields=json.dumps(["name", my_note.KEY]))
		my_note.strip_export(untouched)
		self.assertIn(my_note.KEY, json.loads(untouched.fields))
		# The export itself, as CRM's Export button calls it: a file, no unknown column.
		frappe.local.form_dict = frappe._dict(doctype="CRM Deal", file_format_type="CSV", title="CRM Deal",
			fields=json.dumps(["name", my_note.KEY]), filters=json.dumps({my_note.KEY: ["LIKE", "%friday%"]}))
		frappe.local.response = frappe._dict()
		api.crm_export_query()
		content = frappe.local.response.get("filecontent")
		self.assertTrue(content)
		text = content.decode() if isinstance(content, bytes) else content
		self.assertIn(friday.name, text)
		self.assertNotIn(other.name, text)
