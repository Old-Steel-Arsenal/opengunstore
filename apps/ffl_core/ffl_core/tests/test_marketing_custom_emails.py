"""Custom automatic emails (``marketing.custom_emails``): staff-added Marketing Custom Emails, their place
among the automatic emails, and the three triggers with their filters and protections.

Site tests: real contacts, real Woo Online Orders, real submitted counter sales (the register stand-in of
test_sales_summary), the real mailer queueing into the real Email Queue.
"""
from __future__ import annotations

import random
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import EVENT, SETTINGS, automations, custom_emails, tags
from ffl_core.marketing.contacts import NOT_SUBSCRIBED, SENT, SUBSCRIBED, UNSUBSCRIBED, log_event, set_status
from ffl_core.marketing.templating import TEMPLATE
from ffl_core.tests.marketing_mail_support import contact, queue_rows
from ffl_core.tests.test_marketing_automations import _Automations, complete, make_order
from ffl_core.tests.test_sales_summary import SummaryFixtures

ORDER = "Woo Online Order"
BODY_TEMPLATE = "custom-test-body"
PARENT, CHILD, OTHER = "_Test Mkt Parent", "_Test Mkt Child", "_Test Mkt Other"
IN_CHILD, IN_OTHER = "_TEST-MKT-SCOPE", "_TEST-MKT-SLING"


def ensure_fixtures() -> None:
	if not frappe.db.exists(TEMPLATE, BODY_TEMPLATE):
		frappe.get_doc({"doctype": TEMPLATE, "template_name": BODY_TEMPLATE, "subject": "About your {{ item_name }}",
			"body": "<p>Thanks for the {{ item_name }} ({{ order_number }}).</p>",
			"sample": frappe.as_json(custom_emails.SAMPLE)}).insert(ignore_permissions=True)
	for name, parent, is_group in ((PARENT, "All Item Groups", 1), (CHILD, PARENT, 0), (OTHER, "All Item Groups", 0)):
		if not frappe.db.exists("Item Group", name):
			frappe.get_doc({"doctype": "Item Group", "item_group_name": name, "parent_item_group": parent,
				"is_group": is_group}).insert(ignore_permissions=True)
	for code, group in ((IN_CHILD, CHILD), (IN_OTHER, OTHER)):
		if not frappe.db.exists("Item", code):
			frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": group,
				"stock_uom": "Nos", "is_stock_item": 0}).insert(ignore_permissions=True)


def make_custom(trigger: str, *, days: int = 3, groups=(), template: str = BODY_TEMPLATE, **fields) -> str:
	doc = frappe.get_doc({"doctype": custom_emails.DOCTYPE, "label": f"Test {random.randint(1, 10**9)}",
		"trigger": trigger, "delay_days": days, "template": template,
		"item_groups": [{"item_group": g} for g in groups], **fields})
	doc.insert(ignore_permissions=True)
	return doc.name


def joined(days_ago: float, status: str = SUBSCRIBED) -> str:
	"""A contact that subscribed *days_ago*."""
	email = contact(status)
	frappe.db.set_value(EVENT, {"contact": email, "kind": SUBSCRIBED}, "occurred_at",
		now_datetime() - timedelta(days=days_ago), update_modified=False)
	return email


def sent_of(key: str, email: str) -> list[str]:
	return frappe.get_all(EVENT, filters={"contact": email, "mail": key}, pluck="kind")


class _Custom(_Automations):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_fixtures()


