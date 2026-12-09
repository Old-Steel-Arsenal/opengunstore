"""The welcome email and its signup coupon (``marketing.welcome``).

Site tests: subscriptions arrive as the website sends them (``events.receive``), real contacts, the real
mailer queueing into the real Email Queue. The one double is the website itself: the WooCommerce client
the POS asks it through (:class:`Website`), scripted per test.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import EVENT, SETTINGS, automations, contacts, events, tags, welcome
from ffl_core.marketing.contacts import SENT, SKIPPED, SUBSCRIBED, UNSUBSCRIBED
from ffl_core.tests.marketing_campaign_support import TOPIC
from ffl_core.tests.marketing_mail_support import contact, html_of, queue_rows
from ffl_core.tests.marketing_support import address, make_customer
from ffl_core.tests.test_marketing_automations import _Automations, kinds, make_order

FORM = "New Arrivals capture (footer)"
CLIENT = "ffl_woo_sync.woocommerce.client.WooCommerceClient.from_settings"
_n = [0]


class Website:
	"""The website as the POS client sees it. ``coupons``: the answer to ``POST signup-coupon`` (a dict,
	or an exception to raise); ``states``: ``{code: answer}`` for ``GET signup-coupon`` (a dict, or an
	exception). Every call is recorded."""

	def __init__(self):
		self.coupons: list = []
		self.states: dict = {}
		self.posts: list[str] = []
		self.gets: list[str] = []

	def post(self, path, namespace=None, json=None, **kwargs):
		assert (path, namespace) == ("signup-coupon", "ffl-core/v1"), path
		self.posts.append(json["email"])
		answer = self.coupons.pop(0) if self.coupons else RuntimeError("no answer scripted")
		if isinstance(answer, Exception):
			raise answer
		return answer

	def get(self, path, namespace=None, params=None, **kwargs):
		assert (path, namespace) == ("signup-coupon", "ffl-core/v1"), path
		self.gets.append(params["code"])
		answer = self.states.get(params["code"], RuntimeError("404"))
		if isinstance(answer, Exception):
			raise answer
		return answer


def coupon(code: str = None, *, hours: float = 72, minimum: str = "100.00", exclusions: bool = True) -> dict:
	_n[0] += 1
	expires = (datetime.utcnow() + timedelta(hours=hours)).replace(microsecond=0)
	return {"code": code or f"CODE{_n[0]}X", "label": "$20 off", "minimum": minimum,
		"expires_at": expires.isoformat() + "+00:00", "has_exclusions": exclusions}


def subscribe(email: str, *, source: str = FORM, when=None, tags_=("new-arrivals",)) -> None:
	"""A ``contact.subscribed`` from the website, as its bridge sends it."""
	_n[0] += 1
	occurred = (when or now_datetime()).isoformat()   # no offset: the site's own time
	out = events.receive([{"id": f"w-{frappe.generate_hash(length=8)}-{_n[0]}", "type": "contact.subscribed",
		"occurred_at": occurred, "data": {"email": email, "source": source, "tags": list(tags_)}}])
	assert out["accepted"], out


def mails(email: str) -> list[str]:
	return [html_of(row.message) for row in queue_rows(email)]


class _Welcome(_Automations):

	def setUp(self):
		super().setUp()
		self.site = Website()
		patcher = patch(CLIENT, return_value=self.site)
		patcher.start()
		self.addCleanup(patcher.stop)

	def kept(self, email: str):
		return frappe.db.get_value(welcome.COUPON, email, ["code", "reason", "expires_at", "state"], as_dict=True)


# ── the website event's mark ────────────────────────────────────────────────────────────────────────


class JoinedMark(_Welcome):

	def test_only_the_form_that_first_subscribed_the_contact_is_marked_joined(self):
		email = address("wl")
		subscribe(email)
		subscribe(email)
		marks = [frappe.parse_json(e.detail).get("joined") for e in frappe.get_all(EVENT,
			filters={"contact": email, "kind": SUBSCRIBED}, fields=["detail"], order_by="creation asc")]
		self.assertEqual(marks, [True, None])

	def test_a_contact_subscribed_another_way_is_not_marked(self):
		email = contact(SUBSCRIBED)   # e.g. a store customer, or an import
		subscribe(email)
		detail = frappe.parse_json(frappe.get_all(EVENT, filters={"contact": email, "kind": SUBSCRIBED},
			fields=["detail"], order_by="creation desc", limit=1)[0].detail)
		self.assertNotIn("joined", detail)


# ── the welcome ─────────────────────────────────────────────────────────────────────────────────────


class Welcome(_Welcome):

	def setUp(self):
		super().setUp()
		self.set_mode(welcome.KEY, automations.LIVE)

	def test_a_new_subscriber_gets_one_welcome_with_the_websites_code(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon("WELC2345")]
		counts = welcome.due()
		self.assertEqual(counts, {automations.QUEUED: 1})
		(html,) = mails(email)
		self.assertIn("WELC2345", html)
		self.assertIn("Valid on orders over $100.", html)
		self.assertEqual(self.site.posts, [email])
		self.assertEqual(self.kept(email).code, "WELC2345")
		key = frappe.db.get_value(EVENT, {"contact": email, "kind": SENT}, "dedupe_key")
		self.assertEqual(key, f"sent:welcome:{email}")

	def test_running_again_sends_nothing_and_never_asks_the_website_again(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon()]
		welcome.due()
		self.assertEqual(welcome.due(), {})
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual(self.site.posts, [email])

	def test_submitting_the_form_again_brings_no_second_welcome(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon()]
		welcome.due()
		subscribe(email)
		subscribe(email, source="Model alert: mosin-nagant", tags_=("model-alert-mosin-nagant",))
		welcome.due()
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual(len(self.site.posts), 1)

	def test_unsubscribing_and_subscribing_again_brings_no_second_welcome(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon()]
		welcome.due()
		contacts.set_status(email, UNSUBSCRIBED)
		subscribe(email)   # the website still reports the form; the contact stays unsubscribed
		welcome.due()
		# the unsubscribe took the queued welcome back (its Sent became a Skipped): still one welcome event
		self.assertEqual(len(frappe.get_all(EVENT, filters={"contact": email, "campaign": welcome.DEDUPE})), 1)
		self.assertEqual(len(self.site.posts), 1)

	def test_someone_who_subscribed_before_the_switch_and_comes_back_gets_nothing(self):
		email = address("wl")
		subscribe(email, when=now_datetime() - timedelta(hours=2))
		self.set_mode(welcome.KEY, automations.LIVE, since=now_datetime() - timedelta(hours=1))
		subscribe(email)   # after the switch, but not a first consent
		self.assertEqual(welcome.due(), {})
		self.assertEqual((queue_rows(email), self.site.posts), ([], []))

	def test_two_channels_bring_one_welcome(self):
		first, second = address("wl"), address("wl")
		subscribe(first)
		subscribe(first, source="Back-in-stock: Example Rifle", tags_=("back-in-stock",))
		subscribe(second, source="Fluent Forms: Contact us")
		subscribe(second)
		self.site.coupons = [coupon()]
		welcome.due()
		self.assertEqual(len(queue_rows(first)), 1)
		self.assertEqual(queue_rows(second), [], "the first consent was a Fluent Forms one: no welcome")
		self.assertEqual(self.site.posts, [first])

	def test_fluent_forms_subscribers_get_no_welcome(self):
		email = address("wl")
		subscribe(email, source="Fluent Forms: Range sign-up")
		self.assertEqual(welcome.due(), {})
		self.assertEqual(self.site.posts, [])

	def test_a_model_alert_counts_as_subscribing(self):
		email = address("wl")
		subscribe(email, source="Model alert: mosin-nagant", tags_=("model-alert-mosin-nagant",))
		self.site.coupons = [coupon()]
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})

	def test_nobody_who_subscribed_before_the_switch_is_welcomed(self):
		email = address("wl")
		subscribe(email, when=now_datetime() - timedelta(minutes=30))
		self.set_mode(welcome.KEY, automations.LIVE, since=now_datetime() - timedelta(minutes=10))
		self.assertEqual(welcome.due(), {})
		self.assertEqual((queue_rows(email), self.site.posts), ([], []))

	def test_a_form_older_than_three_days_is_not_welcomed(self):
		email = address("wl")
		subscribe(email, when=now_datetime() - welcome.STALE - timedelta(hours=1))
		self.assertEqual(welcome.due(), {})
		self.assertEqual(self.site.posts, [])

	def test_a_contact_the_previous_plugin_welcomed_is_not_welcomed_again(self):
		email = address("wl")
		subscribe(email)
		tags.add(email, welcome.WELCOMED)
		buyer = address("wl")
		make_order(buyer)   # no coupon to wait for: only the tag keeps this one from mail
		subscribe(buyer)
		tags.add(buyer, welcome.WELCOMED)
		self.assertEqual(welcome.due(), {"welcomed_before": 2})
		self.assertEqual((queue_rows(email), queue_rows(buyer), self.site.posts), ([], [], []))

	def test_a_contact_suppressed_before_the_run_gets_nothing_and_no_code_is_made(self):
		email = address("wl")
		subscribe(email)
		contacts.set_status(email, UNSUBSCRIBED)
		welcome.due()
		self.assertEqual((queue_rows(email), self.site.posts), ([], []))
		self.assertIn(SKIPPED, kinds(email))

	def test_a_buyer_gets_the_welcome_without_a_coupon_and_the_website_is_not_asked(self):
		email = address("wl")
		make_order(email)
		subscribe(email)
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})
		(html,) = mails(email)
		self.assertNotIn("your first order", html)
		self.assertEqual(self.site.posts, [])

	def test_a_store_customer_with_a_submitted_invoice_gets_no_coupon(self):
		email = address("wl")
		customer = make_customer(email, email_id=email)
		invoice = frappe.new_doc("Sales Invoice")
		invoice.update({"name": f"_T-WL-{frappe.generate_hash(length=8)}", "customer": customer.name,
			"company": frappe.defaults.get_global_default("company"), "posting_date": frappe.utils.today(), "docstatus": 1})
		invoice.db_insert()   # only its customer and docstatus are read here
		self.assertTrue(welcome.has_orders(email))
		subscribe(email)
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})
		self.assertNotIn("your first order", mails(email)[0])
		self.assertEqual(self.site.posts, [])

	def test_a_kept_coupon_rides_the_welcome_even_after_the_person_ordered(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon("BUYR2345")]
		with patch.object(automations, "deliver", side_effect=RuntimeError("the mail queue is down")):
			welcome.due()
		make_order(email)   # ordered before the retry
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})
		self.assertIn("BUYR2345", mails(email)[0])
		self.assertEqual(self.site.posts, [email])

	def test_three_unanswered_questions_in_a_row_end_the_runs_asking(self):
		answered, *rest = [address("wl") for _ in range(5)]
		for email in (answered, *rest):
			subscribe(email)
		self.site.coupons = [coupon("FRST2345"), *[RuntimeError("timeout")] * 3]
		self.assertEqual(welcome.due(), {automations.QUEUED: 1, "coupon_pending": 4})
		self.assertEqual(self.site.posts, [answered, *rest[:3]], "the fifth is not asked this run")
		self.assertIn("FRST2345", mails(answered)[0])
		self.site.coupons = [coupon() for _ in rest]
		self.assertEqual(welcome.due(), {automations.QUEUED: 4})

	def test_no_answer_from_the_website_sends_nothing_and_takes_no_key(self):
		email = address("wl")
		subscribe(email)
		errors = frappe.db.count("Error Log")
		for failure in (RuntimeError("timeout"), {"code": None, "reason": "failed"}, {"code": None, "reason": "new"}, "x"):
			self.site.coupons = [failure]
			self.assertEqual(welcome.due(), {"coupon_pending": 1})
		self.assertEqual(queue_rows(email), [])
		self.assertIsNone(self.kept(email))
		self.assertEqual(kinds(email), [SUBSCRIBED])
		self.assertEqual(frappe.db.count("Error Log"), errors, "an unanswered website is not an error each run")
		self.site.coupons = [coupon("LATE2345")]
		welcome.due()
		self.assertIn("LATE2345", mails(email)[0])

	def test_a_reason_for_no_coupon_sends_the_welcome_without_one_and_is_kept(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [{"code": None, "reason": "already_issued"}]
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})
		self.assertNotIn("your first order", mails(email)[0])
		self.assertEqual(self.kept(email).reason, "already_issued")

	def test_a_mail_that_failed_is_sent_later_with_the_kept_code_without_asking_again(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon("KEEP2345")]
		with patch.object(automations, "deliver", side_effect=RuntimeError("the mail queue is down")):
			self.assertEqual(welcome.due(), {"error": 1})
		self.assertEqual((queue_rows(email), self.kept(email).code), ([], "KEEP2345"))
		self.site.coupons = [{"code": None, "reason": "already_issued"}]   # what asking again would answer
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})
		self.assertIn("KEEP2345", mails(email)[0])
		self.assertEqual(self.site.posts, [email])

	def test_a_kept_code_that_expired_meanwhile_is_left_out(self):
		email = address("wl")
		subscribe(email)
		self.site.coupons = [coupon("DEAD2345")]
		with patch.object(automations, "deliver", side_effect=RuntimeError("down")):
			welcome.due()
		frappe.db.set_value(welcome.COUPON, email, "expires_at", now_datetime() - timedelta(minutes=1))
		welcome.due()
		self.assertNotIn("DEAD2345", mails(email)[0])

	def test_held_while_bounces_are_not_connected_asks_nothing_and_writes_nothing(self):
		email = address("wl")
		subscribe(email)
		self.set_single(SETTINGS, "sns_confirmed_topic", None)
		self.assertEqual(welcome.due(), {})
		self.assertEqual((self.site.posts, kinds(email)), ([], [SUBSCRIBED]))
		self.set_single(SETTINGS, "sns_confirmed_topic", TOPIC)
		self.site.coupons = [coupon()]
		self.assertEqual(welcome.due(), {automations.QUEUED: 1})

	def test_marketing_switched_off_does_nothing_and_logs_nothing(self):
		email = address("wl")
		subscribe(email)
		self.set_single(SETTINGS, "enabled", 0)
		errors = frappe.db.count("Error Log")
		self.assertEqual(welcome.due(), {})
		self.assertEqual((self.site.posts, frappe.db.count("Error Log")), ([], errors))

	def test_off_by_default_does_nothing(self):
		self.set_mode(welcome.KEY, automations.OFF)
		email = address("wl")
		subscribe(email)
		self.assertEqual(welcome.due(), {})
		self.assertEqual((queue_rows(email), self.site.posts), ([], []))


class WelcomeDryRun(_Welcome):

	def test_a_dry_run_records_would_send_and_makes_no_code(self):
		self.set_mode(welcome.KEY, automations.DRY_RUN)
		email = address("wl")
		subscribe(email)
		self.assertEqual(welcome.due(), {automations.WOULD: 1})
		self.assertEqual(welcome.due(), {})
		self.assertEqual((queue_rows(email), self.site.posts), ([], []))
		self.assertIsNone(self.kept(email))
		self.set_mode(welcome.KEY, automations.LIVE, since=None)   # since moves to now: that form is from before
		self.assertEqual(welcome.due(), {})
