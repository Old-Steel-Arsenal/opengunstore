"""Stored marketing templates (ffl_core.marketing.templating, the Marketing Template DocType): what a
template can reach in the sandbox and what it cannot, what is escaped, and what is refused on save
(links, images, layout, style blocks, tags, character references). Real renders, real documents."""
from __future__ import annotations

import frappe

from ffl_core.marketing import mailer, templating
from ffl_core.marketing.contacts import SUBSCRIBED
from ffl_core.marketing.templating import Stored, TemplateError
from ffl_core.tests.marketing_campaign_support import BODY, SAMPLE, SUBJECT, make_template, slug
from ffl_core.tests.marketing_mail_support import MailTestCase, contact

LINK = '<a href="{{ track(link) }}">Shop</a>'


def _problems(body: str, subject: str = "Hello", preheader: str = "", sample: dict | None = None) -> list[str]:
	return templating.problems(Stored(subject, preheader, body), SAMPLE if sample is None else sample)


class TestSandbox(MailTestCase):
	"""A template reaches the recipient, the store, track() and the send's variables. Nothing else."""

	def test_what_a_template_can_print(self):
		email = contact(SUBSCRIBED, first_name="Pat", last_name="Doe")
		subject, html = mailer.render_stored(Stored(SUBJECT, "{{ headline }}", BODY + "<p>{{ contact.last_name }} {{ contact.email }}</p>"),
			SAMPLE, email=email, campaign="c1")
		self.assertEqual(subject, "Pat, New arrivals")
		for part in ("Hello Pat, use code SPRING10 at FFL Test.", f"<p>Doe {email}</p>", 'href="https://shop.example.com/new?a=1"'):
			self.assertIn(part, html)

	def test_names_outside_the_whitelist_do_not_exist(self):
		for expression in ("frappe.db", "frappe.get_all('Marketing Contact')", "frappe.session.user", "get_doc('User', 'Administrator')",
				"contacts", "unsubscribe_url", "open_pixel_url", "subject", "range(3)", "dict(a=1)", "lipsum()",
				"config", "request", "contact.customer", "contact.status", "brand.nothing"):
			with self.subTest(expression=expression):
				found = _problems(f"<p>{{{{ {expression} }}}}</p>")
				self.assertEqual(len(found), 1, found)
				self.assertIn("does not render", found[0])

	def test_there_is_no_filter_that_pads_to_a_width(self):
		for expression in ("'x'|center(99999999)", "'%099999999d'|format(1)", "'x'|indent(99999999)"):
			with self.subTest(expression=expression):
				found = _problems(f"<p>{{{{ {expression} }}}}</p>")
				self.assertEqual(len(found), 1, found)
				self.assertIn("No filter named", found[0])

	def test_python_internals_are_refused(self):
		for expression in ("''.__class__", "contact.__class__", "().__class__.__bases__", "track.__globals__",
				"brand.__init__", "contact|attr('__class__')", "'{0.__class__}'.format(contact)",
				"'%s' % contact.__class__", "contact.items.__self__.__class__", "brand.update({'name': 'x'})",
				"'x' * 99999999", "2 ** 99999999", "[1] * 99999999", "'%099999999d' % 1", "'x'.ljust(99999999)",
				"'x'.center(99999999)", "'x'.zfill(99999999)", "'{:>99999999}'.format('x')"):
			with self.subTest(expression=expression):
				found = _problems(f"<p>{{{{ {expression} }}}}</p>")
				self.assertEqual(len(found), 1, found)
				self.assertIn("does not render", found[0])

	def test_tags_that_reach_outside_the_template_are_refused(self):
		for source in ('{% include "base.html" %}', '{% extends "base.html" %}', '{% import "base.html" as b %}',
				'{% from "base.html" import x %}', "{% autoescape false %}{{ code }}{% endautoescape %}",
				"{{ code|safe }}", "{% if %}"):
			with self.subTest(source=source):
				found = _problems(f"<p>{source}</p>")
				self.assertEqual(len(found), 1, found)
				with self.assertRaises(TemplateError):
					templating.render(Stored("Hello", "", f"<p>{source}</p>"), SAMPLE, contact={}, brand={}, track=str)

	def test_every_value_is_escaped_in_the_body_and_plain_in_the_subject(self):
		email = contact(SUBSCRIBED, first_name="Pat & Co")
		subject, html = mailer.render_stored(Stored("{{ contact.first_name }}: {{ code }}", "{{ code }}", "<p>{{ contact.first_name }} {{ code }}</p>"),
			{"code": "<script>alert(1)</script>"}, email=email, campaign="c1")
		self.assertEqual(subject, "Pat & Co: <script>alert(1)</script>", "a subject is plain text, not HTML")
		self.assertIn("<p>Pat &amp; Co &lt;script&gt;alert(1)&lt;/script&gt;</p>", html)
		self.assertNotIn("<script>", html)
		self.assertIn("<title>Pat &amp; Co: &lt;script&gt;alert(1)&lt;/script&gt;</title>", html)
		self.assertIn('opacity:0;">&lt;script&gt;alert(1)&lt;/script&gt;</div>', html, "the preheader is escaped too")

	def test_the_subject_is_one_line_and_never_empty(self):
		rendered = templating.render(Stored("Line one\n{{ code }}\r\n", "", "<p>x</p>"), {"code": "two"}, contact={}, brand={}, track=str)
		self.assertEqual(rendered.subject, "Line onetwo")
		with self.assertRaises(TemplateError):
			templating.render(Stored("{{ code }}", "", "<p>x</p>"), {"code": ""}, contact={}, brand={}, track=str)

	def test_the_shell_is_not_the_templates(self):
		email = contact(SUBSCRIBED)
		_subject, html = mailer.render_stored(Stored("Hello", "", "<p>No footer here</p>"), {}, email=email, campaign="c1")
		self.assertIn('id="mkt-footer"', html)
		self.assertIn("/unsubscribe?t=", html)
		self.assertIn("100 Main St", html, "the store's address is the shell's")

	def test_variables_are_one_object_and_cannot_take_a_reserved_name(self):
		self.assertEqual(templating.variables('{"code": "X"}'), {"code": "X"})
		self.assertEqual(templating.variables(None), {})
		self.assertEqual(templating.variables(""), {})
		for bad in ("[1, 2]", "not json", '{"contact": {"email": "other@example.org"}}', '{"track": 1}', '{"brand": {}}',
				'{"my-code": 1}', '{"__class__": 1}', 3):
			with self.subTest(bad=bad), self.assertRaises(TemplateError):
				templating.variables(bad)


