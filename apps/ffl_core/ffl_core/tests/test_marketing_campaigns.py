"""Marketing campaigns (ffl_core.marketing.campaigns, the Marketing Campaign DocType): the audience, the
preview and its confirmation code, the status changes and who may not make them by editing, and the
scheduler tick that sends: once per recipient across batches, a run that died, two runs at once, a
pause, a schedule, an unsubscribe at every point, a mail that raises. Real documents, real queue rows."""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from ffl_core.marketing import CONTACT, SETTINGS, campaigns, mailer, tags, templating, track
from ffl_core.marketing import unsubscribe as unsubscribe_page
from ffl_core.marketing.campaigns import CANCELLED, DONE, DRAFT, PAUSED, SCHEDULED, SENDING
from ffl_core.marketing.contacts import (BOUNCED, COMPLAINED, FAILED, NOT_SUBSCRIBED, OPENED, SENT, SKIPPED, SUBSCRIBED,
	UNSUBSCRIBED, log_event, set_status)
from ffl_core.marketing.signing import contact_token
from ffl_core.tests.marketing_campaign_support import (BODY, SAMPLE, CampaignTestCase, audience, confirm_and_send,
	make_campaign, make_template, slug, status_of_campaign)
from ffl_core.tests.marketing_mail_support import (SENDER, contact, head_and_body, html_of, locks_queued_mail, queue_rows,
	refused)
from ffl_core.tests.marketing_support import events_of

CAMPAIGN = "Marketing Campaign"


def _doc(name: str):
	return frappe.get_doc(CAMPAIGN, name)


def _code(name: str) -> str:
	return campaigns.preview(_doc(name))["confirm"]


def _sent_keys(emails: list[str], key: str) -> dict[str, list[str]]:
	return {email: [e.dedupe_key for e in events_of(email, SENT) if e.campaign == key] for email in emails}


class TestAudienceAndPreview(CampaignTestCase):
	def test_the_preview_counts_who_gets_it_and_who_does_not(self):
		tag, out = slug("tag"), slug("out")
		doc = make_campaign(tag=tag, exclude_tags=out)
		form = audience(tag, 2, first_name="Pat")
		for email in form:
			frappe.db.set_value(CONTACT, email, {"source": "fluentform:3", "consent_channel": "web"}, update_modified=False)
		store = audience(tag, 1)
		frappe.db.set_value(CONTACT, store[0], {"source": "pos", "consent_channel": "pos"}, update_modified=False)
		audience(tag, 2, UNSUBSCRIBED)
		audience(tag, 1, BOUNCED)
		audience(tag, 1, NOT_SUBSCRIBED)
		tags.add(audience(tag, 1)[0], out)
		contact(SUBSCRIBED)   # subscribed, without the tag: not in it
		preview = campaigns.preview(doc)
		self.assertEqual(preview["recipients"], 3)
		self.assertEqual(preview["sample"], sorted(form + store))
		self.assertEqual(preview["by_source"], {"fluentform": 2, "pos": 1})
		self.assertEqual(preview["by_consent_channel"], {"pos": 1, "web": 2})
		self.assertEqual(preview["skipped"], {"bounced": 1, "excluded_tag": 1, "not_subscribed": 1, "unsubscribed": 2})
		self.assertEqual(preview["to"], preview["sample"][0])
		first = frappe.db.get_value(CONTACT, preview["to"], "first_name") or "Hello"
		self.assertEqual(preview["subject"], f"{first}, New arrivals")
		self.assertIn("use code SPRING10 at FFL Test.", preview["html"])
		self.assertIn('id="mkt-footer"', preview["html"])
		self.assertIn(f"utm_campaign={doc.name}", preview["html"])
		self.assertIn("Unsubscribe: ", preview["text"])
		self.assertRegex(preview["confirm"], r"^[0-9a-f]{12}$")
		self.assertIsNone(preview["cannot_send"])
		self.assertEqual((events_of(preview["to"], SENT), queue_rows(preview["to"])), ([], []), "a preview sends nothing")

	def test_the_preview_names_the_other_campaigns_on_their_way_to_the_same_people(self):
		tag, other_tag = slug("tag"), slug("other")
		audience(tag, 2)
		audience(other_tag, 1)
		doc = make_campaign(tag=tag)
		made: list[str] = []

		def in_status(status: str, **fields) -> str:
			"""Another campaign brought to *status* the way a campaign gets there."""
			if status == SCHEDULED:
				fields["scheduled_at"] = add_to_date(now_datetime(), hours=2)
			other = make_campaign(**{"tag": tag, **fields})
			made.append(other.name)
			if status == SCHEDULED:
				campaigns.schedule(other.name, _code(other.name))
			elif status != DRAFT:
				confirm_and_send(other)
			if status in (PAUSED, CANCELLED):
				campaigns.pause(other.name)
			if status == CANCELLED:
				campaigns.cancel(other.name)
			if status == DONE:
				campaigns.tick()
			self.assertEqual(status_of_campaign(other.name), status)
			return other.name

		def in_flight(of) -> list[tuple]:
			"""What the preview names, of the campaigns this test made."""
			rows = campaigns.preview(of)["in_flight"]
			self.assertEqual({frozenset(row) for row in rows} - {frozenset(("campaign", "status", "scheduled_at"))}, set())
			return [(row["campaign"], row["status"]) for row in rows if row["campaign"] in made]

		for status in (DRAFT, CANCELLED, DONE, SCHEDULED):   # not on their way now: a scheduled one is not named either
			in_status(status)
		in_status(SCHEDULED, tag=None, all_subscribed=1)
		elsewhere = in_status(SENDING, tag=other_tag)   # being sent, to other people
		self.assertEqual(in_flight(doc), [])
		sending, paused = in_status(SENDING, include_tags=f"{other_tag},{tag}"), in_status(PAUSED)
		to_everyone = in_status(PAUSED, tag=None, all_subscribed=1)
		self.assertEqual(in_flight(doc), [(sending, SENDING), (paused, PAUSED), (to_everyone, PAUSED)])
		everyone = make_campaign(all_subscribed=1)
		self.assertEqual([name for name, _status in in_flight(everyone)], [elsewhere, sending, paused, to_everyone],
			"a campaign to everyone meets every one on its way")
		self.assertNotIn(doc.name, [row["campaign"] for row in campaigns.preview(doc)["in_flight"]])
		campaigns.send(doc.name, _code(doc.name))   # told, not stopped
		self.assertEqual(status_of_campaign(doc.name), SENDING)

	def test_a_campaign_that_names_nobody_is_not_previewed(self):
		doc = make_campaign(include_tags="")
		contact(SUBSCRIBED)
		for call in (campaigns.preview, campaigns.audience):
			with self.subTest(call=call.__name__), self.assertRaises(frappe.ValidationError) as refused:
				call(doc)
			self.assertIn("at least one tag", str(refused.exception))
		with self.assertRaises(frappe.ValidationError):
			campaigns.send(doc.name, campaigns.confirmation(doc, campaigns.content_of(doc)))
		self.assertEqual(status_of_campaign(doc.name), DRAFT)

	def test_everyone_subscribed_is_an_explicit_choice(self):
		everyone = make_campaign(include_tags="", all_subscribed=1)
		subscribed, other = contact(SUBSCRIBED), contact(NOT_SUBSCRIBED)
		total = frappe.db.count(CONTACT, {"status": SUBSCRIBED})
		self.assertEqual(campaigns.audience(everyone)["recipients"], total)
		self.assertIn(subscribed, campaigns.pending(everyone, 100000))
		self.assertNotIn(other, campaigns.pending(everyone, 100000))

	def test_not_opened_is_who_got_a_campaign_and_did_not_open_it(self):
		tag, earlier = slug("tag"), slug("earlier")
		opened, unopened, never_sent = audience(tag, 1)[0], audience(tag, 1)[0], audience(tag, 1)[0]
		for email in (opened, unopened):
			log_event(email, SENT, campaign=earlier, dedupe_key=f"sent:{earlier}:{email}")
		log_event(opened, OPENED, campaign=earlier, dedupe_key=f"opened:{earlier}:{opened}")
		doc = make_campaign(tag=tag, not_opened=earlier)
		self.assertEqual(campaigns.pending(doc, 10), [unopened])
		self.assertNotIn(never_sent, campaigns.pending(doc, 10))
		with self.assertRaises(frappe.ValidationError):
			make_campaign(tag=tag, not_opened=slug("never-sent"))

	def test_not_opened_is_refused_where_opens_were_not_recorded(self):
		tag, earlier = slug("tag"), slug("earlier")
		email = audience(tag, 1)[0]
		log_event(email, SENT, campaign=earlier, dedupe_key=f"sent:{earlier}:{email}")
		self.set_single(SETTINGS, "track_opens", 0)
		with self.assertRaises(frappe.ValidationError) as refused:   # everyone it was sent to "did not open" it
			make_campaign(tag=tag, not_opened=earlier)
		self.assertIn("Track opens was off", str(refused.exception))
		self.set_single(SETTINGS, "track_opens", 1)   # recorded from now on: nobody has opened it yet
		self.assertEqual(campaigns.pending(make_campaign(tag=tag, not_opened=earlier), 10), [email])
		sent = make_campaign(tag=tag)   # a campaign of this POS keeps whether its own mail was tracked
		self.set_single(SETTINGS, "track_opens", 0)
		confirm_and_send(sent)
		campaigns.tick()
		self.set_single(SETTINGS, "track_opens", 1)   # switched on after it went out: its opens were not recorded
		with self.assertRaises(frappe.ValidationError):
			make_campaign(tag=tag, not_opened=sent.name)
		self.set_single(SETTINGS, "track_opens", 0)   # switched off since, but its opens are on file
		log_event(email, OPENED, campaign=earlier, dedupe_key=f"opened:{earlier}:{email}")
		self.assertEqual(campaigns.pending(make_campaign(tag=tag, not_opened=earlier), 10), [])

	def test_a_template_that_fails_with_this_campaigns_variables_is_not_previewed(self):
		tag = slug("tag")
		audience(tag, 1)
		doc = make_campaign(tag=tag, variables=frappe.as_json({**SAMPLE, "link": ""}))
		with self.assertRaises(templating.TemplateError):
			campaigns.preview(doc)
		doc = make_campaign(tag=tag, variables=frappe.as_json({"headline": "x"}))
		with self.assertRaises(templating.TemplateError):
			campaigns.preview(doc)


