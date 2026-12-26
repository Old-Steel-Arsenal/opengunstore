"""One place for every customer: a customer's mail is a deal, a returning customer goes back to their owner,
a deal staff closed (Done) opens again on the customer's next mail, and a customer nobody claims goes to
the default assignee. Real documents and real mail pulls."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from ffl_core.api import crm as crm_api
from ffl_core.crm import assignments, conversations, deals, mail, setup
from ffl_core.tests.crm_support import user
from ffl_core.tests.test_crm_team_mail import (
	INFO, SALES, TeamMailCase, _assignees, _customer_contact, _pull, _raw, _settings, _stored,
)

OWNER = "crm-inbox-owner@example.com"
JACK = "crm-inbox-default@example.com"
CLERK_CLOSE = "crm-inbox-clerk@example.com"
_uid = [500]


def _file(raw: bytes) -> dict:
	_uid[0] += 1
	# Frappe copies a customer's mail to the people on an owned record; the test site has no outgoing account.
	with patch("frappe.core.doctype.communication.communication.Communication.send_email"):
		_pull(INFO, (raw, _uid[0]))
	[kept] = _stored(raw)
	return kept


def _deal_of(contact: str, owner: str | None = None, status: str = "New") -> str:
	doc = frappe.new_doc("CRM Deal")
	doc.status = status
	doc.deal_owner = owner
	doc.append("contacts", {"contact": contact, "is_primary": 1})
	return doc.insert(ignore_permissions=True).name


class TestOnePlace(TeamMailCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(OWNER, "Sales User")
		setup.ensure_done_status()

	def test_a_strangers_team_mail_is_a_shared_deal_its_lead_converted(self):
		kept = _file(_raw("Pat Stranger <pat-stranger@example.org>", SALES))
		self.assertEqual(kept.reference_doctype, "CRM Lead")   # where Frappe filed the mail; the deal shows it
		doctype, deal = mail._lead_or_its_deal(kept.reference_name)
		self.assertEqual(doctype, "CRM Deal")
		self.assertEqual(frappe.db.get_value("CRM Deal", deal, ["lead_name", "deal_owner"]), ("Pat Stranger", None))
		self.assertTrue(_assignees("CRM Deal", deal), "the team's, as the lead was")
		again = _file(_raw("Pat Stranger <pat-stranger@example.org>", SALES))
		self.assertEqual(mail._lead_or_its_deal(again.reference_name), ("CRM Deal", deal), "one conversation")
		self.assertNoPullErrors()

	def test_a_returning_customer_goes_to_whoever_had_them_last(self):
		contact = _customer_contact("back-again@example.org")
		won = _deal_of(contact, owner=OWNER, status="Won")
		kept = _file(_raw("back-again@example.org", SALES))
		self.assertEqual(kept.reference_doctype, "CRM Deal")
		self.assertNotEqual(kept.reference_name, won)
		self.assertEqual(frappe.db.get_value("CRM Deal", kept.reference_name, "deal_owner"), OWNER)

	def test_a_customer_with_no_earlier_owner_stays_unowned(self):
		_customer_contact("never-owned@example.org")
		kept = _file(_raw("never-owned@example.org", SALES))
		self.assertIsNone(frappe.db.get_value("CRM Deal", kept.reference_name, "deal_owner"))

	def test_a_done_deal_opens_again_on_the_customers_mail_with_its_owner(self):
		contact = _customer_contact("done-then-back@example.org")
		deal = _deal_of(contact, owner=OWNER, status="Talking")
		frappe.db.set_value("CRM Deal", deal, "status", deals.DONE)
		kept = _file(_raw("done-then-back@example.org", SALES))
		self.assertEqual((kept.reference_doctype, kept.reference_name), ("CRM Deal", deal), "the same conversation")
		self.assertEqual(frappe.db.get_value("CRM Deal", deal, ["status", "deal_owner"]), ("Talking", OWNER))


class TestProspectWritesAgain(TeamMailCase):
	"""Someone who is no Customer: their lead became a deal with their first mail, and stays converted."""

	SENDER = "Pam Prospect <pam-prospect@example.org>"

	def setUp(self):
		super().setUp()
		user(OWNER, "Sales User")
		setup.ensure_done_status()
		for switch in setup.FOLLOW_UP_SWITCHES:
			frappe.db.set_single_value(setup.FCRM_SETTINGS, switch, 1)
		self.lead = _file(_raw(self.SENDER, SALES)).reference_name
		self.deal = mail._lead_or_its_deal(self.lead)[1]

	def _answered(self, **values) -> None:
		frappe.db.set_value("CRM Deal", self.deal, {"communication_status": "Replied", **values})

	def _in_inbox(self, deal: str) -> bool:
		return bool(frappe.get_list("CRM Deal", filters=[*conversations._view_filters("inbox"), ["name", "=", deal]]))

	def test_a_new_mail_on_an_open_deal_waits_in_the_inbox_again(self):
		self._answered(status="Talking")
		self.assertFalse(self._in_inbox(self.deal))
		_file(_raw(self.SENDER, SALES))
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "communication_status"), "Open")
		self.assertTrue(self._in_inbox(self.deal))
		self.assertNoPullErrors()

	def test_a_new_mail_on_a_done_deal_opens_it_and_waits(self):
		self._answered(status=deals.DONE)
		_file(_raw(self.SENDER, SALES))
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), "Talking")
		self.assertTrue(self._in_inbox(self.deal))

	def test_after_a_won_or_lost_deal_the_next_mail_is_a_new_deal_and_the_one_after_joins_it(self):
		for status in ("Lost", "Won"):
			with self.subTest(status):
				frappe.db.set_value("CRM Deal", self.deal, {"status": status, "communication_status": "Replied"})
				kept = _file(_raw(self.SENDER, SALES))
				self.assertEqual(kept.reference_doctype, "CRM Deal")
				self.assertNotEqual(kept.reference_name, self.deal)
				self.assertTrue(self._in_inbox(kept.reference_name))
				self.assertTrue(_assignees("CRM Deal", kept.reference_name), "team mail: shared with the team")
				self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), status, "the closed deal stays closed")
				again = _file(_raw(self.SENDER, SALES))
				self.assertEqual(again.reference_name, kept.reference_name, "one conversation")
				self.assertNoPullErrors()
				self.deal = kept.reference_name

	def test_the_new_deal_goes_to_whoever_had_them_last(self):
		self._answered(status="Lost", deal_owner=OWNER)
		kept = _file(_raw(self.SENDER, SALES))
		self.assertEqual(frappe.db.get_value("CRM Deal", kept.reference_name, "deal_owner"), OWNER)

	def test_an_older_mail_filed_late_does_not_change_who_waits(self):
		self._answered()
		frappe.get_doc({"doctype": "Communication", "communication_type": "Communication", "communication_medium": "Email",
			"sent_or_received": "Sent", "subject": "Yes", "sender": SALES, "recipients": "pam-prospect@example.org",
			"reference_doctype": "CRM Deal", "reference_name": self.deal}).insert(ignore_permissions=True)
		first = frappe.get_doc("Communication", {"reference_doctype": "CRM Lead", "reference_name": self.lead})
		first.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "communication_status"), "Replied")


class TestClose(TeamMailCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(OWNER, "Sales User")
		setup.ensure_done_status()

	def setUp(self):
		super().setUp()
		self.deal = _deal_of(_customer_contact("close-me@example.org"), owner=OWNER, status="Talking")

	def test_close_makes_it_done_and_takes_it_off_my_tasks(self):
		self.assertTrue(frappe.db.exists("ToDo", {"reference_name": self.deal, "allocated_to": OWNER, "status": "Open"}))
		frappe.set_user(OWNER)
		try:
			self.assertEqual(crm_api.close_deal(self.deal), deals.DONE)
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), deals.DONE)
		self.assertFalse(frappe.db.exists("ToDo", {"reference_name": self.deal, "status": "Open"}))
		deals.reopen(self.deal)
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), "Talking")
		self.assertTrue(frappe.db.exists("ToDo", {"reference_name": self.deal, "allocated_to": OWNER, "status": "Open"}),
			"back on the owner's list")

	def test_anyone_closes_a_conversation_nobody_took_and_the_customers_mail_opens_it(self):
		contact = _customer_contact("not-worth-it@example.org")
		deal = _deal_of(contact)
		mail.share_with_team("CRM Deal", deal)   # as team mail's deals are
		frappe.set_user(OWNER)
		try:
			self.assertEqual(crm_api.close_deal(deal), deals.DONE)
		finally:
			frappe.set_user("Administrator")
		kept = _file(_raw("not-worth-it@example.org", SALES))
		self.assertEqual((kept.reference_name, frappe.db.get_value("CRM Deal", deal, "status")), (deal, "Talking"))

	def test_an_autoreply_does_not_open_a_closed_conversation(self):
		frappe.db.set_value("CRM Deal", self.deal, "status", deals.DONE)
		raw = _raw("close-me@example.org", SALES).replace(b"Subject: ", b"Subject: Automatic reply: ", 1)
		kept = _file(raw)
		self.assertEqual((kept.reference_name, frappe.db.get_value("CRM Deal", self.deal, "status")), (self.deal, deals.DONE))

	def test_a_won_deal_is_not_closed(self):
		frappe.db.set_value("CRM Deal", self.deal, "status", "Won")
		with self.assertRaises(frappe.ValidationError):
			crm_api.close_deal(self.deal)
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), "Won")

	def test_done_sits_after_the_ongoing_stages_and_is_on_hold(self):
		stages = frappe.get_all(setup.STATUS, fields=["name", "type"], order_by="position asc")
		names = [s.name for s in stages]
		self.assertLess(names.index("Quoted"), names.index(deals.DONE))
		self.assertLess(names.index(deals.DONE), names.index("Won"))
		self.assertEqual(frappe.db.get_value(setup.STATUS, deals.DONE, "type"), deals.DONE_TYPE)

	def test_close_on_the_selected_rows_closes_each_and_passes_over_what_it_cannot(self):
		other = _deal_of(_customer_contact("close-me-too@example.org"), owner=OWNER, status="Talking")
		won = _deal_of(_customer_contact("already-won@example.org"), owner=OWNER, status="Talking")
		frappe.db.set_value("CRM Deal", won, "status", "Won")
		frappe.set_user(OWNER)
		try:
			done = crm_api.close_deals(frappe.as_json([self.deal, other, won, self.deal, "CRM-DEAL-NONE"]))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(done["closed"], 2)
		self.assertEqual([s["name"] for s in done["skipped"]], [won, "CRM-DEAL-NONE"])
		self.assertEqual([frappe.db.get_value("CRM Deal", d, "status") for d in (self.deal, other, won)],
			[deals.DONE, deals.DONE, "Won"])

	def test_close_on_rows_is_refused_past_the_limit_and_on_a_deal_one_may_not_change(self):
		with self.assertRaises(frappe.ValidationError):
			crm_api.close_deals([f"CRM-DEAL-{i}" for i in range(crm_api.CLOSE_LIMIT + 1)])
		user(CLERK_CLOSE, "Sales User")
		frappe.set_user(CLERK_CLOSE)
		try:
			done = crm_api.close_deals([self.deal])
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(done["closed"], 0)
		self.assertEqual(frappe.db.get_value("CRM Deal", self.deal, "status"), "Talking")

	def test_close_is_offered_on_the_deal_lists(self):
		script = frappe.db.get_value("CRM Form Script", setup.DEAL_LIST_CLOSE_SCRIPT, ["dt", "view", "enabled", "script"],
			as_dict=True)
		self.assertEqual((script.dt, script.view, script.enabled), ("CRM Deal", "List", 1))
		self.assertIn("ffl_core.api.crm.close_deals", script.script)

	def test_the_close_button_is_on_the_deal_page(self):
		script = frappe.db.get_value("CRM Form Script", setup.DEAL_CLOSE_SCRIPT, ["dt", "enabled", "script"], as_dict=True)
		self.assertEqual((script.dt, script.enabled), ("CRM Deal", 1))
		self.assertIn("ffl_core.api.crm.close_deal", script.script)


class TestUnclaimed(TeamMailCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(JACK, "Sales User")

	def setUp(self):
		super().setUp()
		self.old = _deal_of(_customer_contact("waited-long@example.org"))
		self.new = _deal_of(_customer_contact("just-wrote@example.org"))
		frappe.db.set_value("CRM Deal", self.old, {"communication_status": "Open",
			"awaiting_reply_since": add_to_date(now_datetime(), hours=-3)})
		frappe.db.set_value("CRM Deal", self.new, {"communication_status": "Open",
			"awaiting_reply_since": add_to_date(now_datetime(), minutes=-30)})

	def test_nothing_without_a_default_assignee(self):
		_settings(crm_default_assignee=None)
		self.assertEqual(assignments.assign_unclaimed(), [])

	def test_a_customer_waiting_two_hours_goes_to_the_default_assignee(self):
		_settings(crm_default_assignee=JACK)
		done = assignments.assign_unclaimed()
		self.assertIn(("CRM Deal", self.old), done)
		self.assertNotIn(("CRM Deal", self.new), done)
		self.assertEqual(frappe.db.get_value("CRM Deal", self.old, "deal_owner"), JACK)
		self.assertIsNone(frappe.db.get_value("CRM Deal", self.new, "deal_owner"))
		self.assertNotIn(("CRM Deal", self.old), assignments.assign_unclaimed(), "once")

	def test_a_record_nobody_wrote_to_is_not_waiting(self):
		quiet = _deal_of(_customer_contact("never-wrote@example.org"))
		frappe.db.set_value("CRM Deal", quiet, {"communication_status": "Open", "awaiting_reply_since": None})
		_settings(crm_default_assignee=JACK)
		self.assertNotIn(("CRM Deal", quiet), assignments.assign_unclaimed())
		self.assertIsNone(frappe.db.get_value("CRM Deal", quiet, "deal_owner"))

	def test_a_done_deal_is_not_assigned(self):
		setup.ensure_done_status()
		frappe.db.set_value("CRM Deal", self.old, "status", deals.DONE)
		_settings(crm_default_assignee=JACK)
		self.assertNotIn(("CRM Deal", self.old), assignments.assign_unclaimed())


class TestOpenLeads(TeamMailCase):
	def test_open_leads_become_deals_dry_run_first(self):
		lead = mail._new_lead("old-lead@example.org", "Old Lead")
		other = mail._new_lead("vendor@example.org", "Vendor", "Vendor")
		closed = mail._new_lead("junk@example.org", "Junk")
		frappe.db.set_value("CRM Lead", closed, "status", "Junk")
		report = mail.convert_open_leads()
		self.assertTrue(report["dry_run"])
		listed = {r["lead"] for r in report["converted"]}
		self.assertIn(lead, listed)
		self.assertNotIn(other, listed)
		self.assertNotIn(closed, listed)
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "converted"), 0, "a dry run changes nothing")
		report = mail.convert_open_leads(dry_run=0)
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "converted"), 1)
		self.assertTrue(frappe.db.exists("CRM Deal", {"lead": lead}))
		self.assertEqual(frappe.db.get_value("CRM Lead", other, "converted"), 0)
		self.assertNotIn(lead, {r["lead"] for r in mail.convert_open_leads(dry_run=0)["converted"]}, "once")


class TestDisplayNames(TeamMailCase):
	def test_deals_and_leads_read_as_conversations_and_unsorted_once(self):
		frappe.db.delete("Translation", {"source_text": ["in", list(setup.DISPLAY_NAMES)]})
		frappe.db.set_global(setup.DISPLAY_NAMES_FLAG, "")
		self.assertTrue(setup.ensure_display_names())
		self.assertEqual(frappe.db.get_value("Translation", {"language": "en", "source_text": "Deals"}, "translated_text"),
			"Conversations")
		self.assertEqual(frappe.db.get_value("Translation", {"language": "en", "source_text": "Leads"}, "translated_text"),
			"Unsorted")
		frappe.db.delete("Translation", {"source_text": "Deals"})
		self.assertEqual(setup.ensure_display_names(), [], "a manager's change stands")
		self.assertFalse(frappe.db.exists("Translation", {"source_text": "Deals"}))

	def test_the_inbox_columns_name_owner_and_wait(self):
		columns = setup._inbox_columns()["columns"]
		self.assertEqual([c["key"] for c in columns][:3], ["lead_name", "deal_owner", setup.WAITING])