class TestChecks(MailTestCase):
	def test_a_good_template_has_no_problems(self):
		self.assertEqual(_problems(BODY, SUBJECT, "{{ headline }}"), [])
		self.assertEqual(_problems('<table role="presentation"><tr><td style="display:block;color:#111111;">&nbsp;&copy;&#8217; '
			'<img src="https://shop.example.com/a.png" alt=""></td></tr></table>' + LINK), [])
		self.assertEqual(_problems("<style>.big { font-size: 20px; } td.x, p > b { color: #111111; }</style>" + LINK), [])

	def test_links(self):
		cases = {
			'<a href="#">Shop</a>': "goes nowhere",
			'<a href="">Shop</a>': "goes nowhere",
			"<a>Shop</a>": "goes nowhere",
			'<a href="https://shop.example.com/">Shop</a>': "Write a link as",
			'<a href="{{ link }}">Shop</a>': "Write a link as",
			'<a href="{{ track(link) }}#top">Shop</a>': "Write a link as",
			'<a href="/shop">Shop</a>': "http:// or https://",
			'<a href="mailto:shop@example.com,b@example.com">Write</a>': "one email address",
			'<a href="mailto:{{ link }}">Write</a>': "one email address",
			'<a href="javascript:alert(1)">Shop</a>': "http:// or https://",
			'<a href="{{ track(\'ftp://shop.example.com/x\') }}">Shop</a>': "http:// or https://",
			'<a href="{{ track(\'#\') }}">Shop</a>': "http:// or https://",
			'<a href="{{ track(missing_link) }}">Shop</a>': "does not render",
			'<a href="mkt-tracked:7">Shop</a>': "Write a link as",
		}
		for body, expected in cases.items():
			with self.subTest(body=body):
				found = _problems(f"<p>{body}</p>")
				self.assertEqual(len(found), 1, found)
				self.assertIn(expected, found[0])
		self.assertEqual(_problems('<p><a href="mailto:shop@example.com">Write</a></p>'), [])

	def test_a_link_from_an_empty_variable_is_a_dead_link(self):
		found = _problems(f"<p>{LINK}</p>", sample={**SAMPLE, "link": ""})
		self.assertEqual(len(found), 1, found)
		self.assertIn("http:// or https://", found[0])

	def test_what_mail_clients_drop(self):
		cases = {
			'<div style="display:flex">x</div>': "tables",
			'<div style="DISPLAY : inline-flex;">x</div>': "tables",
			'<div style="display:grid">x</div>': "tables",
			"<style>.row { display: flex; }</style>": "tables",
			"<style>@media (max-width: 600px) { .big { font-size: 14px; } }</style>": "@media",
			"<style>a:hover { color: #000000; }</style>": "pseudo-classes",
			"<style>p { margin: 0; } td a:visited, td b { color: #000000; }</style>": "pseudo-classes",
			"<style>p::first-line { color: #000000; }</style>": "pseudo-classes",
			'<style>@import url("https://fonts.example.com/css");</style>': "@import",
			'<style>@font-face { font-family: X; src: url(https://fonts.example.com/x.woff2); }</style>': "@font-face",
			'<link rel="stylesheet" href="https://fonts.example.com/css">': "<link>",
			"<script>alert(1)</script>": "<script>",
			'<iframe src="https://shop.example.com/"></iframe>': "<iframe>",
			'<form action="https://shop.example.com/"><p>x</p></form>': "<form>",
			"<p>It&apos;s here</p>": "&apos;",
			"<p>Done &check;</p>": "&check;",
			'<img src="/files/a.png">': "image",
			'<img src="data:image/png;base64,AAAA">': "image",
			"<img>": "image",
		}
		for body, expected in cases.items():
			with self.subTest(body=body):
				found = _problems(f"{body}<p>{LINK}</p>")
				self.assertEqual(len(found), 1, found)
				self.assertIn(expected, found[0])

	def test_every_problem_is_listed_at_once(self):
		found = _problems('<div style="display:flex"><a href="#">x</a></div><style>@media print { p { color: red; } }</style>')
		self.assertEqual(len(found), 3, found)

	def test_the_preheader_is_text_and_the_body_is_not_empty(self):
		self.assertIn("preview line", _problems(f"<p>{LINK}</p>", preheader="<b>Sale</b>")[0])
		self.assertIn("empty", _problems("  ")[0])