class TestConfirmation(CampaignTestCase):
	def setUp(self):
		super().setUp()
		self.tag = slug("tag")
		self.emails = audience(self.tag, 2)
		self.template = make_template()
		self.doc = make_campaign(self.template.name, tag=self.tag)

	def test_send_takes_the_code_of_the_preview_and_copies_the_template(self):
		code = _code(self.doc.name)
		for wrong in (None, "", "0" * 12, code[:-1] + ("0" if code[-1] != "0" else "1"), code + "0", 12):
			with self.subTest(wrong=wrong), self.assertRaises(frappe.ValidationError) as refused:
				campaigns.send(self.doc.name, wrong)
			self.assertIn("Preview it again", str(refused.exception))
		self.assertEqual(status_of_campaign(self.doc.name), DRAFT)
		campaigns.send(self.doc.name, f" {code} ")
		doc = _doc(self.doc.name)
		self.assertEqual((doc.status, doc.sent_subject, doc.sent_body, doc.confirmed_by), (SENDING, self.template.subject, BODY, "Administrator"))
		self.assertIsNotNone(doc.started_at)
		self.assertEqual(queue_rows(self.emails[0]), [], "sending queues nothing by itself: the scheduler does")
		with self.assertRaises(frappe.ValidationError):
			campaigns.send(self.doc.name, code)

	def test_any_change_after_the_preview_makes_the_code_useless(self):
		def edit_template(field, value):
			template = frappe.get_doc("Marketing Template", self.template.name)
			template.set(field, value)
			template.save()

		def edit_campaign(**fields):
			doc = _doc(self.doc.name)
			doc.update(fields)
			doc.save()

		other = slug("other")
		changes = {
			"one character of the template's body": lambda: edit_template("body", BODY.replace("Shop now", "Shop now!")),
			"the template's subject": lambda: edit_template("subject", "Hello, {{ headline }}"),
			"the template's preheader": lambda: edit_template("preheader", "{{ headline }}"),
			"a variable": lambda: edit_campaign(variables=frappe.as_json({**SAMPLE, "code": "SPRING15"})),
			"an include tag": lambda: edit_campaign(include_tags=f"{self.tag},{other}"),
			"an exclude tag": lambda: edit_campaign(exclude_tags=other),
			"everyone subscribed": lambda: edit_campaign(all_subscribed=1),
			"the send time": lambda: edit_campaign(scheduled_at=add_to_date(now_datetime(), hours=2)),
			"the UTM campaign": lambda: edit_campaign(utm_campaign="spring"),
		}
		for what, change in changes.items():
			with self.subTest(what=what):
				frappe.db.savepoint("one_change")
				code = _code(self.doc.name)
				change()
				for call in (campaigns.send, campaigns.schedule):
					with self.assertRaises(frappe.ValidationError):
						call(self.doc.name, code)
				self.assertEqual(status_of_campaign(self.doc.name), DRAFT, what)
				self.assertNotEqual(_code(self.doc.name), code)
				frappe.db.rollback(save_point="one_change")
				frappe.clear_document_cache("Marketing Template", self.template.name)
		campaigns.send(self.doc.name, _code(self.doc.name))
		self.assertEqual(status_of_campaign(self.doc.name), SENDING, "the code of the campaign as it is still works")

	def test_a_change_of_the_send_time_voids_a_code_for_scheduling(self):
		doc = _doc(self.doc.name)
		doc.scheduled_at = add_to_date(now_datetime(), hours=2)
		doc.save()
		code = _code(self.doc.name)
		doc.scheduled_at = add_to_date(now_datetime(), hours=3)
		doc.save()
		with self.assertRaises(frappe.ValidationError) as refused:
			campaigns.schedule(self.doc.name, code)
		self.assertIn("Preview it again", str(refused.exception))
		campaigns.schedule(self.doc.name, _code(self.doc.name))
		self.assertEqual(status_of_campaign(self.doc.name), SCHEDULED)

	def test_send_is_for_now_and_schedule_is_for_a_time_ahead(self):
		code = _code(self.doc.name)
		with self.assertRaises(frappe.ValidationError):
			campaigns.schedule(self.doc.name, code)   # no send time
		doc = _doc(self.doc.name)
		doc.scheduled_at = add_to_date(now_datetime(), hours=-1)
		doc.save()
		with self.assertRaises(frappe.ValidationError):
			campaigns.schedule(self.doc.name, _code(self.doc.name))   # a time that has passed
		with self.assertRaises(frappe.ValidationError):
			campaigns.send(self.doc.name, _code(self.doc.name))   # it has a send time
		self.assertEqual(status_of_campaign(self.doc.name), DRAFT)

	def test_without_bounces_and_complaints_connected_nothing_is_sent_or_scheduled(self):
		code = _code(self.doc.name)
		settings = {
			"no topic": (None, None, "set the SNS topic ARN"),
			"a topic nothing has arrived from": ("arn:aws:sns:us-east-1:1:topic", None, "Nothing has arrived from the SNS topic"),
			"a verified message from another topic": ("arn:aws:sns:us-east-1:1:topic", "arn:aws:sns:us-east-1:1:old", "Nothing has arrived from the SNS topic"),
		}
		for what, (topic, verified, reason) in settings.items():
			with self.subTest(what=what):
				self.set_single(SETTINGS, "sns_topic_arn", topic)
				self.set_single(SETTINGS, "sns_confirmed_topic", verified)
				self.assertIn(reason, campaigns.preview(_doc(self.doc.name))["cannot_send"])
				with self.assertRaises(frappe.ValidationError) as refused:
					campaigns.send(self.doc.name, code)
				self.assertIn(reason, str(refused.exception))
				scheduled = make_campaign(self.template.name, tag=self.tag, scheduled_at=add_to_date(now_datetime(), hours=2))
				with self.assertRaises(frappe.ValidationError) as refused:
					campaigns.schedule(scheduled.name, _code(scheduled.name))
				self.assertIn(reason, str(refused.exception))
				self.assertEqual((status_of_campaign(self.doc.name), status_of_campaign(scheduled.name)), (DRAFT, DRAFT))

	def test_a_store_that_cannot_send_marketing_mail_sends_no_campaign(self):
		code = _code(self.doc.name)
		self.set_single(SETTINGS, "email_account", "")
		with self.assertRaises(mailer.MarketingMailError):
			campaigns.send(self.doc.name, code)
		self.assertEqual(status_of_campaign(self.doc.name), DRAFT)

	def test_a_later_edit_of_the_template_does_not_change_a_confirmed_campaign(self):
		confirm_and_send(self.doc)
		template = frappe.get_doc("Marketing Template", self.template.name)
		template.body = BODY.replace("Shop now", "Changed afterwards")
		template.save()
		campaigns.tick()
		html = html_of(queue_rows(self.emails[0])[0].message)
		self.assertIn("Shop now", html)
		self.assertNotIn("Changed afterwards", html)


