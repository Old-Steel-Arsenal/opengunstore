"""The look every marketing mail shares: the accent, its readable shade, the masthead and the reply address
(``mailer.mail_brand``), and the shell that prints them."""
from __future__ import annotations

import frappe

from ffl_core.marketing import SETTINGS, automations, mailer, templating
from ffl_core.tests.marketing_mail_support import SENDER, MailTestCase


def contrast_with_white(colour: str) -> float:
	rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
	lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
	return 1.05 / (0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2] + 0.05)


class Readable(MailTestCase):

	def test_a_light_accent_is_darkened_until_white_reads_on_it(self):
		for colour in ("#a67c2e", "#ffcc00", "#ffffff", "#3fa9f5"):
			shade = mailer.readable_on_white(colour)
			self.assertGreaterEqual(contrast_with_white(shade), 4.5, colour)

	def test_a_dark_accent_is_kept(self):
		self.assertEqual(mailer.readable_on_white("#1c1c1c"), "#1c1c1c")


class MailBrand(MailTestCase):

	def test_the_house_accent_when_none_or_not_a_colour_is_set(self):
		for value in ("", "red", "#a67c2e; background:url(x)"):
			self.set_single(SETTINGS, "email_accent", value)
			self.assertEqual(mailer.mail_brand()["accent"], mailer.ACCENT, value)

	def test_a_set_accent_and_logo(self):
		self.set_single(SETTINGS, "email_accent", "#3fa9f5")
		self.set_single(SETTINGS, "email_logo", "/files/masthead.png")
		brand = mailer.mail_brand()
		self.assertEqual(brand["accent"], "#3fa9f5")
		self.assertTrue(brand["masthead_logo"].startswith("http") and brand["masthead_logo"].endswith("/files/masthead.png"))

	def test_a_private_logo_is_left_out(self):
		self.set_single(SETTINGS, "email_logo", "/private/files/masthead.png")
		self.assertEqual(mailer.mail_brand()["masthead_logo"], "")

	def test_the_review_invite_says_google_only_for_a_google_link(self):
		automation = automations.get("review-invite")
		person = {"email": "pat@example.com", "first_name": "Pat", "last_name": ""}
		for link, google in (("https://g.page/r/abc/review", True), ("https://www.google.com/maps/place/x", True),
				("https://www.yelp.com/biz/x", False)):
			_, html = mailer.render_stored(automation.default, {**automation.sample, "review_url": link},
				email="pat@example.com", campaign="preview", contact=person)
			self.assertEqual("Leave a Google review" in html, google, link)
			self.assertIn("Leave a" + (" Google" if google else "") + " review", html, link)

	def test_the_reply_address_is_reply_to_else_the_sending_account(self):
		self.set_single(SETTINGS, "reply_to", "")
		self.assertEqual(mailer.mail_brand()["reply_to"], SENDER)
		self.set_single(SETTINGS, "reply_to", "help@example.com")
		self.assertEqual(mailer.mail_brand()["reply_to"], "help@example.com")

	def test_every_automatic_email_prints_the_accent_masthead_and_reply_address(self):
		self.set_single(SETTINGS, "email_accent", "#3fa9f5")
		self.set_single(SETTINGS, "email_logo", "")
		self.set_single(SETTINGS, "reply_to", "help@example.com")
		shade = mailer.readable_on_white("#3fa9f5")
		for key, automation in automations.registry().items():
			if automation.custom:   # staff-added: no factory content (test_marketing_custom_emails)
				continue
			_, html = mailer.render_stored(automation.default, automation.sample, email="pat@example.com",
				campaign="preview", contact={"email": "pat@example.com", "first_name": "Pat", "last_name": ""})
			self.assertIn("background-color:#3fa9f5", html, key)
			self.assertIn(shade, html, key)
			self.assertIn('id="mkt-footer"', html, key)
			if key != "new-arrivals":
				self.assertIn("mailto:help@example.com", html, key)
			self.assertEqual(templating.problems(automation.default, automation.sample), [], key)


class FactoryRefresh(MailTestCase):

	def test_a_template_no_one_saved_follows_the_factory_and_a_saved_one_stays(self):
		automations.seed_templates()
		frappe.db.set_value("Marketing Template", "back-in-stock", "body", "<p>an older factory body</p>", update_modified=False)
		frappe.db.set_value("Marketing Template", "review-invite", "body", "<p>Our own words</p>")
		self.assertEqual(automations.seed_templates(), ["back-in-stock"])
		self.assertEqual(frappe.db.get_value("Marketing Template", "back-in-stock", "body"),
			automations.get("back-in-stock").default.body)
		self.assertEqual(frappe.db.get_value("Marketing Template", "review-invite", "body"), "<p>Our own words</p>")
		row = frappe.db.get_value("Marketing Template", "back-in-stock", ["creation", "modified"], as_dict=True)
		self.assertEqual(row.creation, row.modified)
		self.assertEqual(automations.seed_templates(), [])
