"""The marketing mailer (ffl_core.marketing.mailer): who each category reaches, one mail per campaign and
address, the claim rolled back with a mail that was not queued, the List-Unsubscribe headers on the queued
row, Frappe's second gate, queued mail taken back when its contact is suppressed, the shell and its escaping, the refusals, the test email endpoint, and the scan
that keeps every other module off ``reference_doctype="Marketing Contact"``. Real queue rows throughout."""
from __future__ import annotations

import ast
import os
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

import frappe

from ffl_core.marketing import CONTACT, SETTINGS, mailer, site_url, track
from ffl_core.marketing.track import click_url, open_url
from ffl_core.marketing.unsubscribe import url as unsubscribe_url
from ffl_core.marketing.contacts import (BOUNCED, COMPLAINED, NOT_SUBSCRIBED, SENT, SKIPPED, STATUSES, SUBSCRIBED,
	UNSUBSCRIBED, set_status)
from ffl_core.marketing.mailer import MARKETING, SERVICE, MarketingMailError, restore_list_unsubscribe, send
from ffl_core.marketing.signing import contact_token
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_mail_support import (ACCOUNT, SENDER, SITE_ADDRESS, MailTestCase, contact, head_and_body,
	html_of, queue_rows, queue_rows_to, text_of)
from ffl_core.tests.marketing_support import address, events_of, status_of

CTX = {"sent_by": "tester", "link": "https://shop.example.com/new?a=1&b=2"}
MANAGER = "mkt-mail-manager@example.com"
CLERK = "mkt-mail-clerk@example.com"


def _send(email: str, category: str = MARKETING, campaign: str = "c1", context: dict | None = None) -> bool:
	return send(email, "test", "Hello", "test", CTX if context is None else context, category=category, campaign=campaign)


class TestWhoIsReached(MailTestCase):
	def test_each_category_against_each_status(self):
		expected = {MARKETING: {SUBSCRIBED}, SERVICE: {SUBSCRIBED, NOT_SUBSCRIBED}}
		for category in (MARKETING, SERVICE):
			for status in STATUSES:
				with self.subTest(category=category, status=status):
					email = contact(status)
					sent = _send(email, category)
					self.assertEqual(sent, status in expected[category])
					self.assertEqual(len(queue_rows(email)), int(sent))
					kinds = [e.kind for e in events_of(email) if e.kind in (SENT, SKIPPED)]
					self.assertEqual(kinds, [SENT] if sent else [SKIPPED])
					if not sent:
						self.assertIn('"reason": "status"', events_of(email, SKIPPED)[0].detail)

	def test_the_same_campaign_reaches_an_address_once(self):
		email = contact(SUBSCRIBED)
		self.assertTrue(_send(email, campaign="digest-1"))
		self.assertFalse(_send(email, campaign="digest-1"), "already sent in this campaign")
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual([e.dedupe_key for e in events_of(email, SENT)], [f"sent:digest-1:{email}"])
		self.assertTrue(_send(email, campaign="digest-2"), "another campaign is another mail")
		self.assertEqual(len(queue_rows(email)), 2)

	def test_the_sent_event_points_at_its_queue_row(self):
		email = contact(SUBSCRIBED)
		_send(email)
		event = events_of(email, SENT)[0]
		self.assertEqual((event.campaign, frappe.parse_json(event.detail)["queue"]), ("c1", queue_rows(email)[0].name))

	def test_marketing_mail_queues_behind_everything_else(self):
		"""A flush takes the higher priority first; 1 is Frappe's default, what a receipt gets."""
		email = contact(SUBSCRIBED)
		_send(email, MARKETING, campaign="digest")
		_send(email, SERVICE, campaign="back-in-stock")
		receipt = frappe.sendmail(recipients=[email], sender=SENDER, subject="Your receipt", message="<p>Thanks</p>", delayed=True)
		priority = {e.campaign: frappe.db.get_value("Email Queue", frappe.parse_json(e.detail)["queue"], "priority")
			for e in events_of(email, SENT)}
		self.assertEqual(priority, {"digest": 0, "back-in-stock": 1})
		self.assertEqual(frappe.db.get_value("Email Queue", receipt.name, "priority"), 1)

	def test_an_unknown_address_is_an_error_not_a_skip(self):
		with self.assertRaises(frappe.DoesNotExistError):
			_send(address("nobody"))


