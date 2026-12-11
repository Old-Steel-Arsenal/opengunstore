"""Purchases credited to the marketing mail they came from (``marketing.attribution``), and what the
campaign page and the automatic emails table add up (``campaigns.stats``, ``automations.summary``).

Site tests: real contacts and events, real Woo Online Orders, real submitted counter sales (the register
stand-in of test_sales_summary).
"""
from __future__ import annotations

from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import EVENT, attribution, automations, campaigns, welcome
from ffl_core.marketing.contacts import CLICKED, OPENED, PURCHASED, SENT, SUBSCRIBED, log_event
from ffl_core.tests.marketing_campaign_support import make_campaign
from ffl_core.tests.marketing_mail_support import contact
from ffl_core.tests.test_marketing_automations import _Automations, make_order
from ffl_core.tests.test_sales_summary import SummaryFixtures

ORDER = "Woo Online Order"


def event(email: str, kind: str, *, mail: str, campaign: str, days_ago: float = 0) -> None:
	log_event(email, kind, mail=mail, campaign=campaign, occurred_at=now_datetime() - timedelta(days=days_ago))


def credited(email: str) -> list[dict]:
	return frappe.get_all(EVENT, filters={"contact": email, "kind": PURCHASED}, fields=["mail", "campaign", "detail"])


def paid_order(email: str, total: float = 250.0, **utm) -> str:
	"""A web order paid just now (``placed_at``, as the webhook stamps it)."""
	name = make_order(email, total=total)
	frappe.db.set_value(ORDER, name, {"placed_at": now_datetime(), **utm}, update_modified=False)
	return name


class WebOrders(_Automations):

	def test_a_click_in_the_window_credits_the_mail_once(self):
		email = contact(SUBSCRIBED)
		event(email, SENT, mail="spring", campaign="spring", days_ago=3)
		event(email, CLICKED, mail="spring", campaign="spring", days_ago=2)
		paid_order(email, 250)
		attribution.due()
		attribution.due()
		(row,) = credited(email)
		self.assertEqual((row.mail, row.campaign), ("spring", "spring"))
		self.assertEqual(frappe.parse_json(row.detail)["amount"], 250)
		self.assertEqual(campaigns.stats("spring")["orders"], 1)
		self.assertEqual(campaigns.stats("spring")["revenue"], 250)

	def test_an_old_click_an_open_or_an_unpaid_order_credits_nothing(self):
		old, opened, unpaid = contact(SUBSCRIBED), contact(SUBSCRIBED), contact(SUBSCRIBED)
		event(old, CLICKED, mail="x", campaign="x", days_ago=6)
		event(opened, OPENED, mail="x", campaign="x", days_ago=1)
		event(unpaid, CLICKED, mail="x", campaign="x", days_ago=1)
		paid_order(old)
		paid_order(opened)
		make_order(unpaid, status="pending")
		attribution.due()
		self.assertEqual([credited(e) for e in (old, opened, unpaid)], [[], [], []])

	def test_the_visits_utm_credits_an_automatic_email_without_a_click(self):
		email = contact(SUBSCRIBED)
		event(email, SENT, mail=welcome.KEY, campaign="welcome", days_ago=10)
		event(email, CLICKED, mail="other", campaign="other", days_ago=1)   # the utm wins over the click
		paid_order(email, 80, utm_source=automations.UTM_SOURCE, utm_campaign=welcome.KEY)
		attribution.due()
		(row,) = credited(email)
		self.assertEqual((row.mail, row.campaign), (welcome.KEY, "welcome"))
		summary = next(a for a in automations.summary() if a["key"] == welcome.KEY)
		self.assertEqual((summary["orders"], summary["revenue"]), (1, 80))

	def test_the_visits_utm_credits_a_campaign_by_its_utm_campaign(self):
		doc = make_campaign(utm_campaign="black-friday-2026")
		email = contact(SUBSCRIBED)
		event(email, SENT, mail=doc.template, campaign=doc.name, days_ago=1)
		paid_order(email, 120, utm_source=campaigns.UTM_SOURCE, utm_campaign="black-friday-2026")
		attribution.due()
		(row,) = credited(email)
		self.assertEqual(row.campaign, doc.name)

	def test_a_utm_of_a_mail_the_buyer_was_never_sent_is_not_credited(self):
		email = contact(SUBSCRIBED)
		paid_order(email, utm_source=automations.UTM_SOURCE, utm_campaign=welcome.KEY)
		attribution.due()
		self.assertEqual(credited(email), [])

	def test_nothing_is_credited_while_marketing_is_off(self):
		email = contact(SUBSCRIBED)
		event(email, CLICKED, mail="spring", campaign="spring", days_ago=1)
		paid_order(email)
		self.set_single("Marketing Settings", "enabled", 0)
		self.assertEqual(attribution.due(), {})
		self.assertEqual(credited(email), [])

	def test_a_utm_that_is_not_ours_falls_back_to_the_click(self):
		email = contact(SUBSCRIBED)
		event(email, CLICKED, mail="spring", campaign="spring", days_ago=1)
		paid_order(email, utm_source="google", utm_campaign="brand")
		attribution.due()
		self.assertEqual(credited(email)[0].campaign, "spring")

	def test_the_table_counts_opens_and_people_who_clicked(self):
		email = contact(SUBSCRIBED)
		event(email, SENT, mail=welcome.KEY, campaign="welcome")
		event(email, OPENED, mail=welcome.KEY, campaign="welcome")
		event(email, CLICKED, mail=welcome.KEY, campaign="welcome")
		event(email, CLICKED, mail=welcome.KEY, campaign="welcome")   # a second link
		summary = next(a for a in automations.summary() if a["key"] == welcome.KEY)
		self.assertEqual((summary["sent"], summary["opened"], summary["clicks"]), (1, 1, 2))


