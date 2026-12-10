"""Importing a batch of contacts and the list at a glance (ffl_core.marketing.lists, and their endpoints in
ffl_core.api.marketing): a dry run writes nothing and reports what the real run then does, a suppressed
contact is never touched, consent is recorded only when a channel is given. Real documents."""
from __future__ import annotations

import frappe

from ffl_core.api import marketing as api
from ffl_core.marketing import CONTACT, EVENT, campaigns, lists, tags
from ffl_core.marketing.contacts import (BOUNCED, COMPLAINED, IMPORTED, NOT_SUBSCRIBED, STATUSES, SUBSCRIBED, UNSUBSCRIBED)
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_campaign_support import CampaignTestCase, audience, confirm_and_send, make_campaign, slug
from ffl_core.tests.marketing_mail_support import contact
from ffl_core.tests.marketing_support import address, events_of, status_of

STAFF = "mkt-list-staff@example.com"
MANAGER = "mkt-list-manager@example.com"


def _counts() -> tuple[int, int, int]:
	return frappe.db.count(CONTACT), frappe.db.count(EVENT), frappe.db.count("Tag Link", {"document_type": CONTACT})


class TestImport(CampaignTestCase):
	def setUp(self):
		super().setUp()
		self.tag = slug("show")
		self.new = [address("new"), address("new")]
		self.plain = contact(NOT_SUBSCRIBED)
		self.subscribed = contact(SUBSCRIBED, first_name="Kept")
		self.suppressed = {status: contact(status, first_name="Gone") for status in (UNSUBSCRIBED, BOUNCED, COMPLAINED)}
		tags.add(self.subscribed, self.tag)
		self.rows = [
			{"email": f" {self.new[0].upper()} ", "first_name": "Ann", "last_name": "Lee"},
			{"email": self.new[1]},
			{"email": self.new[0], "first_name": "Twice"},
			{"email": "not an address"}, {"first_name": "No address"},
			{"email": self.plain, "first_name": "Filled"},
			{"email": self.subscribed, "first_name": "Not overwritten"},
			*({"email": email, "first_name": "Back", "last_name": "Again"} for email in self.suppressed.values()),
		]
		self.expected = {"rows": 10, "created": 2, "existing": 2, "subscribed": 3, "already_subscribed": 1,
			"left_not_subscribed": 0, "kept_suppressed": 3, "unchanged": 0, "suppressed": list(self.suppressed.values()),
			"invalid": ["not an address", ""], "duplicates": [self.new[0]], "tagged": {self.tag: 3, "vip": 4}}

	def _import(self, write: bool) -> dict:
		return lists.import_contacts(self.rows, tag_names=[self.tag, "vip"], consent_channel="gun show sheet", source="show-2026",
			write=write)

	def test_a_dry_run_writes_nothing_and_reports_what_the_real_run_does(self):
		before = _counts()
		dry = self._import(write=False)
		self.assertEqual(dry, {"dry_run": True, **self.expected})
		self.assertEqual(_counts(), before)
		self.assertFalse(frappe.db.exists(CONTACT, self.new[0]))
		self.assertEqual(status_of(self.plain), NOT_SUBSCRIBED)
		real = self._import(write=True)
		self.assertEqual(real, {"dry_run": False, **self.expected})

	def test_what_the_real_run_writes(self):
		self._import(write=True)
		ann = frappe.db.get_value(CONTACT, self.new[0], ["status", "first_name", "last_name", "source", "consent_channel"], as_dict=True)
		self.assertEqual(ann, {"status": SUBSCRIBED, "first_name": "Ann", "last_name": "Lee", "source": "import:show-2026",
			"consent_channel": "gun show sheet"})
		self.assertEqual(tags.of(self.new[1]), [self.tag, "vip"])
		self.assertEqual([e.kind for e in events_of(self.new[0])], [SUBSCRIBED, IMPORTED])
		imported = frappe.parse_json(events_of(self.new[0], IMPORTED)[0].detail)
		self.assertEqual((imported["source"], imported["tags"], imported["consent_channel"], imported["by"]),
			("import:show-2026", [self.tag, "vip"], "gun show sheet", "Administrator"))
		self.assertEqual(frappe.db.get_value(CONTACT, self.plain, ["status", "first_name"]), (SUBSCRIBED, "Filled"))
		kept = frappe.db.get_value(CONTACT, self.subscribed, ["first_name", "consent_channel"])
		self.assertEqual(kept, ("Kept", "test"), "a name is never overwritten and a consent on file is kept")
		self.assertEqual(tags.of(self.subscribed), [self.tag, "vip"])

	def test_a_suppressed_contact_is_not_brought_back_or_touched(self):
		before = {email: (events_of(email), frappe.db.get_value(CONTACT, email, "modified")) for email in self.suppressed.values()}
		self._import(write=True)
		for status, email in self.suppressed.items():
			with self.subTest(status=status):
				self.assertEqual(frappe.db.get_value(CONTACT, email, ["status", "first_name", "last_name"]), (status, "Gone", None))
				self.assertEqual(tags.of(email), [])
				self.assertEqual((events_of(email), frappe.db.get_value(CONTACT, email, "modified")), before[email])
				self.assertTrue(frappe.db.exists("Email Unsubscribe", {"email": email, "reference_name": email}))

	def test_running_it_again_changes_nothing(self):
		self._import(write=True)
		before = _counts()
		again = self._import(write=True)
		self.assertEqual((again["created"], again["existing"], again["subscribed"], again["already_subscribed"], again["unchanged"],
			again["tagged"]), (0, 4, 0, 4, 4, {}))
		self.assertEqual(_counts(), before)

	def test_without_a_consent_channel_nobody_is_subscribed(self):
		out = lists.import_contacts([{"email": self.new[0]}, {"email": self.plain}, {"email": self.subscribed}],
			tag_names=["vip"], write=True)
		self.assertEqual((out["created"], out["subscribed"], out["left_not_subscribed"], out["already_subscribed"]), (1, 0, 2, 1))
		self.assertEqual((status_of(self.new[0]), status_of(self.plain)), (NOT_SUBSCRIBED, NOT_SUBSCRIBED))
		self.assertEqual(frappe.db.get_value(CONTACT, self.new[0], "source"), "import")
		self.assertEqual(tags.of(self.new[0]), ["vip"])

	def test_an_imported_contact_is_in_a_campaigns_audience_and_a_suppressed_one_is_not(self):
		self._import(write=True)
		doc = make_campaign(tag=self.tag)
		self.assertEqual(campaigns.pending(doc, 100), sorted([*self.new, self.plain, self.subscribed]))

	def test_too_many_rows_or_not_a_list(self):
		for bad in ([{"email": address()}] * (lists.MAX_ROWS + 1), {"email": address()}, None):
			with self.assertRaises(frappe.ValidationError):
				lists.import_contacts(bad, write=True)


