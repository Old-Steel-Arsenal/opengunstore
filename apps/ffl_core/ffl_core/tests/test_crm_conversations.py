"""The store's CRM pages (``crm.conversations``, ``api.crm_app``) and which CRM a person's links open
(``crm.version``). Real documents on the test site, each test inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from ffl_core.api import crm_app as api
from ffl_core.crm import conversations, unread, version
from ffl_core.crm.mail import CATEGORY_FIELD, LEAD, OTHER_MAIL, _new_lead
from ffl_core.tests import test_crm_memory as M
from ffl_core.tests.crm_support import CLERK, MANAGER, CRMTestCase, user

DEAL = "CRM Deal"
OTHER = "crm-clerk-two@example.com"
STOCK = "crm-app-stock@example.com"   # no CRM role
BUYER = "crm-app-buyer@example.com"


def _mail(doctype: str, name: str, received: bool = True, **fields):
	return frappe.get_doc({"doctype": "Communication", "communication_type": "Communication", "communication_medium": "Email",
		"sent_or_received": "Received" if received else "Sent", "sender": BUYER if received else CLERK, "recipients": "store@example.com",
		"subject": "Is the CZ here?", "content": "<p>Is it <b>still</b> here?</p>", "reference_doctype": doctype,
		"reference_name": name, **fields}).insert(ignore_permissions=True)


def _mode(value: str) -> None:
	frappe.db.set_single_value(version.SETTINGS, version.MODE, value)


class CRMAppCase(CRMTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(OTHER, "Sales User")
		user(MANAGER, "Sales Manager")
		user(STOCK, "Stock User")

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.set_user, "Administrator")

	def deal(self, **values):
		doc = M._deal()
		frappe.db.set_value(DEAL, doc.name, {"deal_owner": None, "_assign": None, "communication_status": "Open",
			"awaiting_reply_since": add_to_date(now_datetime(), hours=-2), "lead_name": "Pat Buyer", **values}, update_modified=False)
		frappe.db.delete("ToDo", {"reference_type": DEAL, "reference_name": doc.name})
		return frappe.get_doc(DEAL, doc.name)

	def names(self, *args, **kwargs):
		return [r["name"] for r in api.conversation_list(*args, **kwargs)["rows"]]


class TestLists(CRMAppCase):
	def unread_since(self, hours: int) -> None:
		frappe.db.set_default(unread.SINCE, str(add_to_date(now_datetime(), hours=hours)))
		# A new site's Administrator is made before the site has its time zone: hours ahead of its clock.
		frappe.db.set_value("User", "Administrator", "creation", add_to_date(now_datetime(), days=-1), update_modified=False)

	def is_unread(self, deal) -> bool:
		return next(r["unread"] for r in api.conversation_list("all", assigned="")["rows"] if r["name"] == deal.name)

	def open(self, deal) -> None:
		"""As the page does."""
		if at := api.conversation(DEAL, deal.name)["unread_to"]:
			api.mark_read(deal.name, at)

	def test_a_waiting_deal_moves_from_inbox_to_its_person_and_out_when_closed(self):
		deal = self.deal()
		frappe.set_user(MANAGER)
		self.assertIn(deal.name, self.names("inbox"))
		before = api.counts()
		api.assign([deal.name], CLERK)
		self.assertNotIn(deal.name, self.names("inbox"))
		self.assertEqual(api.counts()["inbox"], before["inbox"] - 1)
		self.assertEqual(frappe.db.get_value(DEAL, deal.name, "deal_owner"), CLERK)
		frappe.set_user(CLERK)
		row = next(r for r in api.conversation_list("mine")["rows"] if r["name"] == deal.name)
		self.assertEqual([a["user"] for a in row["assignees"]], [CLERK])
		self.assertTrue(row["waiting_since"])
		from ffl_core.api.crm import close_deal

		close_deal(deal.name)
		self.assertNotIn(deal.name, self.names("mine"))
		self.assertIn(deal.name, self.names("all", status="closed"))
		self.assertNotIn(deal.name, self.names("all", status="open"))
		self.assertNotEqual(api.reopen(deal.name), "Done")

	def test_a_row_carries_the_readers_own_note(self):
		from ffl_core.api.crm import my_note_save

		deal = self.deal(_assign=json.dumps([MANAGER]))
		note = lambda: next(r["my_note"] for r in api.conversation_list("all")["rows"] if r["name"] == deal.name)  # noqa: E731
		frappe.set_user(MANAGER)
		my_note_save(DEAL, deal.name, "Call after five")
		self.assertEqual(note(), "Call after five")
		frappe.set_user("Administrator")
		self.assertEqual(note(), "", "nobody else is shown it")

	def test_a_customers_message_is_unread_for_each_person_until_they_open_it(self):
		deal = self.deal(_assign=json.dumps([MANAGER, CLERK]))
		self.unread_since(hours=-1)
		self.assertFalse(self.is_unread(deal), "nothing was written")
		_mail(DEAL, deal.name, received=False, owner=CLERK)
		self.assertFalse(self.is_unread(deal), "what the store sends is not unread")
		_mail(DEAL, deal.name)
		self.assertTrue(self.is_unread(deal))
		self.open(deal)
		self.assertFalse(self.is_unread(deal))
		self.assertIsNone(api.conversation(DEAL, deal.name)["unread_to"])
		frappe.set_user(MANAGER)
		self.assertTrue(self.is_unread(deal), "a colleague's reading is theirs alone")
		_mail(DEAL, deal.name)
		frappe.set_user("Administrator")
		self.assertTrue(self.is_unread(deal), "the next message is unread again")

	def test_a_message_that_came_while_reading_stays_unread(self):
		deal = self.deal()
		self.unread_since(hours=-1)
		_mail(DEAL, deal.name)
		shown = api.conversation(DEAL, deal.name)["unread_to"]
		_mail(DEAL, deal.name)
		api.mark_read(deal.name, shown)
		self.assertTrue(self.is_unread(deal))
		self.open(deal)
		api.mark_read(deal.name, shown)   # a slow tab
		self.assertFalse(self.is_unread(deal))

	def test_your_own_answer_reads_it_and_the_leads_mail_counts(self):
		lead = _new_lead(BUYER, "Pat Buyer")
		deal = self.deal(lead=lead)
		self.unread_since(hours=-1)
		_mail(LEAD, lead)
		self.assertTrue(self.is_unread(deal))
		_mail(DEAL, deal.name, received=False)
		self.assertFalse(self.is_unread(deal))

	def test_every_deal_of_a_lead_is_unread_for_its_mail(self):
		lead = _new_lead(BUYER, "Pat Buyer")
		one, two = self.deal(lead=lead), self.deal(lead=lead)
		self.unread_since(hours=-1)
		_mail(LEAD, lead)
		self.assertTrue(self.is_unread(one) and self.is_unread(two))
		self.open(one)
		self.assertFalse(self.is_unread(one))
		self.assertTrue(self.is_unread(two))

	def test_two_read_rows_of_merged_users_count_as_the_furthest(self):
		deal = self.deal()
		self.unread_since(hours=-1)
		_mail(DEAL, deal.name)
		self.open(deal)
		row = frappe.get_doc(unread.READ, {"deal": deal.name})
		frappe.get_doc({"doctype": unread.READ, "user": row.user, "deal": deal.name, "read_to": add_to_date(row.read_to, hours=-1)}
			).insert(set_name="merged-away")
		self.assertFalse(self.is_unread(deal))
		_mail(DEAL, deal.name)
		self.open(deal)
		self.assertFalse(self.is_unread(deal))

	def test_mail_from_before_it_shipped_or_before_the_account_is_read(self):
		deal = self.deal()
		_mail(DEAL, deal.name)
		self.unread_since(hours=1)
		self.assertFalse(self.is_unread(deal))
		self.unread_since(hours=-1)
		self.assertTrue(self.is_unread(deal))
		frappe.db.set_value("User", "Administrator", "creation", add_to_date(now_datetime(), hours=1), update_modified=False)
		self.assertFalse(self.is_unread(deal))

	def test_the_start_is_kept_and_a_read_conversation_can_be_deleted(self):
		self.unread_since(hours=-1)
		since = frappe.db.get_default(unread.SINCE)
		unread.start()
		self.assertEqual(frappe.db.get_default(unread.SINCE), since)
		deal = self.deal()
		_mail(DEAL, deal.name)
		self.open(deal)
		frappe.delete_doc(DEAL, deal.name)
		self.assertFalse(frappe.db.exists(DEAL, deal.name))

	def test_only_who_may_read_it_marks_it(self):
		deal = self.deal()
		frappe.set_user(CLERK)
		with self.assertRaises(frappe.PermissionError):
			api.mark_read(deal.name, str(now_datetime()))

	def test_a_clerk_is_shown_only_what_they_may_read(self):
		deal = self.deal()
		frappe.set_user(CLERK)
		self.assertNotIn(deal.name, self.names("inbox"))
		self.assertNotIn(deal.name, [c["name"] for c in api.search("Pat Buyer")["conversations"]])
		with self.assertRaises(frappe.PermissionError):
			api.conversation(DEAL, deal.name)
		with self.assertRaises(frappe.PermissionError):
			api.assign([deal.name], CLERK)
		frappe.set_user(STOCK)
		with self.assertRaises(frappe.PermissionError):
			api.counts()

	def test_a_row_says_the_summary_or_the_newest_mail(self):
		deal = self.deal()
		_mail(DEAL, deal.name, content="<p>Is it <b>still</b> here?</p><blockquote><p>Our old mail</p></blockquote>")
		frappe.set_user(MANAGER)
		row = lambda: next(r for r in api.conversation_list("all", status="any")["rows"] if r["name"] == deal.name)  # noqa: E731
		self.assertEqual((row()["subject"], row()["text"]), ("Is the CZ here?", "Is it still here?"))
		frappe.db.set_value(DEAL, deal.name, "ffl_summary", "Wants the CZ.")
		self.assertEqual(row()["text"], "Wants the CZ.")

	def test_an_unknown_list_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			api.conversation_list("everything")


class TestConversation(CRMAppCase):
	def test_mails_oldest_first_with_who_sent_them_and_their_files(self):
		deal = self.deal()
		first = _mail(DEAL, deal.name, communication_date=add_to_date(now_datetime(), hours=-3))
		reply = _mail(DEAL, deal.name, received=False, communication_date=add_to_date(now_datetime(), hours=-1))
		frappe.get_doc({"doctype": "File", "file_name": "gun.txt", "content": "x", "is_private": 1,
			"attached_to_doctype": "Communication", "attached_to_name": first.name}).insert(ignore_permissions=True)
		frappe.set_user(MANAGER)
		got = api.conversation(DEAL, deal.name)
		self.assertEqual([(m["name"], m["ours"]) for m in got["mails"]], [(first.name, False), (reply.name, True)])
		self.assertEqual([len(m["attachments"]) for m in got["mails"]], [1, 0])
		self.assertRegex(got["mails"][0]["at"], r"[+-]\d\d:\d\d$")   # says its time zone
		self.assertTrue(got["can_write"])

	def test_only_who_scheduled_a_mail_may_change_it(self):
		deal = self.deal()
		mail = _mail(DEAL, deal.name, received=False)
		later = add_to_date(now_datetime(), days=1)
		frappe.db.set_value("Communication", mail.name, {"delivery_status": "Scheduled", "send_after": later, "owner": OTHER})
		frappe.set_user(MANAGER)
		got = api.conversation(DEAL, deal.name)["mails"][0]
		self.assertEqual((got["scheduled"], got["can_change"], got["at"]), (True, False, conversations._at(later)))

	def test_taking_people_off_hands_it_to_who_is_left_then_to_the_inbox(self):
		deal = self.deal()
		frappe.set_user(MANAGER)
		api.assign([deal.name], CLERK)
		api.assign(json.dumps([deal.name]), OTHER)
		self.assertEqual(frappe.db.get_value(DEAL, deal.name, "deal_owner"), OTHER)
		self.assertEqual([p["user"] for p in api.unassign(deal.name, OTHER)], [CLERK])
		self.assertEqual(frappe.db.get_value(DEAL, deal.name, "deal_owner"), CLERK)
		self.assertEqual(api.unassign(deal.name), [])
		self.assertFalse(frappe.db.get_value(DEAL, deal.name, "deal_owner"))
		self.assertIn(deal.name, self.names("inbox"))

	def test_the_owner_stays_while_they_are_on_it(self):
		deal = self.deal()
		frappe.set_user(MANAGER)
		for person in (CLERK, OTHER, MANAGER, CLERK):   # the last: Take, by someone on it already
			api.assign([deal.name], person)
		api.unassign(deal.name, OTHER)
		self.assertEqual(frappe.db.get_value(DEAL, deal.name, "deal_owner"), CLERK)

	def test_only_remove_me_leaves_it_to_the_others_and_the_last_one_closes_it(self):
		from ffl_core.api.crm import close_deal
		from ffl_core.crm import deals, mail

		deal = self.deal()
		mail.share_with_team(DEAL, deal.name)   # as team mail's deals are: a Closed ToDo each, no assignment
		api.assign([deal.name], OTHER)
		api.assign([deal.name], CLERK)
		on = lambda: {p["user"] for p in conversations._people(conversations._assignees(frappe.db.get_value(DEAL, deal.name, "_assign")))}  # noqa: E731
		state = lambda: frappe.db.get_value(DEAL, deal.name, ["status", "deal_owner"])  # noqa: E731
		open_stage = state()[0]
		frappe.set_user(CLERK)
		self.assertEqual(close_deal(deal.name, only_me=True), open_stage)
		self.assertEqual((on(), state()), ({OTHER}, (open_stage, OTHER)))
		self.assertEqual(close_deal(deal.name, only_me=True), open_stage, "already off it: nothing closes")
		self.assertEqual((on(), state()), ({OTHER}, (open_stage, OTHER)))
		frappe.set_user(OTHER)
		self.assertEqual(close_deal(deal.name, only_me=True), deals.DONE)
		frappe.set_user("Administrator")
		deals.reopen(deal.name)
		self.assertEqual((on(), state()[1]), ({OTHER}, OTHER), "who left does not come back with it")

	def test_someone_assigned_again_while_it_was_closed_is_on_it_once(self):
		from ffl_core.api.crm import close_deal

		deal = self.deal()
		api.assign([deal.name], OTHER)
		api.assign([deal.name], CLERK)
		held = lambda: sorted(frappe.get_all("ToDo", filters={"reference_type": DEAL, "reference_name": deal.name,  # noqa: E731
			"status": "Open"}, pluck="allocated_to"))
		for again in (True, False):   # the second round: two marked ToDos of one person
			close_deal(deal.name)
			if again:
				api.assign([deal.name], CLERK)
			api.reopen(deal.name)
			self.assertEqual(held(), sorted([CLERK, OTHER]))
		frappe.set_user(CLERK)
		close_deal(deal.name, only_me=True)
		self.assertEqual(held(), [OTHER])

	def test_only_remove_me_is_refused_on_what_one_may_not_change(self):
		from ffl_core.api.crm import close_deal

		deal = self.deal()
		api.assign([deal.name], OTHER)
		frappe.set_user(CLERK)
		with self.assertRaises(frappe.PermissionError):
			close_deal(deal.name, only_me=True)

	def test_close_for_everyone_takes_it_off_everyone(self):
		from ffl_core.api.crm import close_deal
		from ffl_core.crm import deals

		deal = self.deal()
		api.assign([deal.name], OTHER)
		api.assign([deal.name], CLERK)
		frappe.set_user(CLERK)
		self.assertEqual(close_deal(deal.name), deals.DONE)
		self.assertFalse(frappe.db.exists("ToDo", {"reference_type": DEAL, "reference_name": deal.name, "status": "Open"}))

	def test_a_clerk_takes_everyone_off_what_only_their_assignment_showed_them(self):
		deal = self.deal()
		api.assign([deal.name], CLERK)
		api.assign([deal.name], OTHER)
		frappe.set_user(CLERK)
		self.assertEqual(api.unassign(deal.name), [])

	def test_only_staff_who_answer_customers_can_be_assigned(self):
		deal = self.deal()
		with self.assertRaises(frappe.ValidationError):
			api.assign([deal.name], STOCK)

	def test_comments_of_the_old_crm_show_with_the_notes(self):
		deal = self.deal()
		deal.add_comment("Comment", "Called, no answer")
		from ffl_core.api.crm import notes_add

		notes_add(DEAL, deal.name, "GP100 trade")
		self.assertEqual({n["text"] for n in api.conversation(DEAL, deal.name)["notes"]}, {"Called, no answer", "GP100 trade"})

	def test_every_note_shows_and_so_does_an_inquiry_that_is_no_mail(self):
		from ffl_core.api.crm import notes_add
		from ffl_core.crm import notes

		deal = self.deal()
		for i in range(notes.SHOWN + 2):
			notes_add(DEAL, deal.name, f"Note {i}")
		frappe.get_doc({"doctype": "FCRM Note", "title": "Website question", "content": "<p>Do you ship to Ohio?</p>",
			"reference_doctype": DEAL, "reference_docname": deal.name, notes.EVENT_FIELD: "evt-app-1"}).insert(ignore_permissions=True)
		got = [n["text"] for n in api.conversation(DEAL, deal.name)["notes"]]
		self.assertEqual(len(got), notes.SHOWN + 3)
		self.assertIn("Do you ship to Ohio?", got)


class TestOtherMail(CRMAppCase):
	def lead(self, category="Vendor"):
		name = _new_lead("crm-app-vendor@example.com", "Val Vendor", category=category)
		_mail(LEAD, name)
		return name

	def test_filed_and_unsorted_mail(self):
		filed, unsorted = self.lead(), self.lead(None)
		frappe.set_user(MANAGER)
		names = lambda category: [r["name"] for r in api.other_mail(category)["rows"]]  # noqa: E731
		self.assertIn(filed, names(""))
		self.assertIn(filed, names("Vendor"))
		self.assertNotIn(filed, names("unsorted"))
		self.assertIn(unsorted, names("unsorted"))
		self.assertNotIn(unsorted, names(""))
		api.file_mail(unsorted, "Dealer")
		self.assertIn(unsorted, names("Dealer"))
		with self.assertRaises(frappe.ValidationError):
			api.file_mail(unsorted, "No such category")

	def test_made_a_conversation(self):
		lead = self.lead()
		frappe.set_user(MANAGER)
		deal = api.make_conversation(lead, CLERK)
		self.assertEqual(frappe.db.get_value(DEAL, deal, ["lead", "deal_owner"]), (lead, CLERK))
		self.assertFalse(frappe.db.get_value(LEAD, lead, CATEGORY_FIELD))
		self.assertNotEqual(frappe.db.get_value(LEAD, lead, "status"), OTHER_MAIL)
		self.assertEqual(api.conversation(LEAD, lead), {"moved_to": deal})
		self.assertEqual(len(api.conversation(DEAL, deal)["mails"]), 1)   # the lead's mail shows on it
		self.assertEqual(api.make_conversation(lead), deal)   # a second click
		self.assertIn(deal, [c["name"] for c in api.search("Is the CZ here")["conversations"]])   # by that mail's subject

	def test_making_one_keeps_the_persons_session(self):
		lead = self.lead()
		frappe.db.set_value(LEAD, lead, "lead_owner", OTHER)
		frappe.set_user(MANAGER)
		frappe.session.data = frappe._dict(csrf_token="kept")
		frappe.session.sid = "a-sid"
		api.make_conversation(lead)
		self.assertEqual((frappe.session.user, frappe.session.sid, frappe.session.data), (MANAGER, "a-sid", {"csrf_token": "kept"}))


class TestPeople(CRMAppCase):
	def test_a_contact_with_their_conversations(self):
		deal = self.deal()
		contact = next(r.contact for r in deal.contacts)
		frappe.set_user(MANAGER)
		email = frappe.db.get_value("Contact", contact, "email_id")
		self.assertIn(contact, [p["name"] for p in api.people(email)["rows"]])
		self.assertIn(deal.name, [c["name"] for c in api.person(contact)["conversations"]])

	def test_the_store_card_is_for_who_may_read_a_deal_of_theirs(self):
		deal = self.deal()
		contact = next(r.contact for r in deal.contacts)
		_mode("On request")
		frappe.db.set_single_value(version.SETTINGS, "crm_pos_link", 1)
		card = {"flags": {}}
		with patch.object(conversations.deals, "customer_of", return_value="A Customer"), \
				patch.object(conversations.deal_customer, "about", return_value=card):
			frappe.set_user(MANAGER)
			self.assertEqual(api.person(contact)["customer"], card)
			frappe.set_user(CLERK)
			real = frappe.has_permission
			with patch.object(frappe, "has_permission",
					side_effect=lambda dt=None, *a, **k: dt not in ("Customer", "Sales Invoice") and real(dt, *a, **k)):
				self.assertIsNone(api.person(contact)["customer"])


class TestVersion(CRMAppCase):
	def test_a_link_opens_in_the_crm_its_reader_uses(self):
		_mode("On request")
		frappe.set_user(CLERK)
		self.assertEqual(version.link("/crm/deals/D 1#emails"), "/open-crm/deals/D 1#emails")
		self.assertEqual(version.destination("deals/D 1"), "/crm/deals/D%201")
		api.save_prefs({"version": "new"})
		self.assertEqual(version.destination("deals/D 1"), "/conversations/c/D%201")
		self.assertEqual(version.destination("leads/L1"), "/conversations/mail/L1")
		self.assertEqual(version.destination("tasks"), "/crm/tasks")   # no page of its own there
		self.assertEqual(version.destination("/evil.example"), "/crm/evil.example")
		api.save_prefs(json.dumps({"version": "old"}))
		self.assertEqual(version.destination("deals/D 1"), "/crm/deals/D%201")

	def test_off_sends_everyone_back_at_once(self):
		_mode("On by default")
		frappe.set_user(CLERK)
		self.assertTrue(version.uses_new())
		api.save_prefs({"version": "new"})
		_mode("Off")
		self.assertFalse(version.uses_new())
		self.assertEqual(version.link("/crm/deals/D1"), "/crm/deals/D1")
		self.assertEqual(version.destination("deals/D1"), "/crm/deals/D1")
		from ffl_core.www import conversations as page

		with self.assertRaises(frappe.Redirect):
			page.get_context(frappe._dict())
		self.assertEqual(frappe.local.flags.redirect_location, "/crm")

	def test_a_choice_that_is_none_is_refused_and_one_change_keeps_the_others(self):
		frappe.set_user(CLERK)
		api.save_prefs({"theme": "dark"})
		self.assertEqual(api.save_prefs({"order": "oldest"})["theme"], "dark")
		for bad in ({"theme": "pink"}, {"start": "https://example.com"}, {"other": "x"}):
			with self.assertRaises(frappe.ValidationError):
				api.save_prefs(bad)

	def test_the_page_needs_a_crm_role_and_its_build(self):
		from ffl_core.www import conversations as page

		_mode("On request")
		frappe.set_user("Guest")
		with self.assertRaises(frappe.Redirect):
			page.get_context(frappe._dict())
		self.assertTrue(frappe.local.flags.redirect_location.startswith("/login?redirect-to="))
		frappe.set_user(STOCK)
		with self.assertRaises(frappe.PermissionError):
			page.get_context(frappe._dict())
		frappe.set_user(CLERK)
		with patch.object(page, "_build", return_value=("/a.js", ["/a.css"])), patch.object(frappe.db, "commit"), \
				patch.object(frappe.db, "rollback"):
			context = page.get_context(frappe._dict())
		self.assertNotIn("<", context.boot)
		self.assertEqual(json.loads(context.boot)["user"]["user"], CLERK)

	def test_the_old_crm_menu_follows_the_switch(self):
		row = lambda: next(r for r in frappe.get_doc("FCRM Settings").dropdown_items if r.name1 == version.MENU_ITEM)  # noqa: E731
		_mode("Off")
		version.ensure_menu_item()
		self.assertTrue(row().hidden)
		_mode("On request")
		self.assertTrue(version.ensure_menu_item())
		self.assertFalse(row().hidden)
		self.assertFalse(version.ensure_menu_item())


class TestSettings(CRMAppCase):
	def test_a_manager_changes_them_and_a_clerk_does_not(self):
		frappe.set_user(MANAGER)
		got = api.save_settings({"own_domains": "Example.com\nexample.com", "crm_version": "On by default",
			"crm_mail_handlers": [{"user": CLERK, "handles": "Shipping"}, {"user": "", "handles": "nobody"}]})["values"]
		self.assertEqual((got["own_domains"], got["crm_version"]), ("example.com", "On by default"))
		self.assertEqual(got["crm_mail_handlers"], [{"user": CLERK, "handles": "Shipping"}])
		with self.assertRaises(frappe.ValidationError):
			api.save_settings({"name": "x"})
		frappe.set_user(CLERK)
		with self.assertRaises(frappe.PermissionError):
			api.save_settings({"own_domains": "x.com"})
		with self.assertRaises(frappe.PermissionError):
			api.settings()

	def test_the_team_addresses_are_a_system_managers(self):
		frappe.set_user(MANAGER)
		self.assertEqual(set(api.settings()["locked"]), {"team_addresses", "primary_team_address"})
		with self.assertRaises(frappe.PermissionError):
			api.save_settings({"primary_team_address": "sales@example.com"})
		frappe.set_user("Administrator")
		self.assertEqual(api.settings()["locked"], [])