class CounterSales(_Automations, SummaryFixtures):

	def test_a_counter_sale_after_a_click_is_credited(self):
		email = contact(SUBSCRIBED)
		frappe.db.set_value("Marketing Contact", email, "customer", "_Test CD Customer")
		event(email, CLICKED, mail="spring", campaign="spring", days_ago=1)
		inv = self._paid_sale([("_TEST-SS-ACCESSORY", 10)])
		attribution.due()
		(row,) = credited(email)
		self.assertEqual(row.campaign, "spring")
		self.assertEqual(frappe.parse_json(row.detail)["purchase"], f"s:{inv.name}")


class TheOrdersUtm(_Automations):

	def test_woocommerce_order_attribution_fills_the_utm_and_the_paid_date_once(self):
		from ffl_woo_sync.woocommerce.webhook import _apply_attribution

		order = frappe.new_doc(ORDER)
		meta = [{"key": "_wc_order_attribution_utm_source", "value": "automation"},
			{"key": "_wc_order_attribution_utm_campaign", "value": "welcome"}, {"key": "_other", "value": "x"}]
		body = {"meta_data": meta, "date_paid_gmt": "2026-11-01T15:00:00"}
		order.woo_status = "pending"
		self.assertTrue(_apply_attribution(order, body))
		self.assertEqual((order.utm_source, order.utm_campaign, order.placed_at), ("automation", "welcome", None))
		order.woo_status = "processing"
		self.assertTrue(_apply_attribution(order, body))
		placed = order.placed_at
		self.assertEqual(placed.date().isoformat(), "2026-11-01")   # the real paid date, not now
		self.assertFalse(_apply_attribution(order, {"meta_data": [{"key": "_wc_order_attribution_utm_campaign",
			"value": "other"}], "date_paid_gmt": "2026-12-01T00:00:00"}))
		self.assertEqual((order.utm_campaign, order.placed_at), ("welcome", placed))
