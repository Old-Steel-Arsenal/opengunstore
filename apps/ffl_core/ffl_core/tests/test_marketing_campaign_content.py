"""Marketing campaigns that carry a kind of content checked when they are sent (``campaigns.Content``),
and campaigns whose links are never tracked links (``direct_links``). Real campaigns, contacts and queue
rows; the kind of content registered here is a stand-in with a switchable answer."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from ffl_core.marketing import SETTINGS, campaigns, mailer
from ffl_core.marketing.campaigns import DRAFT, PAUSED, SENDING
from ffl_core.marketing.contacts import SENT, SUBSCRIBED
from ffl_core.tests.marketing_campaign_support import (SAMPLE, CampaignTestCase, audience, confirm_and_send, make_campaign,
	make_template, slug, status_of_campaign)
from ffl_core.tests.marketing_mail_support import contact, html_of, queue_rows
from ffl_core.tests.marketing_support import events_of

CAMPAIGN = "Marketing Campaign"
KIND = "test-kind"
CLICK = "ffl_core.marketing.track.click"


def with_origin(tag: str, **origin):
	"""A draft made by code that names its kind of content (and its links) as it makes it."""
	doc = frappe.get_doc({"doctype": CAMPAIGN, "key": slug("camp"), "template": make_template().name,
		"variables": frappe.as_json(SAMPLE), "include_tags": tag})
	doc.flags.origin = origin
	return doc.insert()


def _doc(name: str):
	return frappe.get_doc(CAMPAIGN, name)


class _Content(CampaignTestCase):
	"""A registered kind whose ``problem`` answers ``self.reason`` and whose ``started`` calls are kept."""

	def setUp(self):
		super().setUp()
		self.reason, self.started = None, []
		kind = campaigns.Content(problem=lambda doc: self.reason, started=lambda doc: self.started.append((doc.name, doc.status)))
		registered = patch.dict(campaigns._CONTENT, {KIND: kind})
		registered.start()
		self.addCleanup(registered.stop)


class TestTheKindOfContent(_Content):

	def test_a_campaign_without_a_kind_is_asked_nothing(self):
		tag = slug("tag")
		doc = make_campaign(tag=tag)
		audience(tag, 1)
		self.reason = "Never asked."
		self.assertIsNone(campaigns.preview(doc)["cannot_send"])
		confirm_and_send(doc)
		self.assertEqual(status_of_campaign(doc.name), SENDING)
		self.assertEqual(self.started, [])

	def test_the_preview_says_why_it_cannot_be_sent_and_the_send_is_refused_with_it(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		emails = audience(tag, 2)
		self.reason = "The website did not answer."
		preview = campaigns.preview(_doc(doc.name))
		self.assertEqual(preview["cannot_send"], "The website did not answer.")
		with self.assertRaises(frappe.ValidationError) as refused:
			campaigns.send(doc.name, preview["confirm"])
		self.assertIn("The website did not answer.", str(refused.exception))
		self.assertEqual(status_of_campaign(doc.name), DRAFT)
		self.assertEqual(self.started, [])
		self.assertEqual([queue_rows(email) for email in emails], [[], []])

	def test_a_schedule_is_refused_with_it_too(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		audience(tag, 1)
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", add_to_date(now_datetime(), days=1))
		self.reason = "Not at a later time."
		with self.assertRaises(frappe.ValidationError):
			campaigns.schedule(doc.name, campaigns.preview(_doc(doc.name))["confirm"])
		self.assertEqual(status_of_campaign(doc.name), DRAFT)

	def test_a_reason_is_shown_as_text(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		audience(tag, 1)
		self.reason = "<b>Bold</b> & Co is sold."
		with self.assertRaises(frappe.ValidationError) as refused:
			campaigns.send(doc.name, campaigns.preview(_doc(doc.name))["confirm"])
		self.assertIn("&lt;b&gt;Bold&lt;/b&gt; &amp; Co is sold.", str(refused.exception))

	def test_the_send_gives_the_kind_its_turn_once_before_anyone_is_queued(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		emails = audience(tag, 2)
		confirm_and_send(doc)
		self.assertEqual(self.started, [(doc.name, SENDING)])
		self.assertEqual([queue_rows(email) for email in emails], [[], []])
		campaigns.tick()
		campaigns.tick()
		self.assertEqual(self.started, [(doc.name, SENDING)])
		self.assertEqual([len(queue_rows(email)) for email in emails], [1, 1])

	def test_a_mail_the_kind_queues_under_the_campaigns_key_is_that_recipients_only_one(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		first, second = audience(tag, 2)
		outside = contact(SUBSCRIBED)   # not in the audience: reached by the kind's own mail only

		def started(started_doc):
			for email in (first, outside):
				mailer.send(email, started_doc.template, None, campaigns.content_of(started_doc),
					{**SAMPLE, "headline": "Its own version"}, category=mailer.MARKETING, campaign=started_doc.name)

		with patch.dict(campaigns._CONTENT, {KIND: campaigns.Content(problem=lambda d: None, started=started)}):
			confirm_and_send(doc)
			campaigns.tick()
		for email in (first, second, outside):
			self.assertEqual(len(queue_rows(email)), 1, email)
			self.assertEqual([e.dedupe_key for e in events_of(email, SENT)], [f"sent:{doc.name}:{email}"])
		self.assertIn("Its own version", html_of(queue_rows(first)[0].message))
		self.assertIn("Its own version", html_of(queue_rows(outside)[0].message))
		self.assertNotIn("Its own version", html_of(queue_rows(second)[0].message))
		self.assertEqual(campaigns.stats(doc.name)["sent"], 3)

	def test_a_turn_that_fails_leaves_the_campaign_a_draft(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		audience(tag, 1)

		def started(started_doc):
			raise RuntimeError("no turn")

		code = campaigns.preview(_doc(doc.name))["confirm"]
		frappe.db.savepoint("a_request")
		with patch.dict(campaigns._CONTENT, {KIND: campaigns.Content(problem=lambda d: None, started=started)}):
			with self.assertRaises(RuntimeError):
				campaigns.send(doc.name, code)
		frappe.db.rollback(save_point="a_request")   # what the failed request does
		self.assertEqual(status_of_campaign(doc.name), DRAFT)

	def test_a_campaign_being_sent_is_held_while_its_kind_says_no(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		emails = audience(tag, 2)
		confirm_and_send(doc)
		self.reason = "Switched off."
		self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 0, "skipped": 0, "errors": 0, "status": SENDING})
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, "last_error"), "Switched off.")
		self.assertEqual([queue_rows(email) for email in emails], [[], []])
		self.reason = None
		self.assertEqual(campaigns.tick()["campaigns"][doc.name]["queued"], 2)

	def test_resuming_is_refused_while_its_kind_says_no(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		audience(tag, 1)
		confirm_and_send(doc)
		campaigns.pause(doc.name)
		self.reason = "Switched off."
		with self.assertRaises(frappe.ValidationError):
			campaigns.resume(doc.name)
		self.assertEqual(status_of_campaign(doc.name), PAUSED)

	def test_a_scheduled_campaign_gives_the_kind_its_turn_when_its_time_comes(self):
		tag = slug("tag")
		doc = with_origin(tag, content=KIND)
		audience(tag, 1)
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", add_to_date(now_datetime(), hours=1))
		campaigns.schedule(doc.name, campaigns.preview(_doc(doc.name))["confirm"])
		self.assertEqual(self.started, [])
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", add_to_date(now_datetime(), hours=-1))
		campaigns.tick()
		self.assertEqual(self.started, [(doc.name, SENDING)])

	def test_a_kind_nothing_is_registered_for_cannot_be_sent(self):
		tag = slug("tag")
		doc = with_origin(tag, content="gone-kind")
		audience(tag, 1)
		preview = campaigns.preview(_doc(doc.name))
		self.assertIn("gone-kind", preview["cannot_send"])
		with self.assertRaises(frappe.ValidationError):
			campaigns.send(doc.name, preview["confirm"])
		self.assertEqual(status_of_campaign(doc.name), DRAFT)


class TestWhereAKindComesFrom(_Content):

	def test_saving_a_campaign_cannot_name_a_kind_or_direct_links(self):
		doc = frappe.get_doc({"doctype": CAMPAIGN, "key": slug("camp"), "template": make_template().name,
			"include_tags": slug("tag"), "content": KIND, "direct_links": 1}).insert()
		self.assertEqual((doc.content, doc.direct_links), (None, 0))
		doc.update({"content": KIND, "direct_links": 1})
		doc.save()
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, ["content", "direct_links"]), (None, 0))

	def test_what_it_was_made_with_never_changes(self):
		doc = with_origin(slug("tag"), content=KIND, direct_links=1)
		self.assertEqual((doc.content, doc.direct_links), (KIND, 1))
		doc.update({"content": None, "direct_links": 0, "template": make_template().name})
		doc.save()
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, ["content", "direct_links"]), (KIND, 1))

	def test_a_campaign_sent_again_to_who_did_not_open_it_is_of_the_same_kind(self):
		tag = slug("tag")
		self.set_single(SETTINGS, "track_opens", 1)   # who did not open is known only where opens are recorded
		first = with_origin(tag, content=KIND, direct_links=1)
		audience(tag, 1)
		confirm_and_send(first)
		campaigns.tick()
		again = frappe.get_doc({"doctype": CAMPAIGN, "key": slug("again"), "template": first.template,
			"variables": first.variables, "include_tags": tag, "not_opened": first.name}).insert()
		self.assertEqual((again.content, again.direct_links), (KIND, 1))
		plain = make_campaign(tag=tag)
		confirm_and_send(plain)
		campaigns.tick()
		other = frappe.get_doc({"doctype": CAMPAIGN, "key": slug("again"), "template": plain.template,
			"variables": plain.variables, "include_tags": tag, "not_opened": plain.name}).insert()
		self.assertEqual((other.content, other.direct_links), (None, 0))


class TestDirectLinks(CampaignTestCase):
	"""Track clicks is on for the store: only a campaign made with direct links keeps its links direct."""

	def setUp(self):
		super().setUp()
		self.set_single(SETTINGS, "track_clicks", 1)
		self.set_single(SETTINGS, "track_opens", 1)

	def test_a_direct_link_campaign_mails_direct_links_and_any_other_tracked_ones(self):
		tag = slug("tag")
		direct, tracked = with_origin(tag, direct_links=1), make_campaign(tag=tag)
		email = audience(tag, 1)[0]
		for doc in (direct, tracked):
			confirm_and_send(doc)
		campaigns.tick()
		by_campaign = {doc.name: html_of(next(row.message for row in queue_rows(email) if doc.name in row.message))
			for doc in (direct, tracked)}
		self.assertIn(f'href="https://shop.example.com/new?a=1&amp;utm_source=newsletter&amp;utm_medium=email&amp;utm_campaign={direct.name}"',
			by_campaign[direct.name])
		self.assertNotIn(CLICK, by_campaign[direct.name])
		self.assertIn("ffl_core.marketing.track.open", by_campaign[direct.name])   # opens are still tracked
		self.assertIn(CLICK, by_campaign[tracked.name])
		self.assertNotIn('href="https://shop.example.com', by_campaign[tracked.name])

	def test_the_preview_shows_the_links_the_mail_will_have(self):
		tag = slug("tag")
		direct, tracked = with_origin(tag, direct_links=1), make_campaign(tag=tag)
		audience(tag, 1)
		self.assertNotIn(CLICK, campaigns.preview(_doc(direct.name))["html"])
		self.assertIn(CLICK, campaigns.preview(_doc(tracked.name))["html"])

	def test_a_test_mail_of_it_has_direct_links_when_asked(self):
		user = frappe.session.user
		frappe.db.set_value("User", user, "email", "staff-direct@example.org")
		doc = with_origin(slug("tag"), direct_links=1)
		for wanted in (True, False):
			out = campaigns.send_test(campaigns.content_of(doc), SAMPLE, mail=doc.template, utm=campaigns.utm_of(doc),
				direct_links=campaigns.direct_links(doc) if wanted else False)
			self.assertTrue(out["queued"])
		first, second = (html_of(row.message) for row in queue_rows("staff-direct@example.org"))
		self.assertNotIn(CLICK, first)
		self.assertIn(CLICK, second)
