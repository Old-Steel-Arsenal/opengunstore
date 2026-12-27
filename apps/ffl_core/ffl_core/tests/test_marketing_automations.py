"""Automatic emails: the modes and the one way they send (``marketing.automations``), the review invite
(``marketing.reviews``) and the back-in-stock notice (``marketing.back_in_stock``).

Site tests: real contacts, real Woo Online Orders and Marketing Requests, the real mailer queueing into
the real Email Queue. The only doubles: ``frappe.enqueue`` while stock is received (the website push it
queues), and, in the back-in-stock rules, whether the website product is for sale (tested for real in
``WebProductInStock``).
"""
from __future__ import annotations

import random
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import EVENT, REQUEST, SETTINGS, automations, back_in_stock, contacts, reviews
from ffl_core.marketing.contacts import BOUNCED, COMPLAINED, NOT_SUBSCRIBED, SUBSCRIBED, UNSUBSCRIBED
from ffl_core.marketing.requests import BACK_IN_STOCK, NOTIFIED, OPEN
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_campaign_support import TOPIC, make_template
from ffl_core.tests.marketing_mail_support import MailTestCase, contact, queue_rows, refused
from ffl_core.tests.marketing_support import address

ORDER = "Woo Online Order"
REVIEW_LINK = "https://reviews.example.com/store"
LONG_AGO = now_datetime() - timedelta(days=30)
_order_ids = [random.randint(10**8, 9 * 10**8)]


def kinds(email: str) -> list[str]:
	return frappe.get_all(EVENT, filters={"contact": email}, pluck="kind", order_by="creation asc")


class _Automations(MailTestCase):
	"""Marketing on, a sending account, bounces and complaints connected; every automation Off."""

	def setUp(self):
		super().setUp()
		self.set_single(SETTINGS, "sns_topic_arn", TOPIC)
		self.set_single(SETTINGS, "sns_confirmed_topic", TOPIC)
		self.set_single(SETTINGS, "review_url", REVIEW_LINK)
		settings = frappe.get_doc(SETTINGS)
		settings.set("automations", [])
		settings.save(ignore_permissions=True)

	def set_mode(self, key: str, mode: str, since=LONG_AGO) -> None:
		"""*key* in *mode* through the settings form's save; its ``since`` then moved to *since*."""
		settings = frappe.get_doc(SETTINGS)
		row = next((row for row in settings.automations if row.key == key), None) or settings.append(
			"automations", {"key": key})
		row.mode = mode
		settings.save(ignore_permissions=True)
		if since:
			frappe.db.set_value(automations.ROW, row.name, "since", since)


# ── the base ──────────────────────────────────────────────────────────────────────────────────────────