class TestClaimAndQueueTogether(MailTestCase):
	def test_a_mail_that_was_not_queued_leaves_no_claim_and_can_be_sent_again(self):
		email = contact(SUBSCRIBED)
		with patch.object(frappe, "sendmail", side_effect=RuntimeError("queue down")) as sendmail:
			with self.assertRaises(RuntimeError):
				_send(email)
		sendmail.assert_called_once()
		self.assertEqual(events_of(email, SENT), [], "no 'Sent' without a queued mail")
		self.assertEqual(queue_rows(email), [])
		self.assertTrue(_send(email), "the retry sends")
		self.assertEqual((len(events_of(email, SENT)), len(queue_rows(email))), (1, 1))

	def test_a_template_that_fails_to_render_leaves_no_claim(self):
		email = contact(SUBSCRIBED)
		with self.assertRaises(Exception):   # the test template needs sent_by and link (StrictUndefined)
			_send(email, context={})
		self.assertEqual(events_of(email, SENT), [])
		self.assertEqual(queue_rows(email), [])

	def test_frappes_second_gate_drops_the_mail_and_the_claim(self):
		# Subscribed on the contact, but an Email Unsubscribe for it (a race with an unsubscribe).
		email = contact(SUBSCRIBED)
		frappe.get_doc({"doctype": "Email Unsubscribe", "email": email, "reference_doctype": CONTACT,
			"reference_name": email, "global_unsubscribe": 0}).insert(ignore_permissions=True)
		self.assertFalse(_send(email))
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(events_of(email, SENT), [], "the claim is rolled back with it")
		self.assertIn("dropped_by_queue", events_of(email, SKIPPED)[0].detail)


class TestSecondGate(MailTestCase):
	"""A suppressed contact's reference-level Email Unsubscribe stops mail on the contact, never other mail
	to the same address (a receipt, an agreement link)."""

	def test_mail_on_the_contact_is_dropped_and_other_mail_to_the_address_is_not(self):
		email = contact(SUBSCRIBED)
		set_status(email, UNSUBSCRIBED)
		on_contact = frappe.sendmail(recipients=[email], sender=SENDER, subject="Sale", message="<p>Sale</p>",
			reference_doctype=CONTACT, reference_name=email, delayed=True)
		self.assertFalse(on_contact, "Frappe drops the recipient at queue time")
		self.assertEqual(queue_rows(email), [])
		receipt = frappe.sendmail(recipients=[email], sender=SENDER, subject="Your receipt",
			message="<p>Thanks</p>", reference_doctype="User", reference_name="Administrator", delayed=True)
		self.assertTrue(receipt)
		self.assertIn(receipt.name, queue_rows_to(email))
		plain = frappe.sendmail(recipients=[email], sender=SENDER, subject="Agreement", message="<p>Sign</p>", delayed=True)
		self.assertTrue(plain)
		self.assertFalse(frappe.db.exists("Email Unsubscribe", {"email": email, "global_unsubscribe": 1}))


def _queue_status(name: str) -> str | None:
	return frappe.db.get_value("Email Queue", name, "status")


