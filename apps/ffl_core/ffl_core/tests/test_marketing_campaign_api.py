"""The template and campaign endpoints (ffl_core.api.marketing_campaigns): what each returns, who may
call it (marketing staff read templates and write, preview and test campaigns; only a manager writes or
tests a template, and sends, schedules, resumes, cancels or takes a campaign back to draft),
and that a staff member's own writes cannot do what the endpoints refuse. Real documents and queue rows."""
from __future__ import annotations

import frappe

from ffl_core.tests.http_methods import allowed_methods
from frappe.utils import add_to_date, now_datetime

from ffl_core.api import marketing_campaigns as api
from ffl_core.marketing import SETTINGS, campaigns, templating
from ffl_core.marketing.campaigns import CANCELLED, DONE, DRAFT, PAUSED, SCHEDULED, SENDING
from ffl_core.marketing.contacts import NOT_SUBSCRIBED, SENT, UNSUBSCRIBED, set_status
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_campaign_support import (BODY, SAMPLE, SUBJECT, CampaignTestCase, audience, make_template,
	slug, status_of_campaign)
from ffl_core.tests.marketing_mail_support import html_of, queue_rows
from ffl_core.tests.marketing_support import events_of, status_of

STAFF = "mkt-campaign-staff@example.com"
MANAGER = "mkt-campaign-manager@example.com"
CLERK = "mkt-campaign-clerk@example.com"