class Setup(_Custom):

	def test_a_custom_email_is_an_automatic_email_that_starts_off(self):
		key = make_custom(custom_emails.JOINED)
		self.assertTrue(key.startswith(custom_emails.PREFIX))
		row = next(a for a in automations.summary() if a["key"] == key)
		self.assertEqual((row["mode"], row["custom"], row["template"]), (automations.OFF, True, BODY_TEMPLATE))
		self.assertFalse(next(a for a in automations.summary() if a["key"] == "welcome")["custom"])
		self.set_mode(key, automations.LIVE)
		self.assertEqual(automations.mode(key), automations.LIVE)

	def test_the_same_name_twice_is_refused_and_keys_stay_apart(self):
		first = make_custom(custom_emails.JOINED, label="Second welcome")
		with self.assertRaises(frappe.UniqueValidationError):
			make_custom(custom_emails.JOINED, label="Second welcome")
		self.assertEqual(first, "custom-second-welcome")

	def test_a_template_needing_a_value_it_will_not_get_is_refused(self):
		frappe.get_doc({"doctype": TEMPLATE, "template_name": "custom-test-coupon", "subject": "Hi",
			"body": "<p>{{ coupon_code }}</p>", "sample": '{"coupon_code": "X"}'}).insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			make_custom(custom_emails.JOINED, template="custom-test-coupon")

	def test_tags_must_be_tags_and_joined_has_no_item_groups(self):
		with self.assertRaises(frappe.ValidationError):
			make_custom(custom_emails.JOINED, include_tags="not a tag")
		key = make_custom(custom_emails.JOINED, groups=[CHILD], include_tags="vip, vip, range")
		doc = frappe.get_doc(custom_emails.DOCTYPE, key)
		self.assertEqual((doc.item_groups, doc.include_tags), ([], "vip, range"))

	def test_deleting_it_takes_its_settings_row_and_seeding_leaves_it_alone(self):
		key = make_custom(custom_emails.JOINED)
		self.set_mode(key, automations.LIVE)
		self.assertNotIn(BODY_TEMPLATE, automations.seed_templates())
		frappe.delete_doc(custom_emails.DOCTYPE, key, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(automations.ROW, {"key": key}))
		self.assertNotIn(key, automations.registry())
		frappe.get_doc(SETTINGS).save(ignore_permissions=True)   # the settings still save

	def test_a_settings_form_opened_before_an_edit_does_not_undo_its_restart(self):
		key = make_custom(custom_emails.JOINED)
		self.set_mode(key, automations.LIVE)
		stale_form = frappe.get_doc(SETTINGS)
		frappe.get_doc(custom_emails.DOCTYPE, key).save(ignore_permissions=True)
		restarted = automations.since(key)
		self.assertGreater(restarted, now_datetime() - timedelta(minutes=1))
		stale_form.save(ignore_permissions=True)
		self.assertEqual(automations.since(key), restarted)

	def test_a_settings_form_opened_before_a_delete_still_saves(self):
		key = make_custom(custom_emails.JOINED)
		self.set_mode(key, automations.LIVE)
		stale_form = frappe.get_doc(SETTINGS)
		frappe.delete_doc(custom_emails.DOCTYPE, key, ignore_permissions=True)
		stale_form.save(ignore_permissions=True)
		self.assertFalse(frappe.db.exists(automations.ROW, {"key": key}))

	def test_a_deleted_emails_key_is_never_given_again(self):
		key = make_custom(custom_emails.JOINED, label="Reuse me")
		self.set_mode(key, automations.LIVE)
		joined(4)
		custom_emails.due()
		frappe.delete_doc(custom_emails.DOCTYPE, key, ignore_permissions=True)
		self.assertNotEqual(make_custom(custom_emails.JOINED, label="Reuse me"), key)

	def test_an_edit_while_on_starts_it_over(self):
		key = make_custom(custom_emails.JOINED)
		self.set_mode(key, automations.LIVE)
		email = joined(4)
		doc = frappe.get_doc(custom_emails.DOCTYPE, key)
		doc.delay_days = 2
		doc.save(ignore_permissions=True)
		custom_emails.due()
		self.assertEqual(queue_rows(email), [])