class TestTakenBackWhenSuppressed(MailTestCase):
	"""Frappe reads ``Email Unsubscribe`` when a mail is queued and never again: a mail queued before its
	contact was suppressed is deleted from the queue by ``set_status``, and its ``Sent`` event corrected."""

	def test_mail_queued_before_the_contact_was_suppressed_is_taken_back(self):
		for status in (UNSUBSCRIBED, BOUNCED, COMPLAINED):
			with self.subTest(status=status):
				email = contact(SUBSCRIBED)
				self.assertTrue(_send(email, campaign="digest-7"))
				(row,) = queue_rows(email)
				self.assertEqual((row.status, queue_rows_to(email)), ("Not Sent", [row.name]))
				set_status(email, status)
				self.assertEqual(queue_rows(email), [])
				self.assertEqual(queue_rows_to(email), [], "the recipient row goes with it")
				self.assertEqual(events_of(email, SENT), [], "'Sent' is only ever a mail that was queued and not taken back")
				(skipped,) = events_of(email, SKIPPED)
				self.assertEqual((skipped.campaign, skipped.dedupe_key), ("digest-7", f"skipped:digest-7:{email}"))
				self.assertEqual(frappe.parse_json(skipped.detail), {"reason": "suppressed_before_send", "category": MARKETING})

	def test_a_one_click_unsubscribe_takes_it_back_as_guest(self):
		from frappe.website.serve import get_response_content

		email = contact(SUBSCRIBED)
		_send(email)
		with self.web_request("POST", "/unsubscribe", {"t": contact_token(email), "List-Unsubscribe": "One-Click"}):
			self.assertEqual(frappe.session.user, "Guest")
			get_response_content("/unsubscribe")
		self.assertEqual(status_of(email), UNSUBSCRIBED)
		self.assertEqual((queue_rows(email), queue_rows_to(email), events_of(email, SENT)), ([], [], []))
		self.assertEqual(len(events_of(email, SKIPPED)), 1)

	def test_other_mail_to_the_same_address_is_not_touched(self):
		email, neighbour = contact(SUBSCRIBED), contact(SUBSCRIBED)
		_send(email)
		_send(neighbour)
		receipt = frappe.sendmail(recipients=[email], sender=SENDER, subject="Your receipt", message="<p>Thanks</p>",
			reference_doctype="User", reference_name="Administrator", delayed=True)
		agreement = frappe.sendmail(recipients=[email], sender=SENDER, subject="Agreement", message="<p>Sign</p>", delayed=True)
		# Not marketing mail, whatever its reference name says.
		lookalike = frappe.sendmail(recipients=[email], sender=SENDER, subject="Order", message="<p>Order</p>",
			reference_doctype="User", reference_name=email, delayed=True)
		set_status(email, UNSUBSCRIBED)
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(sorted(queue_rows_to(email)), sorted([receipt.name, agreement.name, lookalike.name]))
		for other in (receipt, agreement, lookalike):
			self.assertEqual(_queue_status(other.name), "Not Sent")
		self.assertEqual(len(queue_rows(neighbour)), 1, "another contact's mail stays queued")
		self.assertEqual(len(events_of(neighbour, SENT)), 1)

	def test_mail_that_went_out_or_is_going_out_keeps_its_row_and_its_sent_event(self):
		for status in ("Sent", "Sending", "Partially Sent"):
			with self.subTest(status=status):
				email = contact(SUBSCRIBED)
				_send(email, campaign="went-out")
				(gone,) = queue_rows(email)
				frappe.db.set_value("Email Queue", gone.name, "status", status)
				_send(email, campaign="still-queued")
				set_status(email, UNSUBSCRIBED)
				self.assertEqual([r.name for r in queue_rows(email)], [gone.name])
				self.assertEqual(_queue_status(gone.name), status)
				self.assertEqual(queue_rows_to(email), [gone.name])
				(sent,) = events_of(email, SENT)
				self.assertEqual((sent.campaign, frappe.parse_json(sent.detail)["queue"]), ("went-out", gone.name))
				self.assertEqual([e.campaign for e in events_of(email, SKIPPED)], ["still-queued"])

	def test_a_failed_mail_cannot_be_retried_after_the_contact_is_suppressed(self):
		"""An "Error" row goes out when someone presses Retry; one whose recipient was reached before the
		error is a mail that was sent."""
		email = contact(SUBSCRIBED)
		_send(email, campaign="failed")
		_send(email, campaign="reached")
		failed, reached = queue_rows(email)
		frappe.db.set_value("Email Queue", {"name": ("in", [failed.name, reached.name])}, "status", "Error")
		frappe.db.set_value("Email Queue Recipient", {"parent": reached.name}, "status", "Sent")
		set_status(email, UNSUBSCRIBED)
		self.assertEqual([r.name for r in queue_rows(email)], [reached.name])
		self.assertEqual([e.campaign for e in events_of(email, SENT)], ["reached"])
		self.assertEqual([e.campaign for e in events_of(email, SKIPPED)], ["failed"])

	def test_the_same_campaign_is_still_not_sent_afterwards(self):
		email = contact(SUBSCRIBED)
		_send(email, campaign="digest-7")
		set_status(email, UNSUBSCRIBED)
		self.assertFalse(_send(email, campaign="digest-7"))
		self.assertEqual((queue_rows(email), events_of(email, SENT)), ([], []))
		self.assertEqual(len(events_of(email, SKIPPED)), 1, "one Skipped per campaign and address")

	def test_a_contact_with_nothing_queued_is_suppressed_as_before(self):
		email = contact(SUBSCRIBED)
		set_status(email, UNSUBSCRIBED)
		self.assertEqual(status_of(email), UNSUBSCRIBED)
		self.assertEqual([e.kind for e in events_of(email)], [SUBSCRIBED, UNSUBSCRIBED])


