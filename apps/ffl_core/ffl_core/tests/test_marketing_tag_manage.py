"""Renaming, merging and deleting a whole marketing tag (ffl_core.api.marketing.manage_tag, marketing.tags.move):
both places Frappe keeps a tag, the order of a contact's tags, the campaigns and custom emails that name it,
the tags the POS reads by name, and who may do it."""
from __future__ import annotations

import frappe

from ffl_core.tests.http_methods import allowed_methods

from ffl_core.api import marketing as api
from ffl_core.marketing import CONTACT, campaigns, contacts, custom_emails, tags
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_campaign_support import make_campaign, slug
from ffl_core.tests.marketing_support import MarketingTestCase, address

MANAGER = "mkt-tagadmin-manager@example.com"
CLERK = "mkt-tagadmin-clerk@example.com"


def _contact(*with_tags: str) -> str:
	email = address("tagadmin")
	contacts.get_or_create(email)
	tags.add(email, *with_tags)
	return email


def _links(email: str) -> list[str]:
	return sorted(frappe.get_all("Tag Link", filters={"document_type": CONTACT, "document_name": email}, pluck="tag"))


def _custom_email(include: str = "", exclude: str = "") -> str:
	"""A custom automatic email row naming tags, written as the form stores them ("a, b")."""
	doc = frappe.get_doc({"doctype": custom_emails.DOCTYPE, "label": slug("ce"), "trigger": "Joined",
		"include_tags": include or None, "exclude_tags": exclude or None})
	doc.name = slug("ce")
	doc.db_insert()
	return doc.name


class TestMove(MarketingTestCase):
	def test_rename_keeps_the_place_in_each_contacts_tags_and_both_stores(self):
		old, new = slug("old"), slug("new")
		a, b = _contact("x-1", old, "y-2"), _contact(old)
		self.assertEqual(tags.move(old, new), sorted([a, b]))
		self.assertEqual(tags.of(a), ["x-1", new, "y-2"])
		self.assertEqual(tags.of(b), [new])
		self.assertEqual((_links(a), _links(b)), (sorted(["x-1", new, "y-2"]), [new]))
		self.assertEqual(tags.contacts_with(old), [])

	def test_merge_leaves_one_link_on_a_contact_that_had_both(self):
		old, new = slug("old"), slug("new")
		both, only_old, only_new = _contact(new, old), _contact(old), _contact(new)
		tags.move(old, new)
		self.assertEqual(tags.of(both), [new])
		self.assertEqual(_links(both), [new])
		self.assertEqual(tags.contacts_with(new), sorted([both, only_old, only_new]))

	def test_delete_takes_it_off_everyone_and_nothing_else(self):
		old = slug("old")
		a = _contact("keep-1", old)
		elsewhere = slug("other")
		tags.add(_contact(elsewhere), elsewhere)
		self.assertEqual(tags.move(old), [a])
		self.assertEqual((tags.of(a), _links(a)), (["keep-1"], ["keep-1"]))
		self.assertEqual(len(tags.contacts_with(elsewhere)), 1)

	def test_a_tag_nobody_has_changes_nothing(self):
		self.assertEqual(tags.move(slug("none"), slug("new")), [])