class ApiCase(CampaignTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(STAFF, "Marketing User")
		user(MANAGER, "Sales Manager")
		user(CLERK, "Sales User")

	def as_user(self, who: str):
		frappe.set_user(who)
		self.addCleanup(frappe.set_user, "Administrator")


class TestRoleAndMethods(ApiCase):
	def test_marketing_staff_write_campaigns_only_read_templates_and_delete_neither(self):
		self.as_user(STAFF)
		for ptype in ("read", "write", "create"):
			self.assertTrue(frappe.has_permission("Marketing Campaign", ptype), ptype)
		self.assertTrue(frappe.has_permission("Marketing Template", "read"))
		for ptype in ("write", "create"):
			self.assertFalse(frappe.has_permission("Marketing Template", ptype), ptype)
		for doctype in ("Marketing Template", "Marketing Campaign"):
			self.assertFalse(frappe.has_permission(doctype, "delete"), doctype)
		frappe.set_user(CLERK)
		for doctype in ("Marketing Template", "Marketing Campaign"):
			self.assertFalse(frappe.has_permission(doctype, "read"), doctype)

	def test_reads_are_get_and_writes_are_post(self):
		reads = (api.template_list, api.template_get, api.campaign_list, api.campaign_get, api.campaign_audience,
			api.campaign_preview, api.campaign_stats)
		writes = (api.template_save, api.template_preview, api.template_test, api.campaign_save, api.campaign_test,
			api.campaign_send, api.campaign_schedule, api.campaign_pause, api.campaign_resume, api.campaign_cancel,
			api.campaign_back_to_draft)
		for fns, method in ((reads, "GET"), (writes, "POST")):
			for fn in fns:
				self.assertIn(fn, frappe.whitelisted)
				self.assertEqual(allowed_methods(fn), [method], fn.__name__)


class TestTemplateEndpoints(ApiCase):
	def test_a_manager_writes_reads_and_previews_a_template(self):
		self.as_user(MANAGER)
		name = slug("tpl")
		saved = api.template_save(name, subject=SUBJECT, body=BODY, preheader="{{ headline }}", sample=SAMPLE)
		self.assertEqual({k: saved[k] for k in ("name", "subject", "preheader", "body", "sample", "created")},
			{"name": name, "subject": SUBJECT, "preheader": "{{ headline }}", "body": BODY, "sample": SAMPLE, "created": True})
		self.assertEqual(api.template_get(name)["body"], BODY)
		self.assertIn(name, [row["name"] for row in api.template_list(search=name[4:])])
		changed = api.template_save(name, subject="Only the subject, {{ headline }}")
		self.assertEqual((changed["created"], changed["subject"], changed["body"], changed["sample"]),
			(False, "Only the subject, {{ headline }}", BODY, SAMPLE))
		preview = api.template_preview(name)
		self.assertEqual((preview["subject"], preview["problems"]), ("Only the subject, New arrivals", []))
		self.assertIn("Hello Alex, use code SPRING10", preview["html"])
		self.assertIn('id="mkt-footer"', preview["html"])
		self.assertIn("Unsubscribe: ", preview["text"])

	def test_marketing_staff_read_and_preview_a_template_but_do_not_save_or_test_it(self):
		template = make_template()
		self.as_user(STAFF)
		self.assertEqual(api.template_get(template.name)["body"], BODY)
		self.assertIn(template.name, [row["name"] for row in api.template_list(search=template.name[4:])])
		self.assertIn("use code SPRING10", api.template_preview(template.name)["html"])
		for call in (lambda: api.template_save(template.name, subject="Changed {{ headline }}"),
				lambda: api.template_save(slug("tpl"), subject=SUBJECT, body=BODY), lambda: api.template_test(template.name)):
			with self.assertRaises(frappe.PermissionError):
				call()
		with self.assertRaises(frappe.PermissionError):
			doc = frappe.get_doc("Marketing Template", template.name)
			doc.subject = "Changed {{ headline }}"
			doc.save()
		self.assertEqual(frappe.db.get_value("Marketing Template", template.name, "subject"), SUBJECT)
		self.assertEqual(queue_rows(STAFF), [])

	def test_a_template_that_fails_the_checks_is_not_saved(self):
		self.as_user(MANAGER)
		name = slug("tpl")
		with self.assertRaises(templating.TemplateError) as refused:
			api.template_save(name, subject="Hi", body='<p>{{ frappe.db }}</p>')
		self.assertIn("does not render", str(refused.exception))
		with self.assertRaises(templating.TemplateError) as refused:
			api.template_save(name, subject="Hi", body='<div style="display:flex"><a href="#">x</a></div>')
		for part in ("goes nowhere", "tables"):
			self.assertIn(part, str(refused.exception))
		self.assertFalse(frappe.db.exists("Marketing Template", name))

	def test_a_preview_of_text_that_is_not_saved_lists_what_is_wrong_instead_of_refusing(self):
		saved = make_template()
		self.as_user(STAFF)
		preview = api.template_preview(subject="Hi {{ contact.first_name }}", body='<p><a href="#">x</a></p>')
		self.assertEqual(preview["subject"], "Hi Alex")
		self.assertEqual(len(preview["problems"]), 1)
		broken = api.template_preview(subject="Hi", body="<p>{{ frappe.db }}</p>")
		self.assertEqual((broken["html"], len(broken["problems"])), (None, 1))
		edited = api.template_preview(saved.name, body="<p>{{ code }}</p>", sample={"headline": "x", "code": "NEW"})
		self.assertIn("<p>NEW</p>", edited["html"])
		self.assertEqual(frappe.db.get_value("Marketing Template", saved.name, "body"), BODY, "a preview saves nothing")

	def test_a_preview_for_a_real_contact(self):
		(email,) = audience(slug("tag"), 1, first_name="Robin")
		template = make_template()
		self.as_user(STAFF)
		self.assertIn("Hello Robin,", api.template_preview(template.name, contact=email)["html"])
		with self.assertRaises(frappe.DoesNotExistError):
			api.template_preview(template.name, contact="nobody@example.org")

	def test_a_template_test_goes_to_the_sender_only(self):
		template = make_template()
		self.as_user(MANAGER)
		out = api.template_test(template.name)
		self.assertEqual(out, {"queued": True, "email": MANAGER, "status": NOT_SUBSCRIBED})
		(row,) = queue_rows(MANAGER)
		self.assertIn("use code SPRING10", html_of(row.message))
		(sent,) = events_of(MANAGER, SENT)
		self.assertTrue(sent.campaign.startswith("test:"))

	def test_who_may_not(self):
		template = make_template()
		self.as_user(CLERK)
		for call in (lambda: api.template_list(), lambda: api.template_get(template.name), lambda: api.template_preview(template.name),
				lambda: api.template_save(slug("tpl"), subject="x", body="<p>x</p>"), lambda: api.template_test(template.name)):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_preview_works_while_marketing_is_off(self):
		template = make_template()
		self.set_single(SETTINGS, "enabled", 0)
		self.as_user(MANAGER)
		preview = api.template_preview(template.name)
		self.assertTrue(preview["html"])
		self.assertEqual(preview["problems"], [])
		with self.assertRaises(frappe.ValidationError):
			api.template_test(template.name)

	def test_everything_else_is_refused_while_marketing_is_off(self):
		template = make_template()
		self.set_single(SETTINGS, "enabled", 0)
		for call in (lambda: api.template_list(), lambda: api.template_get(template.name), lambda: api.campaign_list(),
				lambda: api.template_save(slug("tpl"), subject="x", body="<p>x</p>"), lambda: api.campaign_stats("x")):
			with self.assertRaises(frappe.ValidationError) as refused:
				call()
			self.assertIn("switched off", str(refused.exception))


class TestCampaignEndpoints(ApiCase):
	def setUp(self):
		super().setUp()
		self.tag = slug("tag")
		self.emails = audience(self.tag, 3, first_name="Pat")
		self.template = make_template()

	def _draft(self, **fields) -> str:
		key = slug("camp")
		api.campaign_save(key, template=self.template.name, variables=SAMPLE, include_tags=[self.tag], **fields)
		return key

	def test_a_campaign_is_made_from_its_name(self):
		self.as_user(STAFF)
		made = api.campaign_save(title="Spring sale", template=self.template.name, include_tags=[self.tag])
		self.assertTrue(made["created"])
		self.assertEqual(made["title"], "Spring sale")
		self.assertTrue(made["campaign"].startswith("spring-sale-"))
		renamed = api.campaign_save(made["campaign"], title="Spring sale, first week")
		self.assertEqual((renamed["campaign"], renamed["title"], renamed["created"]),
			(made["campaign"], "Spring sale, first week", False))
		with self.assertRaises(frappe.MandatoryError):
			api.campaign_save(template=self.template.name, include_tags=[self.tag])

	def test_marketing_staff_build_preview_and_test_a_campaign(self):
		self.as_user(STAFF)
		key = slug("camp")
		other = slug("tag")   # a tag nobody has: a fixed name would count whoever the site already tagged with it
		created = api.campaign_save(key, template=self.template.name, variables=SAMPLE, include_tags=[self.tag, other],
			exclude_tags="staff, test")
		self.assertEqual({k: created[k] for k in ("campaign", "status", "template", "all_subscribed", "include_tags", "exclude_tags",
			"variables", "utm_campaign", "created")}, {"campaign": key, "status": DRAFT, "template": self.template.name,
			"all_subscribed": False, "include_tags": [self.tag, other], "exclude_tags": ["staff", "test"], "variables": SAMPLE,
			"utm_campaign": key, "created": True})
		changed = api.campaign_save(key, exclude_tags=[], utm_campaign="spring-sale")
		self.assertEqual((changed["created"], changed["exclude_tags"], changed["include_tags"], changed["utm_campaign"]),
			(False, [], [self.tag, other], "spring-sale"))
		self.assertEqual(api.campaign_get(key)["stats"]["remaining"], 3)
		self.assertIn(key, [row["campaign"] for row in api.campaign_list(status=DRAFT, limit=200)])
		who = api.campaign_audience(key)
		self.assertEqual((who["recipients"], who["sample"]), (3, self.emails))
		preview = api.campaign_preview(key)
		self.assertEqual((preview["recipients"], preview["subject"], preview["to"]), (3, "Pat, New arrivals", self.emails[0]))
		self.assertIn("utm_campaign=spring-sale", preview["html"])
		self.assertRegex(preview["confirm"], r"^[0-9a-f]{12}$")
		out = api.campaign_test(key)
		self.assertEqual(out, {"queued": True, "email": STAFF, "status": NOT_SUBSCRIBED})
		self.assertEqual(len(queue_rows(STAFF)), 1)
		self.assertEqual(api.campaign_test(key)["queued"], True, "a test can be sent again")
		self.assertEqual(len(queue_rows(STAFF)), 2)
		stats = api.campaign_stats(key)
		self.assertEqual((stats["sent"], sum(len(queue_rows(e)) for e in self.emails)), (0, 0), "a test takes nothing from the campaign")
		self.assertEqual(status_of_campaign(key), DRAFT)

	def test_marketing_staff_cannot_send_schedule_resume_or_cancel(self):
		key = self._draft()
		later = self._draft(scheduled_at=str(add_to_date(now_datetime(), hours=2)))
		paused = self._draft()
		campaigns.send(paused, campaigns.preview(campaigns.get(paused))["confirm"])
		campaigns.pause(paused)
		self.as_user(STAFF)
		code, later_code = api.campaign_preview(key)["confirm"], api.campaign_preview(later)["confirm"]
		for call in (lambda: api.campaign_send(key, code), lambda: api.campaign_schedule(later, later_code),
				lambda: api.campaign_cancel(key), lambda: api.campaign_cancel(later), lambda: api.campaign_resume(paused)):
			with self.assertRaises(frappe.PermissionError):
				call()
		self.assertEqual([status_of_campaign(name) for name in (key, later, paused)], [DRAFT, DRAFT, PAUSED])
		# Nor by writing the document they may write.
		doc = frappe.get_doc("Marketing Campaign", key)
		doc.status = SENDING
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		made = frappe.get_doc({"doctype": "Marketing Campaign", "key": slug("camp"), "template": self.template.name,
			"include_tags": self.tag, "status": SENDING, "sent_body": BODY, "sent_subject": "x"}).insert()
		self.assertEqual((made.status, made.sent_body, status_of_campaign(made.name)), (DRAFT, None, DRAFT))
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Marketing Campaign", made.name)
		frappe.set_user("Administrator")
		campaigns.tick()
		self.assertEqual(sum(len(queue_rows(e)) for e in self.emails), 0)

	def test_a_manager_sends_with_the_code_and_pauses_and_resumes(self):
		key = self._draft()
		self.as_user(MANAGER)
		with self.assertRaises(frappe.ValidationError):
			api.campaign_send(key, "000000000000")
		out = api.campaign_send(key, api.campaign_preview(key)["confirm"])
		self.assertEqual((out["campaign"], out["status"]), (key, SENDING))
		self.assertEqual(frappe.db.get_value("Marketing Campaign", key, "confirmed_by"), MANAGER)
		self.assertEqual(api.campaign_pause(key), {"campaign": key, "status": PAUSED})
		campaigns.tick()
		self.assertEqual(sum(len(queue_rows(e)) for e in self.emails), 0)
		listed = {row["campaign"]: row["stats"] for row in api.campaign_list(limit=200)}
		self.assertEqual((listed[key]["sent"], listed[key]["remaining"]), (0, 3), "the list counts who is still to come")
		self.assertEqual(api.campaign_resume(key), {"campaign": key, "status": SENDING})
		campaigns.tick()
		self.assertNotIn("remaining", {r["campaign"]: r["stats"] for r in api.campaign_list(limit=200)}[key])
		got = api.campaign_get(key)
		self.assertEqual((got["status"], got["stats"]["sent"], got["stats"]["remaining"], got["sent_body"]), (DONE, 3, None, BODY))
		self.assertIsNone(api.campaign_preview(key)["confirm"], "only a draft has a code")

	def test_marketing_staff_may_pause(self):
		key = self._draft()
		campaigns.send(key, campaigns.preview(campaigns.get(key))["confirm"])
		self.as_user(STAFF)
		self.assertEqual(api.campaign_pause(key)["status"], PAUSED)

	def test_a_manager_schedules_and_cancels(self):
		at = add_to_date(now_datetime(), hours=3).replace(microsecond=0)
		key = self._draft(scheduled_at=at.isoformat())
		self.as_user(MANAGER)
		out = api.campaign_schedule(key, api.campaign_preview(key)["confirm"])
		self.assertEqual((out["status"], out["scheduled_at"]), (SCHEDULED, at))
		self.assertEqual(api.campaign_cancel(key), {"campaign": key, "status": CANCELLED})
		with self.assertRaises(frappe.ValidationError):
			api.campaign_save(key, include_tags=["other"])

	def test_a_manager_takes_a_scheduled_campaign_back_to_draft_and_staff_cannot(self):
		key = self._draft(scheduled_at=add_to_date(now_datetime(), hours=3).replace(microsecond=0).isoformat())
		self.as_user(MANAGER)
		api.campaign_schedule(key, api.campaign_preview(key)["confirm"])
		self.as_user(STAFF)
		with self.assertRaises(frappe.PermissionError):
			api.campaign_back_to_draft(key)
		self.assertEqual(status_of_campaign(key), SCHEDULED)
		self.as_user(MANAGER)
		self.assertEqual(api.campaign_back_to_draft(key), {"campaign": key, "status": DRAFT})
		got = api.campaign_get(key)
		self.assertEqual((got["status"], got["sent_body"], got["confirmed_by"]), (DRAFT, None, None))
		changed = api.campaign_save(key, exclude_tags=["staff"])
		self.assertEqual(changed["exclude_tags"], ["staff"], "a draft again: it can be changed")
		with self.assertRaises(frappe.ValidationError):
			api.campaign_back_to_draft(key)
		self.assertEqual(api.campaign_schedule(key, api.campaign_preview(key)["confirm"])["status"], SCHEDULED)

	def test_a_manager_cancels_a_paused_campaign_and_staff_cannot(self):
		key = self._draft()
		self.as_user(MANAGER)
		api.campaign_send(key, api.campaign_preview(key)["confirm"])
		with self.assertRaises(frappe.ValidationError):
			api.campaign_cancel(key)   # being sent: paused first
		self.as_user(STAFF)
		api.campaign_pause(key)
		with self.assertRaises(frappe.PermissionError):
			api.campaign_cancel(key)
		self.as_user(MANAGER)
		self.assertEqual(api.campaign_cancel(key), {"campaign": key, "status": CANCELLED})
		got = api.campaign_get(key)
		self.assertEqual((got["status"], got["stats"]["remaining"], got["finished_at"] is not None), (CANCELLED, None, True))
		self.assertEqual(api.campaign_preview(self._draft())["in_flight"], [])

	def test_a_send_time_is_read_with_its_offset_and_cleared_by_an_empty_one(self):
		key = self._draft(scheduled_at="2031-05-01T18:00:00Z")
		stored = frappe.db.get_value("Marketing Campaign", key, "scheduled_at")
		self.assertEqual(stored, campaigns.contacts.to_system_datetime("2031-05-01T18:00:00Z"))
		self.assertIsNone(api.campaign_save(key, scheduled_at="")["scheduled_at"])
		with self.assertRaises(frappe.ValidationError):
			api.campaign_save(key, scheduled_at="next tuesday")

	def test_a_sales_user_reaches_none_of_it(self):
		key = self._draft()
		self.as_user(CLERK)
		for call in (lambda: api.campaign_list(), lambda: api.campaign_get(key), lambda: api.campaign_audience(key),
				lambda: api.campaign_preview(key), lambda: api.campaign_save(slug("camp"), template=self.template.name),
				lambda: api.campaign_test(key), lambda: api.campaign_send(key, "x"), lambda: api.campaign_schedule(key, "x"),
				lambda: api.campaign_pause(key), lambda: api.campaign_resume(key), lambda: api.campaign_cancel(key),
				lambda: api.campaign_back_to_draft(key)):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_a_campaign_that_is_not_there(self):
		for call in (api.campaign_get, api.campaign_audience, api.campaign_preview, api.campaign_test, api.campaign_pause):
			with self.subTest(call=call.__name__), self.assertRaises(frappe.DoesNotExistError):
				call(slug("nothing"))

	def test_someone_who_unsubscribed_gets_no_test(self):
		key = self._draft()
		user(MANAGER, "Sales Manager")
		campaigns.contacts.get_or_create(MANAGER)
		set_status(MANAGER, UNSUBSCRIBED)
		self.as_user(MANAGER)
		self.assertEqual(api.campaign_test(key), {"queued": False, "email": MANAGER, "status": UNSUBSCRIBED})
		self.assertEqual(queue_rows(MANAGER), [])
		self.assertEqual(status_of(MANAGER), UNSUBSCRIBED)