class TestTheDocument(CampaignTestCase):
	"""The status, the copy of the template and the key are not editable; nothing but a draft is."""

	def test_a_new_campaign_is_a_draft_whatever_it_says(self):
		doc = make_campaign(status=SENDING, sent_subject="x", sent_body="<p>x</p>", confirmed_by="Administrator")
		self.assertEqual((doc.status, doc.sent_subject, doc.sent_body, doc.confirmed_by), (DRAFT, None, None, None))
		self.assertEqual(doc.utm_campaign, doc.name)

	def test_the_status_cannot_be_edited(self):
		doc = make_campaign()
		for field, value in (("status", SENDING), ("status", DONE), ("sent_body", "<p>x</p>"), ("started_at", now_datetime())):
			with self.subTest(field=field, value=value):
				edited = _doc(doc.name)
				edited.set(field, value)
				with self.assertRaises(frappe.ValidationError):
					edited.save()
		with self.assertRaises(frappe.ValidationError):
			frappe.client.set_value(CAMPAIGN, doc.name, "status", SENDING)
		self.assertEqual(status_of_campaign(doc.name), DRAFT)

	def test_a_saved_document_cannot_claim_to_come_from_the_send(self):
		"""The status changes mark their own saves with a document flag. Frappe never takes ``flags`` from
		a document's values, so a save through the document API cannot carry it."""
		tag = slug("tag")
		audience(tag, 1)
		doc = make_campaign(tag=tag)
		forged = frappe.get_doc({**doc.as_dict(), "status": SENDING, "sent_body": BODY, "flags": {"via_campaigns": True}})
		self.assertFalse(forged.flags.via_campaigns)
		with self.assertRaises(frappe.ValidationError):
			forged.save()
		edited = _doc(doc.name)
		edited.update({"status": SENDING, "flags": {"via_campaigns": True}})
		with self.assertRaises(frappe.ValidationError):
			edited.save()
		made = frappe.get_doc({"doctype": CAMPAIGN, "key": slug("camp"), "template": doc.template, "include_tags": tag,
			"status": SENDING, "sent_body": BODY, "flags": {"via_campaigns": True}}).insert()
		self.assertEqual((made.status, made.sent_body, status_of_campaign(doc.name)), (DRAFT, None, DRAFT))
		self.assertFalse({doc.name, made.name} & set(campaigns.tick()["campaigns"]))

	def test_only_a_draft_can_be_edited_or_deleted(self):
		tag = slug("tag")
		audience(tag, 1)
		doc = make_campaign(tag=tag)
		confirm_and_send(doc)
		for field, value in (("include_tags", slug("other")), ("variables", "{}"), ("all_subscribed", 1),
				("template", make_template().name), ("scheduled_at", now_datetime()), ("utm_campaign", "x")):
			with self.subTest(field=field):
				edited = _doc(doc.name)
				edited.set(field, value)
				with self.assertRaises(frappe.ValidationError):
					edited.save()
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(CAMPAIGN, doc.name)
		draft = make_campaign()
		frappe.delete_doc(CAMPAIGN, draft.name)
		self.assertFalse(frappe.db.exists(CAMPAIGN, draft.name))

	def test_the_key(self):
		for bad in ("Has Space", "UPPER", "a" * 81, "colon:key", "under_score"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				make_campaign(key=bad)
		used = slug("used")
		email = contact(SUBSCRIBED)
		log_event(email, SENT, campaign=used, dedupe_key=f"sent:{used}:{email}")
		with self.assertRaises(frappe.ValidationError) as refused:
			make_campaign(key=used)
		self.assertIn("already used", str(refused.exception))
		doc = make_campaign()
		doc.key = slug("renamed")
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_a_named_campaign_is_keyed_from_its_name(self):
		word = slug("sale")
		title = f"Holiday {word.upper()}! Sale"
		first = frappe.get_doc({"doctype": CAMPAIGN, "title": title, "template": make_template().name,
			"include_tags": slug("tag")}).insert()
		key = f"holiday-{word}-sale-{now_datetime():%Y%m%d}"
		self.assertEqual((first.name, first.key, first.title, first.utm_campaign), (key, key, title, key))
		again = frappe.get_doc({"doctype": CAMPAIGN, "title": title, "template": first.template,
			"include_tags": first.include_tags}).insert()
		self.assertEqual(again.name, f"{key}-2")
		# A key on mail already (an imported campaign) is skipped, as a campaign's own is.
		email = contact(SUBSCRIBED)
		log_event(email, SENT, campaign=f"{key}-3", dedupe_key=f"sent:{key}-3:{email}")
		self.assertEqual(campaigns.free_key(key), f"{key}-4")
		self.assertEqual(len(campaigns.free_key("x" * 100)), 80)
		self.assertEqual(make_campaign(key=slug("given")).title[:6], "given-")

	def test_tags_and_variables_are_checked(self):
		for fields in ({"include_tags": "Not A Tag"}, {"exclude_tags": "ok,BAD"}, {"variables": "[1]"},
				{"variables": '{"contact": {}}'}, {"utm_campaign": "a b"}):
			with self.subTest(fields=fields), self.assertRaises(frappe.ValidationError):
				make_campaign(**fields)
		doc = make_campaign(include_tags=" a , b,a ")
		self.assertEqual(doc.include_tags, "a,b")

	def test_status_changes_only_from_where_they_make_sense(self):
		tag = slug("tag")
		audience(tag, 1)
		draft = make_campaign(tag=tag)
		for call in (campaigns.pause, campaigns.resume):
			with self.subTest(call=call.__name__), self.assertRaises(frappe.ValidationError):
				call(draft.name)
		campaigns.cancel(draft.name)
		self.assertEqual(status_of_campaign(draft.name), CANCELLED)
		for call in (campaigns.cancel, campaigns.pause, campaigns.resume, lambda name: campaigns.send(name, "x")):
			with self.assertRaises(frappe.ValidationError):
				call(draft.name)
		sending = make_campaign(tag=tag)
		confirm_and_send(sending)
		with self.assertRaises(frappe.ValidationError):
			campaigns.cancel(sending.name)
		self.assertEqual(status_of_campaign(sending.name), SENDING, "a campaign being sent is paused first")
		campaigns.pause(sending.name)
		campaigns.cancel(sending.name)
		self.assertEqual(status_of_campaign(sending.name), CANCELLED)
		for call in (campaigns.resume, campaigns.pause, campaigns.cancel):
			with self.assertRaises(frappe.ValidationError):
				call(sending.name)
		with self.assertRaises(frappe.DoesNotExistError):
			campaigns.pause(slug("nothing"))


class TestSending(CampaignTestCase):
	def setUp(self):
		super().setUp()
		self.tag = slug("tag")

	def _campaign(self, count: int, **fields):
		emails = audience(self.tag, count, first_name="Pat")
		doc = make_campaign(tag=self.tag, **fields)
		return doc, emails

	def assert_one_mail_each(self, emails: list[str], key: str) -> None:
		self.assertEqual(_sent_keys(emails, key), {email: [f"sent:{key}:{email}"] for email in emails})
		self.assertEqual({email: len(queue_rows(email)) for email in emails}, dict.fromkeys(emails, 1))

	def test_a_tick_queues_the_audience_once_and_the_campaign_is_sent(self):
		doc, emails = self._campaign(4)
		self.set_single(SETTINGS, "track_clicks", 1)
		confirm_and_send(doc)
		report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual(report, {"queued": 4, "skipped": 0, "errors": 0, "status": DONE})
		self.assert_one_mail_each(emails, doc.name)
		done = _doc(doc.name)
		self.assertEqual(done.status, DONE)
		self.assertIsNotNone(done.finished_at)
		row = queue_rows(emails[0])[0]
		head, _body = head_and_body(row.message)
		self.assertIn("Subject: Pat, New arrivals", head)
		html = html_of(row.message)
		self.assertIn("Hello Pat, use code SPRING10 at FFL Test.", html)
		self.assertIn(track.click_url(f"https://shop.example.com/new?a=1&utm_source=newsletter&utm_medium=email&utm_campaign={doc.name}",
			emails[0], doc.name).replace("&", "&amp;"), html)
		self.assertNotIn("utm_", unsubscribe_page.url(emails[0], doc.name))
		self.assertEqual(frappe.db.get_value("Email Queue", row.name, "priority"), 0)
		self.assertEqual(campaigns.tick()["campaigns"], {}, "a sent campaign is not looked at again")
		self.assert_one_mail_each(emails, doc.name)

	def test_a_batch_at_a_time_until_nobody_is_left(self):
		doc, emails = self._campaign(7)
		confirm_and_send(doc)
		with patch.object(campaigns, "BATCH", 3), patch.object(campaigns, "CHUNK", 2):
			progress = []
			for _ in range(4):
				report = campaigns.tick()["campaigns"].get(doc.name)
				progress.append((report and report["queued"], status_of_campaign(doc.name), campaigns.stats(doc.name)["sent"]))
		self.assertEqual(progress, [(3, SENDING, 3), (3, SENDING, 6), (1, DONE, 7), (None, DONE, 7)])
		self.assert_one_mail_each(emails, doc.name)

	def test_a_run_that_died_midway_is_picked_up_by_the_next(self):
		doc, emails = self._campaign(6)
		confirm_and_send(doc)
		real, calls = mailer.send, []

		def dies_on_the_fourth(*args, **kwargs):
			calls.append(args[0])
			if len(calls) == 4:
				raise KeyboardInterrupt   # the worker is killed: nothing in the code catches it
			return real(*args, **kwargs)

		with patch.object(mailer, "send", side_effect=dies_on_the_fourth), self.assertRaises(KeyboardInterrupt):
			campaigns.tick()
		self.assertEqual(sum(len(queue_rows(email)) for email in emails), 3)
		self.assertEqual(status_of_campaign(doc.name), SENDING)
		self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 3, "skipped": 0, "errors": 0, "status": DONE})
		self.assert_one_mail_each(emails, doc.name)

	def test_two_runs_over_the_same_recipients_mail_each_of_them_once(self):
		"""The other run is played inside this one: after this run has read who is pending, and before it
		queues any of them, another run queues the whole campaign and marks it sent."""
		doc, emails = self._campaign(5)
		confirm_and_send(doc)
		real, state = campaigns.pending, {"other_ran": False}

		def pending_then_the_other_run(*args, **kwargs):
			found = real(*args, **kwargs)
			if not state["other_ran"]:
				state["other_ran"] = True
				state["other"] = campaigns.push(doc.name)
			return found

		with patch.object(campaigns, "pending", side_effect=pending_then_the_other_run):
			report = campaigns.push(doc.name)
		self.assertEqual(state["other"], {"queued": 5, "skipped": 0, "errors": 0, "status": DONE})
		self.assertEqual((report["queued"], report["errors"]), (0, 0), "every claim was already taken; nothing raised")
		self.assertEqual(status_of_campaign(doc.name), DONE)
		self.assert_one_mail_each(emails, doc.name)
		self.assertEqual(sum(len(events_of(email, SKIPPED)) for email in emails), 0)

	def test_someone_who_unsubscribes_between_the_preview_and_the_send_is_not_queued(self):
		doc, emails = self._campaign(3)
		code = _code(doc.name)
		gone = emails[1]
		unsubscribe_page.unsubscribe(gone)
		campaigns.send(doc.name, code)
		self.assertEqual(campaigns.tick()["campaigns"][doc.name]["queued"], 2)
		self.assertEqual((queue_rows(gone), events_of(gone, SENT)), ([], []))
		self.assert_one_mail_each([emails[0], emails[2]], doc.name)

	def test_someone_who_unsubscribes_between_two_batches_is_not_queued(self):
		doc, emails = self._campaign(4)
		confirm_and_send(doc)
		with patch.object(campaigns, "BATCH", 2), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
			set_status(emails[3], UNSUBSCRIBED)
			campaigns.tick()
			self.assertEqual(status_of_campaign(doc.name), SENDING, "this run's batch was used up")
			campaigns.tick()   # the run that finds nobody left
		self.assertEqual(status_of_campaign(doc.name), DONE)
		self.assertEqual((queue_rows(emails[3]), events_of(emails[3], SENT)), ([], []))
		self.assert_one_mail_each(emails[:3], doc.name)

	def test_a_status_that_changes_as_the_mail_is_about_to_be_queued_is_a_skip(self):
		"""Unsubscribed after this run read who is pending: ``mailer.send`` reads the status again."""
		doc, emails = self._campaign(2)
		confirm_and_send(doc)
		real = campaigns.pending

		def pending_then_an_unsubscribe(*args, **kwargs):
			found = real(*args, **kwargs)
			if emails[0] in found:
				set_status(emails[0], UNSUBSCRIBED)
			return found

		with patch.object(campaigns, "pending", side_effect=pending_then_an_unsubscribe):
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual(report, {"queued": 1, "skipped": 1, "errors": 0, "status": DONE})
		self.assertEqual(queue_rows(emails[0]), [])
		self.assertEqual(campaigns.stats(doc.name)["skip_reasons"], {"status": 1})

	def test_an_unsubscribe_after_the_mail_is_queued_takes_it_back(self):
		doc, emails = self._campaign(3)
		confirm_and_send(doc)
		campaigns.tick()
		unsubscribe_page.unsubscribe(emails[0], via="one_click")   # from an earlier mail's link
		self.assertEqual(queue_rows(emails[0]), [])
		self.assertEqual(events_of(emails[0], SENT), [])
		stats = campaigns.stats(doc.name)
		self.assertEqual((stats["sent"], stats["skipped"], stats["skip_reasons"]), (2, 1, {"suppressed_before_send": 1}))
		self.assertEqual(stats["unsubscribed"], 0)
		self.assertEqual(campaigns.tick()["campaigns"], {})
		self.assertEqual(queue_rows(emails[0]), [], "and the campaign does not queue them again")

	def test_the_sweep_takes_back_mail_that_came_back_to_the_queue_after_its_contact_was_suppressed(self):
		"""A worker had the mail ("Sending") when the contact unsubscribed, so it was left alone; the send
		failed and Frappe put it back to "Not Sent"."""
		doc, emails = self._campaign(2)
		confirm_and_send(doc)
		campaigns.tick()
		(row,), (kept,) = queue_rows(emails[0]), queue_rows(emails[1])
		frappe.db.set_value("Email Queue", row.name, "status", "Sending")
		set_status(emails[0], UNSUBSCRIBED)
		self.assertEqual([r.name for r in queue_rows(emails[0])], [row.name], "a mail in a worker's hands is left alone")
		frappe.db.set_value("Email Queue", row.name, {"status": "Not Sent", "retry": 1})
		self.assertEqual(campaigns.sweep_suppressed(), 1)
		self.assertEqual(queue_rows(emails[0]), [])
		self.assertEqual(frappe.db.count("Email Queue Recipient", {"parent": row.name}), 0)
		self.assertEqual(events_of(emails[0], SENT), [])
		self.assertEqual([frappe.parse_json(e.detail)["reason"] for e in events_of(emails[0], SKIPPED)], ["suppressed_before_send"])
		self.assertEqual([r.name for r in queue_rows(emails[1])], [kept.name], "a subscribed contact's mail stays")
		self.assertEqual(campaigns.sweep_suppressed(), 0)

	def test_the_tick_sweeps_before_it_queues(self):
		doc, emails = self._campaign(1)
		confirm_and_send(doc)
		campaigns.tick()
		(row,) = queue_rows(emails[0])
		frappe.db.set_value("Email Queue", row.name, "status", "Sending")
		set_status(emails[0], COMPLAINED)
		frappe.db.set_value("Email Queue", row.name, "status", "Not Sent")
		self.assertEqual(campaigns.tick()["withdrawn"], 1)
		self.assertEqual(queue_rows(emails[0]), [])

	def test_the_sweep_is_scheduled_every_minute_and_the_tick_on_all(self):
		from ffl_core import hooks

		self.assertIn("ffl_core.marketing.campaigns.tick", hooks.scheduler_events["all"])
		self.assertIn("ffl_core.marketing.campaigns.sweep_suppressed", hooks.scheduler_events["cron"]["* * * * *"])

	def test_a_receipt_queued_after_a_campaign_is_flushed_before_it(self):
		from frappe.email.queue import get_queue

		doc, emails = self._campaign(3)
		confirm_and_send(doc)
		campaigns.tick()
		receipt = frappe.sendmail(recipients=[emails[0]], sender=SENDER, subject="Your receipt", message="<p>Thanks</p>", delayed=True)
		campaign_rows = [queue_rows(email)[0].name for email in emails]
		ours = [*campaign_rows, receipt.name]
		# The flush leaves a mail alone for its first ten seconds: every row a minute older, order kept.
		for name in ours:
			frappe.db.set_value("Email Queue", name, "creation", add_to_date(frappe.db.get_value("Email Queue", name, "creation"),
				minutes=-1), update_modified=False)
		order = [row.name for row in get_queue() if row.name in ours]
		self.assertEqual(order[0], receipt.name, "queued last, flushed first")
		self.assertEqual(sorted(order[1:]), sorted(campaign_rows))

	def test_a_scheduled_campaign_queues_nothing_before_its_time(self):
		doc, emails = self._campaign(2, scheduled_at=add_to_date(now_datetime(), hours=2))
		campaigns.schedule(doc.name, _code(doc.name))
		self.assertEqual(status_of_campaign(doc.name), SCHEDULED)
		self.assertEqual(campaigns.tick()["campaigns"], {})
		self.assertEqual((status_of_campaign(doc.name), sum(len(queue_rows(e)) for e in emails)), (SCHEDULED, 0))
		late = audience(self.tag, 1)[0]   # subscribes after the campaign was scheduled
		unsubscribe_page.unsubscribe(emails[0])   # and one leaves
		# Its time comes (the stored time is moved back instead of the clock forward).
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", now_datetime() - timedelta(minutes=1), update_modified=False)
		self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 2, "skipped": 0, "errors": 0, "status": DONE})
		self.assertIsNotNone(frappe.db.get_value(CAMPAIGN, doc.name, "started_at"))
		self.assert_one_mail_each([emails[1], late], doc.name)
		self.assertEqual(queue_rows(emails[0]), [], "the audience is read when the mail is queued")

	def test_a_scheduled_campaign_can_be_cancelled_and_then_never_goes(self):
		doc, emails = self._campaign(1, scheduled_at=add_to_date(now_datetime(), hours=2))
		campaigns.schedule(doc.name, _code(doc.name))
		campaigns.cancel(doc.name)
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", now_datetime() - timedelta(minutes=1), update_modified=False)
		self.assertEqual(campaigns.tick()["campaigns"], {})
		self.assertEqual((status_of_campaign(doc.name), queue_rows(emails[0])), (CANCELLED, []))

	def test_a_scheduled_campaign_taken_back_to_draft_can_be_edited_and_never_goes_by_itself(self):
		at = add_to_date(now_datetime(), hours=2)
		doc, emails = self._campaign(2, scheduled_at=at)
		campaigns.schedule(doc.name, _code(doc.name))
		self.assertTrue(frappe.db.get_value(CAMPAIGN, doc.name, "sent_body"))
		campaigns.back_to_draft(doc.name)
		back = _doc(doc.name)
		self.assertEqual((back.status, back.sent_subject, back.sent_preheader, back.sent_body, back.confirmed_by),
			(DRAFT, None, None, None, None))
		self.assertIsNotNone(back.scheduled_at, "the send time stays, to be changed in the draft")
		# Its time comes: a draft is not sent.
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", now_datetime() - timedelta(minutes=1), update_modified=False)
		self.assertEqual(campaigns.tick()["campaigns"], {})
		self.assertEqual((status_of_campaign(doc.name), sum(len(queue_rows(e)) for e in emails)), (DRAFT, 0))
		# It can be edited, and goes out again only through a new preview and confirmation.
		edited = _doc(doc.name)
		edited.scheduled_at = add_to_date(now_datetime(), hours=3)
		edited.save()
		with self.assertRaises(frappe.ValidationError):
			campaigns.schedule(doc.name, "000000000000")
		campaigns.schedule(doc.name, _code(doc.name))
		self.assertEqual(status_of_campaign(doc.name), SCHEDULED)
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, "sent_body"), BODY)

	def test_a_scheduled_campaign_a_day_past_its_time_goes_back_to_draft_and_says_so(self):
		"""Held (mail off) or nobody there to send it (the server down): the offer in it may be over."""
		for held in (True, False):
			with self.subTest(held=held):
				doc, emails = self._campaign(2, scheduled_at=add_to_date(now_datetime(), hours=2))
				campaigns.schedule(doc.name, _code(doc.name))
				if held:
					self.set_single(SETTINGS, "enabled", 0)
					frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", now_datetime() - timedelta(hours=23), update_modified=False)
					self.assertEqual(campaigns.tick()["campaigns"][doc.name]["status"], SCHEDULED, "late, and still waiting")
				frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", now_datetime() - timedelta(hours=25), update_modified=False)
				self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 0, "skipped": 0, "errors": 0, "status": DRAFT})
				self.set_single(SETTINGS, "enabled", 1)
				self.assertEqual(campaigns.tick()["campaigns"], {})
				self.assertEqual(sum(len(queue_rows(e)) for e in emails), 0)
				late = _doc(doc.name)
				self.assertEqual((late.status, late.sent_subject, late.sent_body, late.confirmed_by), (DRAFT, None, None, None))
				self.assertIn("missed its send time", late.last_error)
				# A new time and a new preview send it, and the note is gone.
				late.scheduled_at = add_to_date(now_datetime(), hours=2)
				late.save()
				campaigns.schedule(doc.name, _code(doc.name))
				self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, ["status", "last_error"]), (SCHEDULED, None))
				campaigns.cancel(doc.name)

	def test_a_held_campaign_taken_back_to_draft_leaves_the_reason_behind(self):
		doc, _emails = self._campaign(1, scheduled_at=add_to_date(now_datetime(), hours=2))
		campaigns.schedule(doc.name, _code(doc.name))
		frappe.db.set_value(CAMPAIGN, doc.name, "last_error", "Mail was off.", update_modified=False)
		campaigns.back_to_draft(doc.name)
		self.assertIsNone(_doc(doc.name).last_error)

	def test_only_a_scheduled_campaign_goes_back_to_draft(self):
		doc, _emails = self._campaign(2)
		for status in (DRAFT, SENDING, PAUSED, DONE, CANCELLED):
			frappe.db.set_value(CAMPAIGN, doc.name, "status", status, update_modified=False)
			with self.subTest(status=status), self.assertRaises(frappe.ValidationError):
				campaigns.back_to_draft(doc.name)
			self.assertEqual(status_of_campaign(doc.name), status)

	def test_a_paused_campaign_can_be_cancelled_and_the_rest_of_it_never_goes(self):
		doc, emails = self._campaign(5)
		confirm_and_send(doc)
		with patch.object(campaigns, "BATCH", 2), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
		campaigns.pause(doc.name)
		sent = [email for email in emails if events_of(email, SENT)]
		self.assertEqual(len(sent), 2)
		campaigns.cancel(doc.name)
		cancelled = _doc(doc.name)
		self.assertEqual(cancelled.status, CANCELLED)
		self.assertIsNotNone(cancelled.finished_at)
		self.assertEqual(cancelled.cancelled_remaining, 3)
		audience(self.tag, 2)   # two more join the tag afterwards: the campaign's number stays
		self.assertEqual(_doc(doc.name).cancelled_remaining, 3)
		for _run in range(2):
			self.assertEqual(campaigns.tick()["campaigns"], {})
		self.assertEqual([email for email in emails if events_of(email, SENT)], sent, "nobody new")
		self.assert_one_mail_each(sent, doc.name)   # what was already queued still goes out
		self.assertEqual(campaigns.push(doc.name)["queued"], 0)
		progress = campaigns.progress(cancelled)
		self.assertEqual((progress["sent"], progress["remaining"]), (2, None))
		with self.assertRaises(frappe.ValidationError):
			campaigns.resume(doc.name)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(CAMPAIGN, doc.name)   # it mailed people: its record stays with their events
		never_sent, _emails = self._campaign(1)
		campaigns.cancel(never_sent.name)
		frappe.delete_doc(CAMPAIGN, never_sent.name)

	def test_a_paused_campaign_queues_nothing_until_it_is_resumed(self):
		doc, emails = self._campaign(5)
		confirm_and_send(doc)
		with patch.object(campaigns, "BATCH", 2), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
			campaigns.pause(doc.name)
			self.assertEqual(campaigns.tick()["campaigns"], {})
			self.assertEqual(campaigns.tick()["campaigns"], {})
			self.assertEqual((status_of_campaign(doc.name), campaigns.stats(doc.name)["sent"]), (PAUSED, 2))
			self.assertEqual(campaigns.progress(_doc(doc.name))["remaining"], 3)
			campaigns.resume(doc.name)
			for _ in range(3):
				campaigns.tick()
		self.assertEqual(status_of_campaign(doc.name), DONE)
		self.assert_one_mail_each(emails, doc.name)

	def test_a_pause_between_two_chunks_of_one_run_stops_the_run(self):
		"""A run reads the campaign's status again for every chunk (each its own transaction)."""
		doc, emails = self._campaign(6)
		confirm_and_send(doc)
		real = campaigns._push_chunk

		def chunk_then_pause(name, *args):
			done = real(name, *args)
			if status_of_campaign(name) == SENDING:
				campaigns.pause(name)
			return done

		with patch.object(campaigns, "CHUNK", 2), patch.object(campaigns, "_push_chunk", side_effect=chunk_then_pause):
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual((report["queued"], report["status"]), (2, PAUSED))
		self.assertEqual((status_of_campaign(doc.name), sum(len(queue_rows(e)) for e in emails)), (PAUSED, 2))

	def test_resuming_needs_bounces_and_complaints_connected_too(self):
		doc, _emails = self._campaign(1)
		confirm_and_send(doc)
		campaigns.pause(doc.name)
		self.set_single(SETTINGS, "sns_confirmed_topic", None)
		with self.assertRaises(frappe.ValidationError):
			campaigns.resume(doc.name)
		self.assertEqual(status_of_campaign(doc.name), PAUSED)

	def test_while_mail_cannot_be_sent_a_campaign_waits_and_says_why(self):
		doc, emails = self._campaign(2)
		confirm_and_send(doc)
		for field, value, reason in (("sns_confirmed_topic", None, "SNS topic"), ("enabled", 0, "switched off"),
				("email_account", "", "Email Account")):
			with self.subTest(field=field):
				saved = frappe.db.get_single_value(SETTINGS, field)
				self.set_single(SETTINGS, field, value)
				self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 0, "skipped": 0, "errors": 0, "status": SENDING})
				self.assertIn(reason, frappe.db.get_value(CAMPAIGN, doc.name, "last_error"))
				self.assertEqual(sum(len(queue_rows(e)) for e in emails), 0)
				self.set_single(SETTINGS, field, saved)
		self.assertEqual(campaigns.tick()["campaigns"][doc.name]["queued"], 2)
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, ["status", "last_error"]), (DONE, None))

	def test_a_mail_that_raises_is_left_pending_and_the_campaign_pauses_with_the_reason(self):
		doc, emails = self._campaign(4)
		confirm_and_send(doc)
		real, bad = mailer.send, emails[1]

		def raises_for_one(contact, *args, **kwargs):
			if contact == bad:
				raise RuntimeError("queue said no")
			return real(contact, *args, **kwargs)

		with patch.object(mailer, "send", side_effect=raises_for_one):
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual(report, {"queued": 3, "skipped": 0, "errors": 1, "status": PAUSED})
		self.assertEqual(frappe.db.get_value(CAMPAIGN, doc.name, "last_error"), "queue said no")
		self.assertEqual((queue_rows(bad), events_of(bad, SENT), events_of(bad, SKIPPED)), ([], [], []))
		self.assert_one_mail_each([e for e in emails if e != bad], doc.name)
		campaigns.resume(doc.name)
		self.assertEqual(campaigns.tick()["campaigns"][doc.name], {"queued": 1, "skipped": 0, "errors": 0, "status": DONE})
		self.assert_one_mail_each(emails, doc.name)

	def test_a_batch_the_database_refused_over_a_contact_that_changed_is_queued_again(self):
		"""A contact changed after the batch read who is pending (an unsubscribe, a bounce, a tag): the
		database refuses the batch's lock on it and rolls the batch back. Not an error of the campaign's:
		the batch is read again and everyone gets the mail once."""
		doc, emails = self._campaign(5)
		confirm_and_send(doc)
		errors = frappe.db.count("Error Log")
		reads_the_status = lambda doctype=None, name=None, field=None, *a, **k: (doctype, name, field) == (CONTACT, emails[3], "status")
		with patch.object(campaigns, "CHUNK", 5), \
				refused("frappe.db.get_value", reads_the_status, back_to=campaigns._CHUNK_SAVEPOINT) as rolled_back:
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual((report, rolled_back.call_count), ({"queued": 5, "skipped": 0, "errors": 0, "status": DONE}, 1))
		self.assert_one_mail_each(emails, doc.name)
		self.assertEqual((frappe.db.get_value(CAMPAIGN, doc.name, "last_error"), frappe.db.count("Error Log")), (None, errors))

	def test_a_batch_refused_every_time_ends_the_run_and_the_next_run_goes_on(self):
		doc, emails = self._campaign(3)
		confirm_and_send(doc)
		reads_a_status = lambda doctype=None, name=None, field=None, *a, **k: (doctype, field) == (CONTACT, "status") and name in emails
		with patch.object(campaigns, "BATCH", 4), patch.object(campaigns, "CHUNK", 2), \
				refused("frappe.db.get_value", reads_a_status, back_to=campaigns._CHUNK_SAVEPOINT, times=99) as rolled_back:
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual((report["queued"], report["errors"], rolled_back.call_count), (0, 0, 2))
		self.assertEqual((status_of_campaign(doc.name), sum(len(queue_rows(e)) for e in emails)), (SENDING, 0))
		self.assertEqual(sum(len(events_of(e, SENT)) for e in emails), 0)
		campaigns.tick()
		self.assert_one_mail_each(emails, doc.name)

	def test_a_run_that_finds_another_run_on_the_campaign_leaves_it_alone(self):
		"""Each chunk locks the campaign's row, skipping a locked one: a row another run holds is not
		returned. (Two connections cannot be had in a test's transaction; the answer is the database's.)"""
		from ffl_core.tests.narrow_stubs import answer_only

		doc, emails = self._campaign(3)
		confirm_and_send(doc)
		locks_the_campaign = lambda doctype=None, *a, **k: doctype == CAMPAIGN and bool(k.get("skip_locked"))
		with answer_only("frappe.db.get_value", locks_the_campaign, return_value=None) as lock:
			report = campaigns.tick()["campaigns"][doc.name]
		lock.assert_called_once_with(CAMPAIGN, doc.name, "name", for_update=True, skip_locked=True)
		self.assertEqual(report, {"queued": 0, "skipped": 0, "errors": 0, "status": None})
		self.assertEqual((sum(len(queue_rows(e)) for e in emails), status_of_campaign(doc.name)), (0, SENDING))
		campaigns.tick()
		self.assert_one_mail_each(emails, doc.name)

	def test_a_sweep_refused_for_one_contact_goes_on_to_the_next(self):
		"""A worker took one of the rows as the sweep came to lock them."""
		doc, emails = self._campaign(2)
		confirm_and_send(doc)
		campaigns.tick()
		for email in emails:
			frappe.db.set_value("Email Queue", {"reference_name": email}, "status", "Sending")
			set_status(email, UNSUBSCRIBED)
			frappe.db.set_value("Email Queue", {"reference_name": email}, "status", "Not Sent")
		with refused("frappe.db.get_values", locks_queued_mail, back_to=None) as rolled_back:
			self.assertEqual(campaigns.sweep_suppressed(), 1)
		self.assertEqual((rolled_back.call_count, sorted(len(queue_rows(e)) for e in emails)), (1, [0, 1]))
		self.assertEqual(campaigns.sweep_suppressed(), 1)
		self.assertEqual([queue_rows(e) for e in emails], [[], []])

	def test_five_failures_in_a_row_pause_the_campaign_at_once(self):
		doc, emails = self._campaign(8)
		confirm_and_send(doc)
		with patch.object(mailer, "send", side_effect=RuntimeError("smtp settings gone")) as send:
			report = campaigns.tick()["campaigns"][doc.name]
		self.assertEqual((report["errors"], report["status"], send.call_count), (5, PAUSED, 5))
		self.assertEqual(sum(len(queue_rows(e)) for e in emails), 0)
		self.assertEqual(sum(len(events_of(e, SENT)) for e in emails), 0, "a mail that was not queued leaves no claim")

	def test_someone_who_joins_the_audience_while_it_is_sending_gets_it_and_afterwards_does_not(self):
		doc, emails = self._campaign(3)
		confirm_and_send(doc)
		with patch.object(campaigns, "BATCH", 2), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
			joined = audience(self.tag, 1)[0]
			campaigns.tick()
			campaigns.tick()
		self.assertEqual(status_of_campaign(doc.name), DONE)
		self.assert_one_mail_each([*emails, joined], doc.name)
		late = audience(self.tag, 1)[0]
		campaigns.tick()
		self.assertEqual(queue_rows(late), [])