class TestHeaders(MailTestCase):
	def test_the_queued_row_has_list_unsubscribe_and_one_click(self):
		email = contact(SUBSCRIBED)
		_send(email)
		row = queue_rows(email)[0]
		head, _ = head_and_body(row.message)
		lines = head.split("\r\n")
		url = f"<{frappe.utils.get_url('/unsubscribe')}?t={contact_token(email)}&c=c1>"
		self.assertEqual(url, f"<{unsubscribe_url(email, 'c1')}>", "the link names the campaign it was mailed in")
		self.assertIn(f"List-Unsubscribe: {url}", lines)
		self.assertIn("List-Unsubscribe-Post: List-Unsubscribe=One-Click", lines)
		self.assertNotIn("X-List-Unsubscribe", head)
		self.assertTrue(row.sender.endswith(f"<{SENDER}>"))
		self.assertIn("/unsubscribe?t=", html_of(row.message), "the footer link is the same address")

	def test_the_text_part_ends_with_the_store_and_a_written_out_unsubscribe_link(self):
		from ffl_core.store_identity import company_brand
		from ffl_core.utils import default_company

		email = contact(SUBSCRIBED, first_name="Pat")
		_send(email, context={**CTX, "link": "https://shop.example.com/new?a=1&b=2"})
		text = text_of(queue_rows(email)[0].message)
		brand = company_brand(default_company())
		self.assertIn("Hello Pat,", text, "the body text is what Frappe derives from the HTML")
		self.assertFalse(brand["phone"], "the test store has no phone, so the store block is name + address")
		self.assertTrue(text.endswith(f"\n\n{brand['name']}\n{brand['address_line']}\n\nUnsubscribe: {unsubscribe_url(email, 'c1')}"), text)
		self.assertEqual(text.count("Unsubscribe:"), 1, "the shell's footer is not repeated")
		self.assertNotIn("<", text)

	def test_only_the_header_names_change_and_only_on_marketing_rows(self):
		head = ("Content-Type: multipart/mixed\r\nX-List-Unsubscribe: <https://pos/unsubscribe?t=a.b>\r\n"
			"X-List-Unsubscribe-Post: List-Unsubscribe=One-Click\r\nX-Frappe-Site: https://pos\r\nSubject: x")
		body = "\r\n\r\n--b\r\nX-List-Unsubscribe: in the body stays\r\nX-List-Unsubscribe-Post: so does this\r\n"
		doc = frappe._dict(reference_doctype=CONTACT, message=head + body)
		restore_list_unsubscribe(doc)
		new_head, new_body = doc.message.split("\r\n\r\n", 1)
		self.assertEqual("\r\n\r\n" + new_body, body, "the body is untouched")
		self.assertEqual(new_head, head.replace("X-List-Unsubscribe", "List-Unsubscribe"))
		self.assertIn("X-Frappe-Site", new_head)
		other = frappe._dict(reference_doctype="Sales Invoice", message=head + body)
		restore_list_unsubscribe(other)
		self.assertEqual(other.message, head + body, "other mail keeps Frappe's X- headers")

	def test_other_mail_asking_for_the_header_keeps_the_x_prefix(self):
		email = address("mail")
		queued = frappe.sendmail(recipients=[email], sender=SENDER, subject="x", message="<p>x</p>",
			reference_doctype="User", reference_name="Administrator", email_headers={"List-Unsubscribe": "<https://x>"})
		head, _ = head_and_body(frappe.db.get_value("Email Queue", queued.name, "message"))
		self.assertIn("X-List-Unsubscribe: <https://x>", head.split("\r\n"))

	def test_the_hook_is_registered_beside_the_crm_one(self):
		from ffl_core.tests.test_crm_setup import _hooks_py

		events = _hooks_py()["doc_events"]["Email Queue"]
		self.assertEqual(events["before_insert"], "ffl_core.marketing.mailer.restore_list_unsubscribe")
		self.assertEqual(events["after_insert"], "ffl_core.crm.mail.send_crm_mail_now")