class Joined(_Custom):

	def setUp(self):
		super().setUp()
		self.key = make_custom(custom_emails.JOINED)
		self.set_mode(self.key, automations.LIVE)

	def test_days_after_joining_one_mail_and_never_a_second(self):
		email = joined(4)
		early = joined(1)
		custom_emails.due()
		custom_emails.due()
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual(sent_of(self.key, email), [SENT])
		self.assertEqual(queue_rows(early), [])

	def test_a_re_subscribe_an_import_or_the_customer_backfill_is_not_a_join(self):
		from ffl_core.marketing import customers, lists

		again = joined(4)
		frappe.db.set_value(EVENT, {"contact": again, "kind": SUBSCRIBED}, "occurred_at",
			now_datetime() - timedelta(days=30), update_modified=False)
		log_event(again, SUBSCRIBED, occurred_at=now_datetime() - timedelta(days=4))   # a form sent again
		imported = f"imp-{random.randint(1, 10**9)}@example.org"
		lists.import_contacts([{"email": imported}], consent_channel="show", write=True)
		backfilled = f"bf-{random.randint(1, 10**9)}@example.org"
		customers.add_customer(backfilled, backfill=True)
		for email in (imported, backfilled):
			frappe.db.set_value(EVENT, {"contact": email, "kind": SUBSCRIBED}, "occurred_at",
				now_datetime() - timedelta(days=4), update_modified=False)
		custom_emails.due()
		self.assertEqual([queue_rows(e) for e in (again, imported, backfilled)], [[], [], []])

	def test_only_subscribed_contacts_and_nothing_logged_for_the_others(self):
		gone = joined(4)
		set_status(gone, UNSUBSCRIBED)
		custom_emails.due()
		self.assertEqual((queue_rows(gone), sent_of(self.key, gone)), ([], []))

	def test_what_came_due_before_it_was_on_or_too_long_ago_is_not_sent(self):
		stale = joined(10)   # due a week ago: past STALE
		custom_emails.due()
		self.assertEqual(queue_rows(stale), [])
		email = joined(4)    # due a day ago, before the mode changed just now
		self.set_mode(self.key, automations.DRY_RUN, since=None)
		self.set_mode(self.key, automations.LIVE, since=None)
		custom_emails.due()
		self.assertEqual(queue_rows(email), [])

	def test_include_and_exclude_tags(self):
		doc = frappe.get_doc(custom_emails.DOCTYPE, self.key)
		doc.include_tags, doc.exclude_tags = "vip", "staff"
		doc.save(ignore_permissions=True)
		self.set_mode(self.key, automations.LIVE)
		plain, vip, vip_staff = joined(4), joined(4), joined(4)
		tags.add(vip, "vip")
		tags.add(vip_staff, "vip", "staff")
		custom_emails.due()
		self.assertEqual([len(queue_rows(e)) for e in (plain, vip, vip_staff)], [0, 1, 0])

	def test_someone_who_bought_since_is_not_mailed(self):
		email = joined(4)
		make_order(email)
		custom_emails.due()
		self.assertEqual(queue_rows(email), [])

	def test_an_unpaid_order_or_the_order_they_joined_at_is_not_buying_again(self):
		failed = joined(4)
		make_order(failed, status="failed")
		at_checkout = joined(4)
		order = make_order(at_checkout)
		frappe.db.set_value(ORDER, order, "creation", now_datetime() - timedelta(days=4) + timedelta(hours=5),
			update_modified=False)
		custom_emails.due()
		self.assertEqual([len(queue_rows(e)) for e in (failed, at_checkout)], [1, 1])

	def test_those_who_must_wait_do_not_take_the_batch_from_those_who_can_go(self):
		doc = frappe.get_doc(custom_emails.DOCTYPE, self.key)
		doc.include_tags = "vip"
		doc.save(ignore_permissions=True)
		self.set_mode(self.key, automations.LIVE)
		untagged = joined(4.5)
		vip = joined(4)
		tags.add(vip, "vip")
		with patch.object(custom_emails, "BATCH", 1):
			custom_emails.due()
		self.assertEqual((queue_rows(untagged), len(queue_rows(vip))), ([], 1))

	def test_in_a_dry_run_the_cap_counts_what_would_send(self):
		second = make_custom(custom_emails.JOINED)
		self.set_mode(self.key, automations.DRY_RUN)
		self.set_mode(second, automations.DRY_RUN)
		email = joined(4)
		custom_emails.due()
		self.assertEqual(len(frappe.get_all(EVENT, {"contact": email, "kind": automations.WOULD_SEND})), 1)

	def test_frequency_cap_waits_and_sends_later(self):
		email = joined(4)
		log_event(email, SENT, mail="other", campaign="other-campaign")
		custom_emails.due()
		self.assertEqual(queue_rows(email), [])
		frappe.db.set_value(EVENT, {"contact": email, "campaign": "other-campaign"}, "occurred_at",
			now_datetime() - custom_emails.QUIET - timedelta(minutes=1), update_modified=False)
		custom_emails.due()
		self.assertEqual(len(queue_rows(email)), 1)

	def test_a_dry_run_logs_would_send_then_live_still_sends(self):
		email = joined(4)
		self.set_mode(self.key, automations.DRY_RUN)
		custom_emails.due()
		custom_emails.due()
		self.assertEqual((queue_rows(email), sent_of(self.key, email)), ([], [automations.WOULD_SEND]))
		self.set_mode(self.key, automations.LIVE)
		custom_emails.due()
		self.assertEqual(len(queue_rows(email)), 1)