class TestFailedMail(CampaignTestCase):
	"""Frappe marks a mail "Error" with a plain UPDATE once its retries run out; the tick finds those."""

	def test_a_mail_the_queue_gave_up_on_is_a_failed_event_once(self):
		tag = slug("tag")
		emails = audience(tag, 2)
		doc = make_campaign(tag=tag)
		confirm_and_send(doc)
		campaigns.tick()
		(row,) = queue_rows(emails[0])
		frappe.db.set_value("Email Queue", row.name, {"status": "Error",
			"error": "Traceback (most recent call last):\n  File x\nsmtplib.SMTPDataError: (454, b'Throttling failure')\n"})
		self.assertEqual(campaigns.tick()["failed"], 1)
		(failed,) = events_of(emails[0], FAILED)
		self.assertEqual((failed.campaign, failed.dedupe_key), (doc.name, f"failed:{row.name}"))
		self.assertEqual(frappe.parse_json(failed.detail), {"queue": row.name, "error": "smtplib.SMTPDataError: (454, b'Throttling failure')"})
		self.assertEqual(campaigns.tick()["failed"], 0)
		self.assertEqual(len(events_of(emails[0], FAILED)), 1)
		stats = campaigns.stats(doc.name)
		self.assertEqual((stats["sent"], stats["failed"]), (2, 1))
		self.assertEqual(events_of(emails[1], FAILED), [])

	def test_a_failed_mail_that_goes_out_on_retry_is_no_longer_counted(self):
		tag = slug("tag")
		(email,) = audience(tag, 1)
		doc = make_campaign(tag=tag)
		confirm_and_send(doc)
		campaigns.tick()
		(row,) = queue_rows(email)
		frappe.db.set_value("Email Queue", row.name, "status", "Error")
		campaigns.tick()
		self.assertEqual(campaigns.stats(doc.name)["failed"], 1)
		frappe.db.set_value("Email Queue", row.name, "status", "Sent")   # someone pressed Retry and it went
		campaigns.tick()
		self.assertEqual((campaigns.stats(doc.name)["failed"], events_of(email, FAILED)), (0, []))

	def test_only_marketing_mail_is_looked_at(self):
		email = contact(SUBSCRIBED)
		receipt = frappe.sendmail(recipients=[email], sender=SENDER, subject="Your receipt", message="<p>Thanks</p>", delayed=True)
		frappe.db.set_value("Email Queue", receipt.name, "status", "Error")
		before = frappe.db.count("Marketing Event", {"kind": FAILED})
		campaigns.record_failures()
		self.assertEqual(frappe.db.count("Marketing Event", {"kind": FAILED}), before)

	def test_frappe_still_writes_error_without_a_document_event(self):
		"""Why this is a scan and not a hook: both places that set "Error" go through update_status ->
		update_db -> frappe.db.set_value, which runs no document event."""
		import inspect

		from frappe.email import queue
		from frappe.email.doctype.email_queue import email_queue

		self.assertIn('{"status": "Error"}', inspect.getsource(email_queue.SendMailContext.__exit__))
		self.assertIn("self.queue_doc.update_status(**update_fields, commit=True)", inspect.getsource(email_queue.SendMailContext.__exit__))
		self.assertIn('{"status": "Error"}', inspect.getsource(queue.retry_sending_emails))
		self.assertIn("frappe.db.set_value(self.DOCTYPE, self.name, kwargs)", inspect.getsource(email_queue.EmailQueue.update_db))