class Base(_Automations):

	def test_an_automation_without_a_row_is_off_and_sends_nothing(self):
		email = contact(SUBSCRIBED)
		self.assertEqual(automations.mode(reviews.KEY), automations.OFF)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:1", self._values()), automations.NOT_ON)
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(kinds(email), [SUBSCRIBED])

	def test_the_api_sets_one_mode_by_key_and_leaves_the_others(self):
		from ffl_core.api import marketing_automations as api

		self.set_mode(back_in_stock.KEY, automations.LIVE)
		kept = frappe.db.get_value(automations.ROW, {"key": back_in_stock.KEY}, "since")
		out = api.set_mode(reviews.KEY, automations.DRY_RUN)
		self.assertEqual((out["key"], out["mode"]), (reviews.KEY, automations.DRY_RUN))
		self.assertEqual(automations.mode(reviews.KEY), automations.DRY_RUN)
		self.assertEqual(automations.mode(back_in_stock.KEY), automations.LIVE)
		self.assertEqual(frappe.db.get_value(automations.ROW, {"key": back_in_stock.KEY}, "since"), kept)
		with self.assertRaises(frappe.DoesNotExistError):
			api.set_mode("no-such-email", automations.LIVE)
		with self.assertRaises(frappe.ValidationError):
			api.set_mode(reviews.KEY, "On")
		self.assertEqual(automations.mode(reviews.KEY), automations.DRY_RUN)

	def test_a_dry_run_queues_nothing_and_logs_one_would_send(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.DRY_RUN)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:2", self._values()), automations.WOULD)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:2", self._values()), automations.DRY_ALREADY)
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(kinds(email), [SUBSCRIBED, automations.WOULD_SEND])
		key = frappe.db.get_value(EVENT, {"contact": email, "kind": automations.WOULD_SEND}, "dedupe_key")
		self.assertEqual(key, f"dry:sent:review:2:{email}")

	def test_live_after_a_dry_run_still_sends_and_only_once(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.DRY_RUN)
		automations.deliver(reviews.KEY, email, "review:3", self._values())
		self.set_mode(reviews.KEY, automations.LIVE)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:3", self._values()), automations.QUEUED)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:3", self._values()), automations.NOT_QUEUED)
		self.assertEqual(len(queue_rows(email)), 1)

	def test_a_suppressed_contact_gets_nothing_live_or_dry(self):
		for status in (UNSUBSCRIBED, BOUNCED, COMPLAINED):
			email = contact(SUBSCRIBED)
			contacts.set_status(email, status)
			self.set_mode(reviews.KEY, automations.DRY_RUN)
			self.assertEqual(automations.deliver(reviews.KEY, email, "review:4", self._values()), automations.UNREACHABLE)
			self.set_mode(reviews.KEY, automations.LIVE)
			self.assertEqual(automations.deliver(reviews.KEY, email, "review:4", self._values()), automations.NOT_QUEUED)
			self.assertEqual(queue_rows(email), [], status)
			self.assertNotIn(automations.WOULD_SEND, kinds(email))

	def test_marketing_mail_never_reaches_a_not_subscribed_contact(self):
		email = contact(NOT_SUBSCRIBED)
		self.set_mode(back_in_stock.KEY, automations.DRY_RUN)
		self.assertEqual(automations.deliver(back_in_stock.KEY, email, "bis:x", self._bis()), automations.UNREACHABLE)
		self.set_mode(back_in_stock.KEY, automations.LIVE)
		self.assertEqual(automations.deliver(back_in_stock.KEY, email, "bis:x", self._bis()), automations.NOT_QUEUED)
		self.assertEqual(queue_rows(email), [])

	def test_live_holds_without_bounces_connected_and_takes_no_key(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.LIVE)
		self.set_single(SETTINGS, "sns_confirmed_topic", None)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:5", self._values()), automations.HELD)
		self.assertEqual(kinds(email), [SUBSCRIBED])
		self.set_single(SETTINGS, "sns_confirmed_topic", TOPIC)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:5", self._values()), automations.QUEUED)

	def test_a_dry_run_still_records_without_bounces_connected(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.DRY_RUN)
		self.set_single(SETTINGS, "sns_confirmed_topic", None)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:6", self._values()), automations.WOULD)

	def test_marketing_switched_off_sends_nothing_and_logs_nothing(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.LIVE)
		self.set_single(SETTINGS, "enabled", 0)
		errors = frappe.db.count("Error Log")
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:7", self._values()), automations.NOT_ON)
		self.assertEqual(reviews.due(), {})
		self.assertEqual(back_in_stock.due(), {})
		self.assertEqual(kinds(email), [SUBSCRIBED])
		self.assertEqual(frappe.db.count("Error Log"), errors)

	def test_a_row_never_set_through_the_settings_is_off(self):
		email = contact(SUBSCRIBED)
		self.set_mode(reviews.KEY, automations.LIVE)
		frappe.db.set_value(automations.ROW, {"key": reviews.KEY}, "since", None)   # a placeholder row from before
		self.assertEqual(automations.mode(reviews.KEY), automations.OFF)
		self.assertEqual(automations.deliver(reviews.KEY, email, "review:8", self._values()), automations.NOT_ON)

	def test_the_upgrade_switches_every_existing_row_off(self):
		from ffl_core.patches import marketing_automations_start_off

		self.set_mode(back_in_stock.KEY, automations.LIVE)
		marketing_automations_start_off.execute()
		self.assertEqual(automations.mode(back_in_stock.KEY), automations.OFF)
		self.assertEqual(frappe.db.get_value(automations.ROW, {"key": back_in_stock.KEY}, "mode"), automations.OFF)

	def test_since_moves_only_when_the_mode_changes(self):
		self.set_mode(reviews.KEY, automations.DRY_RUN, since=None)
		first = automations.since(reviews.KEY)
		self.assertIsNotNone(first)
		frappe.db.set_value(automations.ROW, {"key": reviews.KEY}, "since", LONG_AGO)
		frappe.get_doc(SETTINGS).save(ignore_permissions=True)   # saved again, mode unchanged
		self.assertLess(automations.since(reviews.KEY), now_datetime() - timedelta(days=1))
		self.set_mode(reviews.KEY, automations.LIVE, since=None)
		self.assertGreater(automations.since(reviews.KEY), LONG_AGO)

	def test_settings_refuse_an_unknown_or_repeated_automation(self):
		settings = frappe.get_doc(SETTINGS)
		settings.append("automations", {"key": "no-such-mail", "mode": automations.DRY_RUN})
		self.assertRaises(frappe.ValidationError, settings.save)
		settings = frappe.get_doc(SETTINGS)
		settings.append("automations", {"key": "no-such-mail", "mode": automations.OFF})
		settings.save()   # an email this version does not send may keep its row, Off
		settings = frappe.get_doc(SETTINGS)
		settings.append("automations", {"key": reviews.KEY, "mode": automations.OFF})
		settings.append("automations", {"key": reviews.KEY, "mode": automations.OFF})
		self.assertRaises(frappe.ValidationError, settings.save)

	def test_the_review_invite_cannot_be_turned_on_without_a_review_link(self):
		self.set_single(SETTINGS, "review_url", None)
		for mode in (automations.DRY_RUN, automations.LIVE):
			with self.assertRaises(frappe.ValidationError):
				self.set_mode(reviews.KEY, mode)
		self.set_mode(reviews.KEY, automations.OFF)   # Off needs none

	def test_summary_counts_the_last_seven_days(self):
		def counts():
			row = next(row for row in automations.summary() if row["key"] == reviews.KEY)
			return row["sent"], row["would_send"]

		sent, would = counts()   # what the site already holds
		self.set_mode(reviews.KEY, automations.DRY_RUN)
		for n in range(2):
			automations.deliver(reviews.KEY, contact(SUBSCRIBED), f"review:s{n}", self._values())
		old = contact(SUBSCRIBED)
		automations.deliver(reviews.KEY, old, "review:s-old", self._values())
		frappe.db.set_value(EVENT, {"contact": old, "kind": automations.WOULD_SEND}, "occurred_at", LONG_AGO)
		self.set_mode(reviews.KEY, automations.LIVE)
		automations.deliver(reviews.KEY, contact(SUBSCRIBED), "review:s9", self._values())
		self.assertEqual(counts(), (sent + 1, would + 2))
		row = next(row for row in automations.summary() if row["key"] == reviews.KEY)
		self.assertEqual((row["mode"], row["template"]), (automations.LIVE, "review-invite"))

	def test_the_events_of_one_email_are_read_by_an_index(self):
		"""The settings page counts each email's events, in a log a year of campaigns fills with millions of rows."""
		self.assertTrue(frappe.db.get_column_index(f"tab{EVENT}", "mail"))

	def test_seeding_never_overwrites_the_stores_template(self):
		frappe.db.set_value("Marketing Template", "review-invite", "subject", "Our own words")
		automations.seed_templates()
		self.assertEqual(frappe.db.get_value("Marketing Template", "review-invite", "subject"), "Our own words")
		frappe.delete_doc("Marketing Template", "review-invite", force=True, ignore_permissions=True)
		self.assertEqual(automations.seed_templates(), ["review-invite"])

	def test_the_template_of_an_automatic_email_cannot_be_deleted(self):
		"""Its email would fail for everyone it is due to, while the settings page still showed it Live."""
		manager = user("mkt-auto-manager@example.com", "Sales Manager")
		spare = make_template()
		frappe.set_user(manager)
		self.addCleanup(frappe.set_user, "Administrator")
		for key, automation in automations.registry().items():
			if automation.custom:   # a link of its own: Frappe's link check refuses it
				continue
			with self.subTest(automation=key), self.assertRaisesRegex(frappe.ValidationError, automation.label):
				frappe.delete_doc("Marketing Template", automation.template)
			self.assertTrue(frappe.db.exists("Marketing Template", automation.template))
		frappe.delete_doc("Marketing Template", spare.name)
		self.assertFalse(frappe.db.exists("Marketing Template", spare.name))

	def test_every_automation_is_registered_off_with_a_template_that_passes_its_checks(self):
		from ffl_core.marketing import templating

		for key, automation in automations.registry().items():
			if automation.custom:   # staff-added: no factory content (test_marketing_custom_emails)
				continue
			self.assertEqual(automations.mode(key), automations.OFF)
			self.assertEqual(templating.problems(automation.default, automation.sample), [], key)

	def _values(self) -> dict:
		return {"order_number": "1", "item_name": "Example", "review_url": REVIEW_LINK}

	def _bis(self) -> dict:
		return {"product_name": "Example", "product_url": "https://shop.example.com/p/1"}