class TestManageTag(MarketingTestCase):
	def test_rename_carries_the_campaigns_not_yet_sent_and_the_custom_emails(self):
		old, new = slug("old"), slug("new")
		_contact(old)
		draft = make_campaign(tag=f"{old},other-1", exclude_tags="other-2")
		sent = make_campaign(tag=old)
		frappe.db.set_value(campaigns.CAMPAIGN, sent.name, "status", campaigns.DONE)
		custom = _custom_email(include=f"other-1, {old}")
		out = api.manage_tag(old, new)
		self.assertEqual((out["tag"], out["to"], out["contacts"]), (old, new, 1))
		self.assertEqual(out["campaigns"], [draft.name])
		self.assertEqual(out["custom_emails"], [custom])
		self.assertEqual(frappe.db.get_value(campaigns.CAMPAIGN, draft.name, ["include_tags", "exclude_tags"]),
			(f"{new},other-1", "other-2"))
		self.assertEqual(frappe.db.get_value(campaigns.CAMPAIGN, sent.name, "include_tags"), old, "a sent campaign is history")
		self.assertEqual(frappe.db.get_value(custom_emails.DOCTYPE, custom, "include_tags"), f"other-1, {new}")

	def test_merging_into_a_tag_a_campaign_already_names_does_not_name_it_twice(self):
		old, new = slug("old"), slug("new")
		_contact(old)
		draft = make_campaign(tag=f"{new},{old}")
		api.manage_tag(old, new)
		self.assertEqual(frappe.db.get_value(campaigns.CAMPAIGN, draft.name, "include_tags"), new)

	def test_delete_is_refused_while_a_campaign_or_custom_email_names_it(self):
		old = slug("old")
		a = _contact(old)
		draft = make_campaign(tag=old)
		with self.assertRaises(frappe.ValidationError):
			api.manage_tag(old)
		frappe.db.set_value(campaigns.CAMPAIGN, draft.name, "status", campaigns.CANCELLED)
		_custom_email(exclude=old)
		with self.assertRaises(frappe.ValidationError):
			api.manage_tag(old)
		self.assertEqual(tags.of(a), [old])

	def test_a_campaign_past_its_draft_keeps_its_tag(self):
		old = slug("old")
		a = _contact(old)
		for status in (campaigns.SCHEDULED, campaigns.SENDING, campaigns.PAUSED):
			doc = make_campaign(tag=old)
			frappe.db.set_value(campaigns.CAMPAIGN, doc.name, "status", status)
			with self.assertRaises(frappe.ValidationError, msg=status):
				api.manage_tag(old, slug("new"))
			frappe.db.set_value(campaigns.CAMPAIGN, doc.name, "status", campaigns.CANCELLED)
		self.assertEqual(tags.of(a), [old])

	def test_a_merge_that_would_include_and_exclude_one_tag_is_refused(self):
		old, new = slug("old"), slug("new")
		a = _contact(old)
		_custom_email(include=old, exclude=new)
		with self.assertRaises(frappe.ValidationError):
			api.manage_tag(old, new)
		self.assertEqual(tags.of(a), [old])

	def test_delete(self):
		old = slug("old")
		a = _contact(old, "keep-1")
		self.assertEqual(api.manage_tag(old)["contacts"], 1)
		self.assertEqual(tags.of(a), ["keep-1"])

	def test_the_tags_the_pos_reads_cannot_be_renamed_or_deleted_but_can_be_merged_into(self):
		for fixed in tags.FIXED:
			with self.assertRaises(frappe.ValidationError):
				api.manage_tag(fixed, slug("new"))
			with self.assertRaises(frappe.ValidationError):
				api.manage_tag(fixed)
		old = slug("old")
		a = _contact(old)
		api.manage_tag(old, tags.IN_STORE)
		self.assertEqual(tags.of(a), [tags.IN_STORE])

	def test_bad_input_is_refused(self):
		old = slug("old")
		a = _contact(old)
		for args in ((old, old), (old, "Not A Tag"), (old, " "), (old, tags.WELCOMED), ("", None), (slug("nobody"), None)):
			with self.assertRaises(frappe.ValidationError):
				api.manage_tag(*args)
		self.assertEqual(tags.of(a), [old])

	def test_only_a_manager_may(self):
		user(CLERK, "Marketing User")
		user(MANAGER, "Sales Manager")
		old = slug("old")
		a = _contact(old)
		frappe.set_user(CLERK)
		try:
			with self.assertRaises(frappe.PermissionError):
				api.manage_tag(old)
			frappe.set_user(MANAGER)
			api.manage_tag(old, slug("new"))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(tags.contacts_with(old), [])
		self.assertEqual(len(tags.of(a)), 1)

	def test_post_only(self):
		self.assertIn(api.manage_tag, frappe.whitelisted)
		self.assertEqual(allowed_methods(api.manage_tag), ["POST"])