class TestStats(CampaignTestCase):
	def test_a_campaigns_numbers_come_from_its_events(self):
		tag = slug("tag")
		emails = audience(tag, 4)
		doc = make_campaign(tag=tag)
		self.set_single(SETTINGS, "track_opens", 1)
		self.set_single(SETTINGS, "track_clicks", 1)
		confirm_and_send(doc)
		campaigns.tick()
		link = "https://shop.example.com/new"
		for email in emails[:2]:
			track.open(c=doc.name, t=contact_token(email))
		track.open(c=doc.name, t=contact_token(emails[0]))   # a second open of the same mail
		for url in (link, link + "?b=2", link):
			track.click(u=url, c=doc.name, t=contact_token(emails[0]), s=track.sign(track.CLICK, url))
		frappe.db.set_value("Email Queue", {"reference_name": ("in", emails)}, "status", "Sent")   # they went out
		unsubscribe_page.unsubscribe(emails[1], campaign=doc.name)
		# A bounce and a complaint, filed the way the SES feedback files them (providers.ses, tested there).
		set_status(emails[2], BOUNCED, campaign=doc.name)
		log_event(emails[3], BOUNCED, campaign=doc.name)   # a transient bounce: logged, the status kept
		set_status(emails[3], COMPLAINED, campaign=doc.name)
		other = make_campaign(tag=tag)
		self.assertEqual(campaigns.stats(doc.name), {"campaign": doc.name, "sent": 4, "skipped": 0, "skip_reasons": {},
			"failed": 0, "opened": 2, "clicked": 1, "clicks": 2, "bounced": 2, "complained": 1, "unsubscribed": 1,
			"delivered": 0, "orders": 0, "revenue": 0})
		self.assertEqual(campaigns.stats(other.name)["sent"], 0)
		self.assertEqual(campaigns.progress(_doc(doc.name))["remaining"], None)