class TestShell(MailTestCase):
	def _html(self, email: str, context: dict | None = None) -> str:
		return mailer.render("test", CTX if context is None else context, email=email, campaign="c1", subject="S&W <sale>")

	def test_the_shell_carries_the_store_and_the_unsubscribe_link(self):
		from ffl_core.store_identity import company_brand
		from ffl_core.utils import default_company

		email = contact(SUBSCRIBED)
		brand = company_brand(default_company())
		html = self._html(email)
		self.assertTrue(brand["address_line"], "the test company has an address (test_bootstrap)")
		self.assertIn(frappe.utils.escape_html(brand["address_line"]), html)
		self.assertIn(f'href="{frappe.utils.get_url("/unsubscribe")}?t={contact_token(email)}&amp;c=c1"', html)
		self.assertIn("<title>S&amp;W &lt;sale&gt;</title>", html)
		self.assertNotIn("<img", html.split("<body", 1)[1].split("</td>", 1)[0], "no logo: the name as text")
		self.assertNotIn("fonts.googleapis", html)

	def test_the_masthead_logo_is_shown_when_one_is_set(self):
		self.set_single(SETTINGS, "email_logo", "/files/store-logo.png")
		html = self._html(contact(SUBSCRIBED))
		self.assertIn(f'src="{frappe.utils.get_url("/files/store-logo.png")}"', html)

	def test_every_value_is_escaped(self):
		email = contact(SUBSCRIBED, first_name="O'Brien", last_name="S&W")
		html = self._html(email, {"sent_by": "<b>x</b> S&W O'Brien", "link": "https://shop.example.com/?a=1&b=2"})
		self.assertIn("Hello O&#39;Brien,", html)
		self.assertIn("by &lt;b&gt;x&lt;/b&gt; S&amp;W O&#39;Brien.", html)
		self.assertNotIn("<b>x</b>", html)
		self.assertIn('href="https://shop.example.com/?a=1&amp;b=2"', html, "no click tracking: the link as is, escaped")

	def test_tracking_follows_the_settings(self):
		email = contact(SUBSCRIBED)
		html = self._html(email)
		self.assertNotIn("marketing.track", html)
		self.set_single(SETTINGS, "track_opens", 1)
		self.set_single(SETTINGS, "track_clicks", 1)
		html = self._html(email)
		self.assertIn("ffl_core.marketing.track.open?c=c1&amp;t=", html)
		self.assertIn("ffl_core.marketing.track.click?u=https%3A%2F%2Fshop.example.com", html)

	def test_the_queued_mail_is_our_html_not_frappes_wrapper(self):
		email = contact(SUBSCRIBED, first_name="Pat")
		_send(email)
		html = html_of(queue_rows(email)[0].message)
		self.assertIn("Hello Pat,", html)
		self.assertNotIn("email-container", html, "Frappe's standard wrapper is not used")