class WebOrder(_Custom):

	def setUp(self):
		super().setUp()
		self.key = make_custom(custom_emails.WEB_ORDER, groups=[PARENT])
		self.set_mode(self.key, automations.LIVE)

	def order(self, item: str, *, status: str = SUBSCRIBED, total: float = 100.0) -> tuple[str, str]:
		email = contact(status)
		name = make_order(email, total=total)
		doc = frappe.get_doc(ORDER, name)
		doc.append("lines", {"item_code": item, "qty": 1})
		doc.save(ignore_permissions=True)
		complete(name, days_ago=4)
		return email, name

	def test_an_order_with_an_item_under_the_group_gets_one_mail_naming_it(self):
		email, name = self.order(IN_CHILD)
		other, _ = self.order(IN_OTHER)
		custom_emails.due()
		custom_emails.due()
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual(queue_rows(other), [])
		woo_id = frappe.db.get_value(ORDER, name, "woo_order_id")
		self.assertTrue(frappe.db.exists(EVENT, {"contact": email, "kind": SENT, "campaign": f"{self.key}:w{woo_id}"}))

	def test_without_a_filter_an_order_with_no_known_item_still_counts(self):
		key = make_custom(custom_emails.WEB_ORDER)
		self.set_mode(key, automations.LIVE)
		email = contact(SUBSCRIBED)
		name = make_order(email)
		complete(name, days_ago=4)
		custom_emails.due()
		self.assertTrue(frappe.db.exists(EVENT, {"contact": email, "kind": SENT, "mail": key}))

	def test_a_refunded_order_or_a_buyer_not_subscribed_gets_nothing(self):
		refunded, name = self.order(IN_CHILD)
		doc = frappe.get_doc(ORDER, name)
		doc.append("refunds", {"refund_amount": 100, "woo_refund_id": "1"})
		doc.save(ignore_permissions=True)
		buyer, _ = self.order(IN_CHILD, status=NOT_SUBSCRIBED)
		custom_emails.due()
		self.assertEqual((queue_rows(refunded), queue_rows(buyer), sent_of(self.key, buyer)), ([], [], []))


class StoreSale(_Custom, SummaryFixtures):

	def setUp(self):
		super().setUp()
		self.key = make_custom(custom_emails.STORE_SALE, groups=[CHILD])
		self.set_mode(self.key, automations.LIVE)
		self.email = contact(SUBSCRIBED)
		frappe.db.set_value("Marketing Contact", self.email, "customer", "_Test CD Customer")

	def sale(self, item: str, days_ago: float = 4):
		inv = self._paid_sale([(item, 10)])
		when = now_datetime() - timedelta(days=days_ago)
		frappe.db.set_value("POS Invoice", inv.name, {"posting_date": when.date(), "posting_time": when.time()},
			update_modified=False)
		return inv.name

	def test_a_sale_with_an_item_in_the_group_mails_the_customers_contact_once(self):
		name = self.sale(IN_CHILD)
		custom_emails.due()
		custom_emails.due()
		self.assertEqual(len(queue_rows(self.email)), 1)
		self.assertTrue(frappe.db.exists(EVENT, {"contact": self.email, "kind": SENT, "campaign": f"{self.key}:s{name}"}))

	def test_a_pickup_ticket_of_a_web_or_counter_order_is_not_a_store_purchase(self):
		name = self.sale(IN_CHILD)
		frappe.db.set_value("POS Invoice", name, "ffl_counter_order", "X-1", update_modified=False)
		custom_emails.due()
		self.assertEqual(queue_rows(self.email), [])

	def test_a_sale_outside_the_group_or_a_newer_sale_sends_nothing(self):
		self.sale(IN_OTHER)
		custom_emails.due()
		self.assertEqual(queue_rows(self.email), [])
		self.sale(IN_CHILD, days_ago=4)
		self.sale(IN_OTHER, days_ago=1)   # bought again since: that one has its own turn
		custom_emails.due()
		self.assertEqual(queue_rows(self.email), [])