# ── the review invite ─────────────────────────────────────────────────────────────────────────────────


def make_order(email: str, *, status: str = "processing", total: float = 100.0, name: str = "Pat Example") -> str:
	"""A web order as the webhook files it (first seen ``processing``), named after a fresh Woo order id."""
	_order_ids[0] += 1
	doc = frappe.get_doc({"doctype": ORDER, "woo_order_id": str(_order_ids[0]), "order_status": "Pending Fulfillment",
		"woo_status": status, "site": "retail", "customer_email": email, "customer_name": name, "order_total": total})
	doc.insert(ignore_permissions=True)
	return doc.name


def complete(order: str, *, days_ago: float = 8) -> None:
	"""WooCommerce says the order is completed (a document save, as the webhook does); then the stamp is
	moved *days_ago* back."""
	doc = frappe.get_doc(ORDER, order)
	doc.woo_status = "completed"
	doc.save(ignore_permissions=True)
	if days_ago:
		frappe.db.set_value(ORDER, order, "completed_at", now_datetime() - timedelta(days=days_ago), update_modified=False)


class ReviewInvite(_Automations):

	def setUp(self):
		super().setUp()
		self.set_mode(reviews.KEY, automations.LIVE)

	def test_the_completion_is_stamped_once_on_the_transition_only(self):
		order = make_order(address("rv"))
		self.assertIsNone(frappe.db.get_value(ORDER, order, "completed_at"))
		complete(order, days_ago=0)
		stamp = frappe.db.get_value(ORDER, order, "completed_at")
		self.assertIsNotNone(stamp)
		doc = frappe.get_doc(ORDER, order)
		doc.woo_status = "refunded"
		doc.save(ignore_permissions=True)
		doc.woo_status = "completed"
		doc.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(ORDER, order, "completed_at"), stamp)

	def test_an_order_first_seen_completed_is_never_stamped_nor_invited(self):
		email = address("rv")
		order = make_order(email, status="completed")
		self.assertIsNone(frappe.db.get_value(ORDER, order, "completed_at"))
		reviews.due()
		self.assertFalse(frappe.db.exists("Marketing Contact", email))

	def test_a_week_after_completion_one_invite_and_never_a_second(self):
		email = address("rv")
		order = make_order(email)
		complete(order)
		reviews.due()
		reviews.due()
		rows = queue_rows(email)
		self.assertEqual(len(rows), 1)
		self.assertIn(REVIEW_LINK.split("//")[1], rows[0].message)
		woo_id = frappe.db.get_value(ORDER, order, "woo_order_id")
		self.assertTrue(frappe.db.exists(EVENT, {"contact": email, "kind": "Sent", "campaign": f"review:{woo_id}"}))
		self.assertEqual(frappe.db.get_value("Marketing Contact", email, "status"), NOT_SUBSCRIBED)

	def test_not_before_seven_days(self):
		email = address("rv")
		complete(make_order(email), days_ago=6)
		reviews.due()
		self.assertEqual(queue_rows(email), [])

	def test_each_order_gets_its_own_invite(self):
		email = address("rv")
		complete(make_order(email))
		complete(make_order(email))
		reviews.due()
		self.assertEqual(len(queue_rows(email)), 2)

	def test_dry_run_then_live_sends_once(self):
		self.set_mode(reviews.KEY, automations.DRY_RUN)
		email = address("rv")
		complete(make_order(email))
		reviews.due()
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(kinds(email).count(automations.WOULD_SEND), 1)
		reviews.due()
		self.assertEqual(kinds(email).count(automations.WOULD_SEND), 1)
		self.set_mode(reviews.KEY, automations.LIVE)
		reviews.due()
		reviews.due()
		self.assertEqual(len(queue_rows(email)), 1)

	def test_an_order_due_before_the_current_mode_is_never_invited(self):
		email = address("rv")
		complete(make_order(email), days_ago=8)
		self.set_mode(reviews.KEY, automations.LIVE, since=now_datetime() - timedelta(hours=12))
		reviews.due()
		self.assertEqual(queue_rows(email), [])
		# Switched Off and on again: what came due while it was Off is not mailed either.
		self.set_mode(reviews.KEY, automations.OFF, since=None)
		self.set_mode(reviews.KEY, automations.LIVE, since=None)
		reviews.due()
		self.assertEqual(queue_rows(email), [])

	def test_an_invite_more_than_three_days_late_is_not_sent(self):
		email = address("rv")
		complete(make_order(email), days_ago=7 + 4)
		reviews.due()
		self.assertEqual(queue_rows(email), [])

	def test_an_order_without_a_completion_stamp_is_never_invited(self):
		email = address("rv")
		order = make_order(email)
		frappe.db.set_value(ORDER, order, "woo_status", "completed")   # completed before the stamp existed
		reviews.due()
		self.assertEqual(queue_rows(email), [])

	def test_a_fully_refunded_order_gets_none_a_partly_refunded_one_does(self):
		full, part = address("rv"), address("rv")
		for email, amount in ((full, 100.0), (part, 40.0)):
			order = make_order(email)
			complete(order)
			doc = frappe.get_doc(ORDER, order)
			doc.append("refunds", {"woo_refund_id": frappe.generate_hash(length=6), "refund_amount": amount})
			doc.save(ignore_permissions=True)
		reviews.due()
		self.assertEqual(queue_rows(full), [])
		self.assertEqual(len(queue_rows(part)), 1)

	def test_a_cancelled_or_refunded_order_gets_none(self):
		cancelled, refunded = address("rv"), address("rv")
		order = make_order(cancelled)
		complete(order)
		frappe.db.set_value(ORDER, order, "order_status", "Cancelled")
		order = make_order(refunded)
		complete(order)
		frappe.db.set_value(ORDER, order, "woo_status", "refunded")
		reviews.due()
		self.assertEqual(queue_rows(cancelled), [])
		self.assertEqual(queue_rows(refunded), [])

	def test_unsubscribed_bounced_or_complained_buyers_get_none(self):
		emails = []
		for status in (UNSUBSCRIBED, BOUNCED, COMPLAINED):
			email = contact(SUBSCRIBED)
			contacts.set_status(email, status)
			complete(make_order(email))
			emails.append(email)
		reviews.due()
		for email in emails:
			self.assertEqual(queue_rows(email), [], email)

	def test_without_a_review_link_nothing_happens_at_all(self):
		email = address("rv")
		complete(make_order(email))
		self.set_single(SETTINGS, "review_url", None)
		self.assertEqual(reviews.due(), {})
		self.assertFalse(frappe.db.exists("Marketing Contact", email))

	def test_a_counter_sale_gets_no_invite(self):
		from ffl_core.tests.marketing_support import make_customer
		from ffl_core.tests.test_customer_flags import _sales_invoice

		email = address("rv")
		customer = make_customer(email)
		invoice = _sales_invoice(customer.name)
		invoice.insert()
		invoice.submit()
		frappe.db.set_value("Sales Invoice", invoice.name, "posting_date", frappe.utils.add_days(frappe.utils.nowdate(), -8))
		reviews.due()
		self.assertEqual(frappe.get_all("Email Queue Recipient", filters={"recipient": email}), [])
		self.assertFalse(frappe.db.exists(EVENT, {"contact": email, "mail": reviews.KEY}))

	def test_one_failing_order_does_not_stop_the_others(self):
		first, second = address("rv"), address("rv")
		complete(make_order(first))
		complete(make_order(second))
		frappe.db.savepoint("before_run")
		# The first contact's locked read refused once (a concurrent unsubscribe, say): that one is left
		# for the next run, the second still goes.
		with refused("frappe.db.get_value", lambda doctype=None, *a, **k: doctype == "Marketing Contact"
				and k.get("for_update"), back_to=None):
			counts = reviews.due()
		self.assertEqual(counts.get("retry"), 1)
		self.assertEqual(len(queue_rows(first)) + len(queue_rows(second)), 1)
		reviews.due()
		self.assertEqual((len(queue_rows(first)), len(queue_rows(second))), (1, 1))