class TestImportEndpoint(CampaignTestCase):
	def test_it_is_a_dry_run_unless_told_otherwise_and_a_managers_to_run(self):
		email = address("new")
		user(MANAGER, "Sales Manager")
		user(STAFF, "Marketing User")
		frappe.set_user(STAFF)
		self.addCleanup(frappe.set_user, "Administrator")
		with self.assertRaises(frappe.PermissionError):
			api.import_contacts([email], dry_run=0)
		frappe.set_user(MANAGER)
		for dry in (1, "1", True, None, "yes"):
			with self.subTest(dry=dry):
				out = api.import_contacts(frappe.as_json([{"email": email}]), tags="vip, show", consent_channel="phone", dry_run=dry)
				self.assertEqual((out["dry_run"], out["created"], out["tagged"]), (True, 1, {"show": 1, "vip": 1}))
				self.assertFalse(frappe.db.exists(CONTACT, email))
		self.assertEqual(api.import_contacts([email], dry_run=True)["created"], 1, "a plain list of addresses works")
		out = api.import_contacts([{"email": email}], tags=["vip"], consent_channel="phone", dry_run="0")
		self.assertEqual((out["dry_run"], out["subscribed"]), (False, 1))
		self.assertEqual(status_of(email), SUBSCRIBED)
		self.assertIn(MANAGER, events_of(email, SUBSCRIBED)[0].detail)
		with self.assertRaises(frappe.ValidationError):
			api.import_contacts([email], tags=["Not A Tag"], dry_run=0)


class TestOverview(CampaignTestCase):
	def test_the_numbers(self):
		before = lists.overview()
		self.assertEqual(set(before["contacts"]), {*STATUSES, "total"})
		tag = slug("tag")
		emails = audience(tag, 3)
		audience(tag, 2, UNSUBSCRIBED)
		contact(BOUNCED)
		doc = make_campaign(tag=tag)
		confirm_and_send(doc)
		campaigns.tick()
		after = api.overview()
		grew = {status: after["contacts"][status] - before["contacts"][status] for status in (*STATUSES, "total")}
		self.assertEqual(grew, {NOT_SUBSCRIBED: 0, SUBSCRIBED: 3, UNSUBSCRIBED: 2, BOUNCED: 1, COMPLAINED: 0, "total": 6})
		self.assertEqual(sum(after["contacts"][status] for status in STATUSES), after["contacts"]["total"])
		self.assertIn({"tag": tag, "contacts": 5, "subscribed": 3}, after["tags"])
		latest = after["campaigns"][0]
		self.assertEqual((latest["campaign"], latest["status"], latest["stats"]["sent"]), (doc.name, campaigns.DONE, 3))
		self.assertIsNone(after["cannot_send"])
		self.assertEqual(len(api.overview(campaigns=1)["campaigns"]), 1)
		self.assertEqual(len(emails), 3)

	def test_it_says_why_a_campaign_would_not_go_out(self):
		from ffl_core.marketing import SETTINGS

		self.set_single(SETTINGS, "sns_topic_arn", None)
		self.assertIn("SNS topic ARN", api.overview()["cannot_send"])