class _Session:
	"""An SMTP session that records the mail handed to it; *fail* raises for those recipients."""

	def __init__(self, fail=()):
		self.sent, self.fail = [], set(fail)

	def has_extn(self, name):
		return False

	def sendmail(self, from_addr, to_addrs, msg, **kwargs):
		if to_addrs in self.fail:
			raise ConnectionError("the mail server went away")
		self.sent.append(to_addrs)


class _Server:
	def __init__(self, fail=()):
		self.session, self.quits = _Session(fail), 0

	def quit(self):
		self.quits += 1


class TestDelivery(CampaignTestCase):
	def setUp(self):
		super().setUp()
		self.tag = slug("tag")

	def _sending(self, count: int):
		emails = audience(self.tag, count)
		doc = make_campaign(tag=self.tag)
		confirm_and_send(doc)
		return doc, emails

	def _jobs(self, method: str) -> list[dict]:
		return [kwargs for name, kwargs in self.enqueued if name == f"ffl_core.marketing.campaigns.{method}"]

	def test_a_queued_batch_goes_to_a_send_job(self):
		doc, emails = self._sending(5)
		campaigns.tick()
		[job] = self._jobs("run")
		self.assertEqual(job["queue"], "long")
		self.assertEqual((job["name"], job["more"]), (doc.name, False), "nobody is left after a batch that was not full")
		self.assertEqual(sorted(job["rows"]), sorted(queue_rows(email)[0].name for email in emails))

	def test_a_tick_leaves_a_campaign_to_the_send_job_that_holds_it(self):
		doc, emails = self._sending(3)
		self.assertTrue(campaigns._take(doc.name))
		self.addCleanup(campaigns._release, doc.name)
		self.assertFalse(campaigns._take(doc.name), "one hold at a time")
		self.assertIsNone(campaigns.tick()["campaigns"][doc.name]["status"])
		self.assertEqual(sum(len(queue_rows(email)) for email in emails), 0)
		self.assertEqual(self.enqueued, [])

	def test_the_send_job_lets_go_when_nobody_is_left(self):
		doc, _ = self._sending(1)
		self.assertTrue(campaigns._take(doc.name))
		with patch.object(campaigns, "deliver"):
			campaigns.run(doc.name, [], False)
		self.assertTrue(campaigns._take(doc.name), "released")
		campaigns._release(doc.name)

	def test_the_rate_is_the_default_until_it_is_set(self):
		self.set_single(SETTINGS, "send_rate", 0)
		self.assertEqual(campaigns.send_rate(), campaigns.DEFAULT_RATE)
		self.set_single(SETTINGS, "send_rate", 35)
		self.assertEqual(campaigns.send_rate(), 35)

	def _run_jobs(self, deliver):
		"""Run the recorded send jobs one after another, each with *deliver* standing in for the mail server."""
		with patch.object(campaigns, "deliver", side_effect=deliver):
			while self._jobs("run"):
				job = self._jobs("run")[0]
				self.enqueued.clear()
				campaigns.run(job["name"], job["rows"], job["more"])

	def test_each_batch_is_queued_after_the_last_was_sent(self):
		doc, emails = self._sending(7)
		calls = []
		with patch.object(campaigns, "BATCH", 3), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
			self._run_jobs(lambda rows, rate, renew: calls.append((len(rows), campaigns.stats(doc.name)["sent"])))
		self.assertEqual(calls, [(3, 3), (3, 6), (1, 7)], "one batch in the queue at a time")
		self.assertEqual(status_of_campaign(doc.name), DONE)
		self.assertEqual({email: len(queue_rows(email)) for email in emails}, dict.fromkeys(emails, 1))

	def test_a_pause_stops_the_send_jobs_after_the_batch_in_the_queue(self):
		doc, emails = self._sending(7)
		with patch.object(campaigns, "BATCH", 3), patch.object(campaigns, "CHUNK", 2):
			campaigns.tick()
			self._run_jobs(lambda rows, rate, renew: campaigns.pause(doc.name))
		self.assertEqual(status_of_campaign(doc.name), PAUSED)
		self.assertEqual(campaigns.stats(doc.name)["sent"], 3)

	def test_campaigns_sending_at_once_share_the_rate(self):
		first, _ = self._sending(1)
		second = make_campaign(tag=self.tag)
		confirm_and_send(second)
		self.set_single(SETTINGS, "send_rate", 10)
		with patch.object(campaigns, "deliver") as deliver:
			campaigns.run(first.name, [], False)
		self.assertEqual(deliver.call_args.args[1], 5)

	def _deliver(self, names, rate, server):
		"""Run deliver with *server* as the mail server, on a clock that only sleeping moves; the seconds slept."""
		from frappe.email.doctype.email_account.email_account import EmailAccount

		clock = [0.0]
		with patch.object(EmailAccount, "get_smtp_server", return_value=server) as opened, \
				patch.object(campaigns.time, "monotonic", side_effect=lambda: clock[0]), \
				patch.object(campaigns.time, "sleep", side_effect=lambda s: clock.__setitem__(0, clock[0] + s)), \
				patch.object(frappe.db, "commit"), patch.dict(frappe.flags, {"mute_emails": False, "testing_email": True}):
			handed = campaigns.deliver(names, rate)
		self.assertEqual(opened.call_count, 1, "one connection for the whole share")
		return handed, clock[0]

	def test_deliver_sends_each_mail_over_one_connection_at_the_rate(self):
		doc, emails = self._sending(5)
		campaigns.tick()
		rows = [queue_rows(email)[0].name for email in emails]
		# One taken back (an unsubscribe deletes it) and one the flush sent already: both passed over.
		frappe.db.delete("Email Queue Recipient", {"parent": rows[0]})
		frappe.db.delete("Email Queue", {"name": rows[0]})
		frappe.db.set_value("Email Queue", rows[1], "status", "Sent")
		server = _Server()
		handed, slept = self._deliver(rows, 2, server)
		self.assertEqual(handed, 3)
		self.assertEqual(server.session.sent, emails[2:])
		self.assertEqual(slept, 1.0, "three mails at two a second: two half-second waits")
		self.assertEqual(server.quits, 1)
		self.assertEqual({frappe.db.get_value("Email Queue", name, "status") for name in rows[2:]}, {"Sent"})

	def test_a_mail_the_server_refuses_stays_in_the_queue_for_the_flush(self):
		doc, emails = self._sending(3)
		campaigns.tick()
		rows = [queue_rows(email)[0].name for email in emails]
		server = _Server(fail={emails[0]})
		handed, _slept = self._deliver(rows, 100, server)
		self.assertEqual(handed, 2)
		self.assertEqual(server.session.sent, emails[1:])
		failed = frappe.db.get_value("Email Queue", rows[0], ["status", "retry"], as_dict=True)
		self.assertEqual((failed.status, failed.retry), ("Not Sent", 1))