class TestRefusals(MailTestCase):
	def test_switched_off(self):
		self.set_single(SETTINGS, "enabled", 0)
		with self.assertRaises(MarketingMailError):
			_send(contact(SUBSCRIBED))

	def test_no_account_or_an_account_that_does_not_send(self):
		email = contact(SUBSCRIBED)
		self.set_single(SETTINGS, "email_account", None)
		with self.assertRaises(MarketingMailError):
			_send(email)
		self.set_single(SETTINGS, "email_account", ACCOUNT)
		frappe.db.set_value("Email Account", ACCOUNT, "enable_outgoing", 0, update_modified=False)
		with self.assertRaises(MarketingMailError):
			_send(email)
		self.assertEqual(events_of(email, SENT), [])

	def test_a_store_without_an_address(self):
		with patch("ffl_core.marketing.mailer.company_brand", return_value={"name": "Store", "address_line": ""}):
			with self.assertRaises(MarketingMailError):
				_send(contact(SUBSCRIBED))

	def test_a_background_send_without_a_site_address_is_refused(self):
		"""No web request and no host_name: Frappe would build ``http://<site name>`` links nobody can open."""
		email = contact(SUBSCRIBED)
		self.set_site_address(None)
		self.assertFalse(frappe.request)
		with self.assertRaises(MarketingMailError) as raised:
			_send(email)
		self.assertIn("host_name", str(raised.exception))
		self.assertEqual((events_of(email, SENT), queue_rows(email)), ([], []), "nothing claimed, nothing queued")
		self.set_site_address(SITE_ADDRESS)
		self.assertTrue(_send(email), "the same send goes once the site has an address")

	def test_a_send_from_a_web_request_needs_no_host_name(self):
		"""A dev site, or the test email pressed in the Desk: the request says where the site is."""
		email = contact(SUBSCRIBED)
		self.set_site_address(None)
		with self.web_request("POST", "/api/method/x", {}):
			frappe.local.request.environ["HTTP_HOST"] = "pos.dev.test"
			self.assertTrue(_send(email))
			self.assertEqual(urlsplit(site_url("/unsubscribe")).hostname, "pos.dev.test")
		html = html_of(queue_rows(email)[0].message)
		self.assertRegex(html, r'href="http://pos\.dev\.test(:\d+)?/unsubscribe\?t=')

	def test_every_marketing_link_is_built_from_the_site_address(self):
		email = contact(SUBSCRIBED)
		for link, path in ((site_url("/unsubscribe"), "/unsubscribe"), (unsubscribe_url(email), "/unsubscribe"),
				(open_url(email, "c1"), track.OPEN_PATH), (click_url("https://shop.example.com/", email, "c1"), track.CLICK_PATH)):
			with self.subTest(path=path):
				parts = urlsplit(link)
				self.assertEqual((parts.scheme, parts.hostname, parts.path), ("https", "pos.store.test", path))

	def test_bad_arguments(self):
		email = contact(SUBSCRIBED)
		for kwargs in ({"category": "bulk"}, {"campaign": ""}, {"campaign": "two\nlines"}, {"campaign": "x" * 81}):
			with self.subTest(**kwargs), self.assertRaises(frappe.ValidationError):
				send(email, "test", "Hi", "test", CTX, **{"category": MARKETING, "campaign": "c1", **kwargs})
		for template in ("../base", "nope", "base.html"):
			with self.subTest(template=template), self.assertRaises(frappe.ValidationError):
				send(email, "test", "Hi", template, CTX, category=MARKETING, campaign="c1")
		self.assertEqual(queue_rows(email), [])


class TestSendTestEmail(MailTestCase):
	def test_a_manager_gets_a_test_at_their_own_address(self):
		from ffl_core.api.marketing_mail import send_test_email

		manager = user(MANAGER, "Sales Manager")
		frappe.set_user(manager)
		result = send_test_email()
		frappe.set_user("Administrator")
		self.assertEqual((result["queued"], result["email"], result["status"]), (True, MANAGER, NOT_SUBSCRIBED))
		self.assertEqual(len(queue_rows(MANAGER)), 1)
		frappe.set_user(manager)
		self.assertTrue(send_test_email()["queued"], "each test is its own campaign")
		frappe.set_user("Administrator")

	def test_the_test_is_a_stored_mail_like_every_other(self):
		"""So a fault in what every marketing mail goes through shows in the test."""
		from ffl_core.api.marketing_mail import send_test_email

		self.set_single(SETTINGS, "track_clicks", 1)
		frappe.set_user(user(MANAGER, "Sales Manager"))
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertTrue(send_test_email()["queued"])
		html = html_of(queue_rows(MANAGER)[0].message)
		self.assertIn(f"sent to {MANAGER} by {MANAGER}", html)
		self.assertIn(track.CLICK_PATH, html)
		with patch.object(mailer, "render_stored", side_effect=RuntimeError("no such template")), self.assertRaises(RuntimeError):
			send_test_email()

	def test_an_unsubscribed_address_gets_no_test(self):
		from ffl_core.api.marketing_mail import send_test_email

		manager = user(MANAGER, "Sales Manager")
		frappe.set_user(manager)
		send_test_email()
		frappe.set_user("Administrator")
		set_status(MANAGER, UNSUBSCRIBED)
		frappe.set_user(manager)
		result = send_test_email()
		frappe.set_user("Administrator")
		self.assertEqual((result["queued"], result["status"]), (False, UNSUBSCRIBED))

	def test_staff_without_a_manager_role_are_refused(self):
		from ffl_core.api.marketing_mail import send_test_email

		frappe.set_user(user(CLERK, "Sales User"))
		with self.assertRaises(frappe.PermissionError):
			send_test_email()
		frappe.set_user("Administrator")
		self.assertEqual(queue_rows(CLERK), [])