class TestTemplateDocument(MailTestCase):
	"""The checks run on every save of a Marketing Template: a template that fails them is not stored."""

	def test_a_template_is_saved_with_its_sample(self):
		doc = make_template()
		self.assertEqual(doc.name, doc.template_name)
		self.assertEqual(frappe.parse_json(doc.sample), SAMPLE)
		self.assertEqual(templating.stored(doc.name), Stored(SUBJECT, "{{ headline }} at {{ brand.name }}", BODY))

	def test_what_cannot_be_saved(self):
		for body in ("<p>{{ frappe.db }}</p>", "<p>{{ ''.__class__ }}</p>", '<p><a href="#">Shop</a></p>',
				'<p><a href="mailto:not-an-address">Write</a></p>', '<p><a href="https://shop.example.com/">Shop</a></p>',
				'<div style="display:flex">x</div>', "<style>@media (max-width:600px) { p { margin: 0; } }</style><p>x</p>",
				"<p>{{ not_in_the_sample }}</p>"):
			with self.subTest(body=body):
				name = slug("tpl")
				with self.assertRaises(TemplateError):
					make_template(body=body, name=name)
				self.assertFalse(frappe.db.exists("Marketing Template", name))

	def test_a_saved_template_cannot_be_edited_into_a_bad_one(self):
		doc = make_template()
		doc.body = BODY.replace("{{ track(link) }}", "#")
		with self.assertRaises(TemplateError):
			doc.save()
		self.assertEqual(frappe.db.get_value("Marketing Template", doc.name, "body"), BODY)

	def test_the_subject_and_the_sample_are_checked_too(self):
		with self.assertRaises(TemplateError):
			make_template(subject="{{ frappe.session.user }}")
		with self.assertRaises(TemplateError):
			make_template(sample={"contact": {"first_name": "x"}})
		with self.assertRaises(frappe.ValidationError):
			make_template(name="Not A Slug")

	def test_a_template_keeps_its_name(self):
		doc = make_template()
		doc.template_name = slug("other")
		with self.assertRaises(frappe.ValidationError):
			doc.save()