# ── back in stock ─────────────────────────────────────────────────────────────────────────────────────


def make_request(email: str, *, product_id: str | None = "501", status: str = OPEN, url: str = "") -> str:
	return frappe.get_doc({"doctype": REQUEST, "contact": email, "kind": BACK_IN_STOCK, "status": status,
		"web_product_id": product_id, "label": "Example Rifle", "url": url or "https://shop.example.com/p/rifle/",
		"requested_at": now_datetime()}).insert(ignore_permissions=True).name


class BackInStock(_Automations):

	def setUp(self):
		super().setUp()
		self.set_mode(back_in_stock.KEY, automations.LIVE)
		self.for_sale = set()
		patcher = patch.object(back_in_stock, "product_in_stock", side_effect=lambda pid: pid in self.for_sale)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_back_for_sale_one_notice_and_the_request_is_notified(self):
		email = contact(SUBSCRIBED)
		request = make_request(email, product_id="601")
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])
		self.for_sale.add("601")
		back_in_stock.due()
		back_in_stock.due()
		rows = queue_rows(email)
		self.assertEqual(len(rows), 1)
		self.assertNotIn("$", rows[0].message)
		self.assertEqual(frappe.db.get_value(REQUEST, request, "status"), NOTIFIED)
		self.assertTrue(frappe.db.exists(EVENT, {"contact": email, "kind": "Sent", "campaign": f"bis:{request}"}))

	def test_only_the_same_website_product(self):
		email = contact(SUBSCRIBED)
		make_request(email, product_id="602")
		self.for_sale.add("603")
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])

	def test_a_request_without_a_website_product_is_never_notified(self):
		email = contact(SUBSCRIBED)
		make_request(email, product_id=None)
		self.for_sale.add(None)
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])

	def test_not_subscribed_contacts_are_never_notified_and_stay_open(self):
		email = contact(NOT_SUBSCRIBED)
		request = make_request(email, product_id="604")
		self.for_sale.add("604")
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(frappe.db.get_value(REQUEST, request, "status"), OPEN)
		self.assertEqual(kinds(email), [])

	def test_suppressed_contacts_are_never_notified(self):
		for status in (UNSUBSCRIBED, BOUNCED, COMPLAINED):
			email = contact(SUBSCRIBED)
			make_request(email, product_id="605")
			contacts.set_status(email, status)
			self.for_sale.add("605")
			back_in_stock.due()
			self.assertEqual(queue_rows(email), [], status)

	def test_closed_or_notified_requests_are_left_alone(self):
		email = contact(SUBSCRIBED)
		make_request(email, product_id="606", status="Closed")
		make_request(email, product_id="606", status=NOTIFIED)
		self.for_sale.add("606")
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])

	def test_dry_run_then_live_sends_once_and_the_dry_run_leaves_the_request_open(self):
		self.set_mode(back_in_stock.KEY, automations.DRY_RUN)
		email = contact(SUBSCRIBED)
		request = make_request(email, product_id="607")
		self.for_sale.add("607")
		back_in_stock.due()
		back_in_stock.due()
		self.assertEqual(queue_rows(email), [])
		self.assertEqual(kinds(email).count(automations.WOULD_SEND), 1)
		self.assertEqual(frappe.db.get_value(REQUEST, request, "status"), OPEN)
		self.set_mode(back_in_stock.KEY, automations.LIVE)
		back_in_stock.due()
		back_in_stock.due()
		self.assertEqual(len(queue_rows(email)), 1)

	def test_a_request_with_no_page_to_link_to_is_skipped_once_and_does_not_hold_up_the_rest(self):
		stuck, fine = contact(SUBSCRIBED), contact(SUBSCRIBED)
		request = make_request(stuck, product_id="608")
		frappe.db.set_value(REQUEST, request, "url", None, update_modified=False)
		make_request(fine, product_id="608")
		self.for_sale.add("608")
		with patch.object(back_in_stock, "product_url", side_effect=lambda row: row.url or ""), \
				patch.object(back_in_stock, "BATCH", 1):
			first, second = back_in_stock.due(), back_in_stock.due()
		self.assertEqual((first, second), ({"no_link": 1}, {automations.QUEUED: 1}))
		self.assertEqual((kinds(stuck).count("Skipped"), queue_rows(stuck), len(queue_rows(fine))), (1, [], 1))
		self.assertEqual(frappe.db.get_value(REQUEST, request, "status"), OPEN)

	def test_at_most_fifty_a_run_oldest_first(self):
		self.for_sale.add("608")
		emails = []
		for n in range(back_in_stock.BATCH + 2):
			email = contact(SUBSCRIBED)
			request = make_request(email, product_id="608")
			frappe.db.set_value(REQUEST, request, "requested_at", LONG_AGO + timedelta(minutes=n))
			emails.append(email)
		back_in_stock.due()
		sent = [email for email in emails if queue_rows(email)]
		self.assertEqual(sent, emails[:back_in_stock.BATCH])
		back_in_stock.due()
		self.assertTrue(all(queue_rows(email) for email in emails))


class WebProductInStock(_Automations):
	"""``mapping.web_product_in_stock``: the quantity this POS publishes, for real."""

	def test_an_item_level_product(self):
		from ffl_core.tests.test_preorder_handover import _units_in
		from ffl_woo_sync.woocommerce.mapping import web_product_in_stock

		code = f"_T BIS {frappe.generate_hash(length=6)}"
		frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": "All Item Groups",
			"stock_uom": "Nos", "is_stock_item": 1, "standard_rate": 25}).insert(ignore_permissions=True)
		product = str(random.randint(10**8, 9 * 10**8))
		frappe.db.set_value("Item", code, {"woo_product_id": product, "woo_listed": 1})
		self.assertFalse(web_product_in_stock(product))   # nothing on the shelf
		with patch("frappe.enqueue"):
			_units_in(code, 2)
		self.assertTrue(web_product_in_stock(product))
		frappe.db.set_value("Item", code, "woo_delisted", 1)
		self.assertFalse(web_product_in_stock(product))
		frappe.db.set_value("Item", code, {"woo_delisted": 0, "woo_listed": 0})
		self.assertFalse(web_product_in_stock(product))
		self.assertFalse(web_product_in_stock("no-such-product"))
		self.assertFalse(web_product_in_stock(""))