# The scan: no module outside ffl_core.marketing sends on a Marketing Contact.
_SENDERS = {"sendmail", "QueueBuilder", "make"}
_REF_KWARGS = {"reference_doctype", "doctype"}


def marketing_sends(source: str) -> list[int]:
	"""Line numbers of mail calls (``sendmail`` / ``QueueBuilder`` / Communication ``make``) whose reference
	doctype is ``"Marketing Contact"`` or the ``CONTACT`` constant."""
	lines = []
	for node in ast.walk(ast.parse(source)):
		if not isinstance(node, ast.Call):
			continue
		func = node.func
		name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
		if name not in _SENDERS:
			continue
		for kw in node.keywords:
			value = kw.value
			if kw.arg in _REF_KWARGS and (
				(isinstance(value, ast.Constant) and value.value == CONTACT)
				or (isinstance(value, ast.Name) and value.id == "CONTACT")
				or (isinstance(value, ast.Attribute) and value.attr == "CONTACT")):
				lines.append(node.lineno)
	return lines


class TestOnlyTheMailerSends(MailTestCase):
	def test_no_module_outside_marketing_sends_on_a_marketing_contact(self):
		apps = Path(frappe.get_app_path("ffl_core")).parent.parent
		offenders = []
		for app in ("ffl_core", "ffl_integrations", "ffl_woo_sync"):
			root = apps / app / app
			for path in root.rglob("*.py"):
				rel = path.relative_to(root)
				if rel.parts[0] == "marketing" or "tests" in rel.parts or path.name.startswith("test_"):
					continue
				offenders += [f"{app}/{rel}:{n}" for n in marketing_sends(path.read_text(encoding="utf-8"))]
		self.assertEqual(offenders, [], "send marketing mail through ffl_core.marketing.mailer.send")

	def test_the_scan_catches_each_form(self):
		for code in ('frappe.sendmail(recipients=[e], reference_doctype="Marketing Contact", reference_name=e)',
				"sendmail(recipients=[e], doctype=CONTACT, name=e)",
				"QueueBuilder(recipients=[e], reference_doctype=marketing.CONTACT).process()",
				'make(doctype="Marketing Contact", name=e, send_email=1)'):
			with self.subTest(code=code):
				self.assertEqual(marketing_sends(code), [1])
		self.assertEqual(marketing_sends('frappe.sendmail(recipients=[e], reference_doctype="Customer")'), [])
		self.assertTrue(marketing_sends(Path(mailer.__file__).read_text()), "the mailer itself is what it finds")


class TestStoredTemplate(MailTestCase):
	"""``send`` takes a stored template (a Marketing Template, or a campaign's copy) where it takes a file's name."""

	def _stored(self, body: str = '<p>Hello {{ contact.first_name }}, {{ code }}</p><p><a href="{{ track(link) }}">Shop</a></p>'):
		from ffl_core.marketing.templating import Stored

		return Stored("{{ code }} for {{ contact.first_name }}", "{{ code }} inside", body)

	def test_a_stored_template_goes_out_like_a_file_template(self):
		email = contact(SUBSCRIBED, first_name="Pat")
		self.assertTrue(send(email, "promo", None, self._stored(), {"code": "SPRING10", "link": "https://shop.example.com/x"},
			category=MARKETING, campaign="spring-sale"))
		(row,) = queue_rows(email)
		head, _body = head_and_body(row.message)
		self.assertIn("Subject: SPRING10 for Pat", head)
		self.assertIn(f"List-Unsubscribe: <{unsubscribe_url(email, 'spring-sale')}>", head.split("\r\n"))
		html = html_of(row.message)
		for part in ("<p>Hello Pat, SPRING10</p>", 'href="https://shop.example.com/x"', "SPRING10 inside</div>", 'id="mkt-footer"'):
			self.assertIn(part, html)
		self.assertIn("Hello Pat, SPRING10", text_of(row.message))
		self.assertEqual([(e.kind, e.campaign) for e in events_of(email, SENT)], [(SENT, "spring-sale")])
		self.assertFalse(send(email, "promo", None, self._stored(), {"code": "X", "link": "https://shop.example.com/x"},
			category=MARKETING, campaign="spring-sale"), "once per campaign, as ever")

	def test_a_stored_template_that_does_not_render_leaves_no_claim(self):
		email = contact(SUBSCRIBED)
		for body, values in (("<p>{{ frappe.db }}</p>", {"code": "x"}), ("<p>{{ missing }}</p>", {"code": "x"}),
				("<p>{{ contact.__class__ }}</p>", {"code": "x"})):
			with self.subTest(body=body), self.assertRaises(frappe.ValidationError):
				send(email, "promo", None, self._stored(body), values, category=MARKETING, campaign="c9")
		self.assertEqual((events_of(email, SENT), queue_rows(email)), ([], []))

	def test_a_stored_template_cannot_reach_the_shells_values_or_another_contact(self):
		email, other = contact(SUBSCRIBED), contact(SUBSCRIBED, first_name="Other")
		for expression in ("unsubscribe_url", "open_pixel_url", "contact.name", f"frappe.get_doc('Marketing Contact', '{other}')"):
			with self.subTest(expression=expression), self.assertRaises(frappe.ValidationError):
				mailer.render_stored(self._stored(f"<p>{{{{ {expression} }}}}</p>"), {"code": "x"}, email=email, campaign="c1")
		# A send's variables cannot stand in for the recipient either (templating.variables refuses the name).
		from ffl_core.marketing import templating

		with self.assertRaises(templating.TemplateError):
			templating.variables({"contact": {"first_name": "Other"}})

	def test_utm_parameters_are_added_by_track_and_not_to_the_unsubscribe_link(self):
		utm = {"utm_source": "newsletter", "utm_medium": "email", "utm_campaign": "spring-sale"}
		email = contact(SUBSCRIBED)
		self.set_single(SETTINGS, "track_clicks", 0)
		_subject, html = mailer.render_stored(self._stored(), {"code": "x", "link": "https://shop.example.com/x?a=1#top"},
			email=email, campaign="c1", utm=utm)
		self.assertIn('href="https://shop.example.com/x?a=1&amp;utm_source=newsletter&amp;utm_medium=email&amp;utm_campaign=spring-sale#top"', html)
		self.assertNotIn("utm_", html.split('id="mkt-footer"')[1])
		self.set_single(SETTINGS, "track_clicks", 1)
		_subject, html = mailer.render_stored(self._stored(), {"code": "x", "link": "https://shop.example.com/x"},
			email=email, campaign="c1", utm=utm)
		target = "https://shop.example.com/x?utm_source=newsletter&utm_medium=email&utm_campaign=spring-sale"
		self.assertIn(click_url(target, email, "c1").replace("&", "&amp;"), html, "the tracked link goes to the address with them")

	def test_with_utm(self):
		utm = {"utm_source": "newsletter", "utm_campaign": "c 1"}
		for url, expected in (
				("https://e.example/", "https://e.example/?utm_source=newsletter&utm_campaign=c+1"),
				("https://e.example/p?a=1", "https://e.example/p?a=1&utm_source=newsletter&utm_campaign=c+1"),
				("https://e.example/p?utm_source=own", "https://e.example/p?utm_source=own&utm_campaign=c+1"),
				("https://e.example/p?utm_source=own&utm_campaign=theirs#x", "https://e.example/p?utm_source=own&utm_campaign=theirs#x"),
				("https://e.example/p?q=a%20b+c&", "https://e.example/p?q=a%20b+c&utm_source=newsletter&utm_campaign=c+1")):
			with self.subTest(url=url):
				self.assertEqual(track.with_utm(url, utm), expected)
		self.assertEqual(track.tracker("a@example.org", "c1", clicks=False, utm=utm)("mailto:x@example.org"), "mailto:x@example.org")

	def test_send_locks_the_contact_as_it_reads_the_status(self):
		"""An unsubscribe of the same contact then waits for this transaction, and finds the queued mail."""
		from ffl_core.tests.narrow_stubs import answer_only

		email = contact(SUBSCRIBED)
		real = frappe.db.get_value
		the_status_read = lambda doctype=None, name=None, field=None, *args, **kwargs: (doctype, name, field) == (CONTACT, email, "status")
		with answer_only("frappe.db.get_value", the_status_read, side_effect=lambda *args, **kwargs: real(*args, **kwargs)) as status_read:
			self.assertTrue(_send(email))
		status_read.assert_called_once_with(CONTACT, email, "status", for_update=True)
