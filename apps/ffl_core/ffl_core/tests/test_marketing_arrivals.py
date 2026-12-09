"""New arrivals (ffl_core.marketing.arrivals): what the website's ``product.listed`` puts on the list and
what it does not, which listings count after the email is switched, clearing, and the website's cards
taken whole or not at all. Real rows and events; the website's route is the stand-in of
``marketing_arrivals_support``."""
from __future__ import annotations

import json
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import SETTINGS, arrivals, automations, events
from ffl_core.marketing.arrivals import CLEARED, DROPPED, LISTABLE, SENT, WAITING
from ffl_core.tests.marketing_arrivals_support import (SHOP, ArrivalsTestCase, listing, product_id, set_mode,
	status_of_arrival, waiting_ids)

HOUR = timedelta(hours=1)
# ``product.listed`` exactly as the website's bridge sends it (its own tests assert this shape).
WEBSITE_LISTED = """
{"id":"3d1f2a77-9b0e-4c56-8d21-5a7e9c0b1f42","type":"product.listed","occurred_at":"%s",
 "data":{"product_id":%d,"sku":"EX-100::SN1"}}
"""


def _row(pid: int):
	return frappe.db.get_value(arrivals.ARRIVAL, str(pid), "*", as_dict=True)


class TestListed(ArrivalsTestCase):

	def test_the_event_as_the_website_sends_it(self):
		pid = product_id()
		event = json.loads(WEBSITE_LISTED % ((now_datetime() - HOUR).strftime("%Y-%m-%dT%H:%M:%S"), pid))
		self.assertEqual(events.receive([event]), {"accepted": [event["id"]], "rejected": []})
		row = _row(pid)
		self.assertEqual((row.status, row.sku, row.event_id), (WAITING, "EX-100::SN1", f"web:{event['id']}"))
		self.assertEqual(waiting_ids(), [pid])

	def test_the_sku_may_be_missing_and_the_product_id_may_not(self):
		pid = product_id()
		bad = [listing(pid), listing(pid), listing(pid), listing(pid)]
		bad[0]["data"] = {"sku": "EX-1"}
		bad[1]["data"]["product_id"] = str(pid)
		bad[2]["data"]["product_id"] = 0
		bad[3]["data"]["product_id"] = True
		good = listing(pid)
		out = events.receive([*bad, good])
		self.assertEqual(out["accepted"], [good["id"]])
		self.assertEqual({row["reason"] for row in out["rejected"]}, {events.INVALID_DATA})
		self.assertEqual(len(out["rejected"]), 4)
		self.assertIsNone(_row(pid).sku)

	def test_the_same_event_again_changes_nothing(self):
		pid = product_id()
		event = listing(pid)
		for _ in range(3):
			self.assertEqual(events.receive([event])["accepted"], [event["id"]])
		self.assertEqual(frappe.db.count(arrivals.ARRIVAL, {"web_product_id": str(pid)}), 1)

	def test_listed_again_while_waiting_it_keeps_its_place(self):
		first, second = product_id(), product_id()
		start = now_datetime() - 5 * HOUR
		events.receive([listing(first, at=start), listing(second, at=start + HOUR), listing(first, at=start + 2 * HOUR)])
		self.assertEqual(waiting_ids(), [first, second])
		self.assertEqual(_row(first).listed_at, start.replace(microsecond=0))

	def test_an_event_that_arrives_again_after_the_product_was_announced_does_not_bring_it_back(self):
		pid = product_id()
		start = now_datetime() - 5 * HOUR
		event, again_while_waiting = listing(pid, at=start), listing(pid, at=start + HOUR)
		events.receive([event, again_while_waiting])
		arrivals.close([str(pid)], SENT, None)
		older = listing(pid, at=start - HOUR)
		self.assertEqual(len(events.receive([event, again_while_waiting, older])["accepted"]), 3)
		self.assertEqual(status_of_arrival(pid), SENT)
		self.assertEqual(waiting_ids(), [])

	def test_a_product_listed_again_after_it_was_announced_waits_again(self):
		pid = product_id()
		start = now_datetime() - 5 * HOUR
		events.receive([listing(pid, at=start)])
		for status in (SENT, DROPPED, CLEARED):
			arrivals.close([str(pid)], status, None)
			start += HOUR
			events.receive([listing(pid, at=start)])
			row = _row(pid)
			self.assertEqual((row.status, row.listed_at, row.closed_at), (WAITING, start.replace(microsecond=0), None), status)

	def test_marketing_off_refuses_the_event_so_the_website_sends_it_again(self):
		self.set_single(SETTINGS, "enabled", 0)
		with self.assertRaises(frappe.ValidationError):
			events.receive([listing(product_id())])


class TestWhatCounts(ArrivalsTestCase):

	def test_nothing_counts_while_the_email_is_off_or_has_no_row(self):
		pid = product_id()
		events.receive([listing(pid)])
		for mode in (automations.OFF, None):
			frappe.db.delete(automations.ROW, {"parent": SETTINGS, "key": arrivals.KEY})
			if mode:
				set_mode(mode)
			self.assertEqual(waiting_ids(), [], mode)
		set_mode(automations.DRY_RUN)
		self.assertEqual(waiting_ids(), [pid])

	def test_nothing_counts_while_marketing_is_off(self):
		pid = product_id()
		events.receive([listing(pid)])
		self.assertEqual(waiting_ids(), [pid])
		self.set_single(SETTINGS, "enabled", 0)
		self.assertEqual(waiting_ids(), [])

	def test_what_was_listed_before_the_switch_never_counts(self):
		switched = now_datetime() - 2 * HOUR
		before, during_off, after = product_id(), product_id(), product_id()
		set_mode(automations.OFF, since=switched - 10 * HOUR)
		events.receive([listing(before, at=switched - 5 * HOUR), listing(during_off, at=switched - HOUR)])
		set_mode(automations.LIVE, since=switched)
		events.receive([listing(after, at=switched + HOUR)])
		self.assertEqual(waiting_ids(), [after])

	def test_what_was_listed_during_a_dry_run_does_not_count_once_live(self):
		dry, live = now_datetime() - 6 * HOUR, now_datetime() - 2 * HOUR
		in_dry_run, in_live = product_id(), product_id()
		set_mode(automations.DRY_RUN, since=dry)
		events.receive([listing(in_dry_run, at=dry + HOUR)])
		self.assertEqual(waiting_ids(), [in_dry_run])
		set_mode(automations.LIVE, since=live)
		events.receive([listing(in_live, at=live + HOUR)])
		self.assertEqual(waiting_ids(), [in_live])

	def test_an_event_delivered_late_counts_by_when_the_product_was_listed(self):
		switched = now_datetime() - 2 * HOUR
		set_mode(automations.LIVE, since=switched)
		late = product_id()
		events.receive([listing(late, at=switched - timedelta(seconds=1))])   # delivered now, listed before
		self.assertEqual(status_of_arrival(late), WAITING)
		self.assertEqual(waiting_ids(), [])

	def test_a_product_from_before_the_switch_that_is_listed_again_after_it_counts(self):
		switched = now_datetime() - 2 * HOUR
		pid = product_id()
		events.receive([listing(pid, at=switched - HOUR)])
		set_mode(automations.LIVE, since=switched)
		self.assertEqual(waiting_ids(), [])
		events.receive([listing(pid, at=switched + HOUR)])
		self.assertEqual(waiting_ids(), [pid])


class TestClear(ArrivalsTestCase):

	def test_clearing_takes_everything_that_counts_off_the_list(self):
		switched = now_datetime() - 2 * HOUR
		before, one, two = product_id(), product_id(), product_id()
		events.receive([listing(before, at=switched - HOUR)])
		set_mode(automations.LIVE, since=switched)
		events.receive([listing(one, at=switched + HOUR), listing(two, at=switched + HOUR)])
		self.assertEqual(arrivals.clear(), 2)
		self.assertEqual([status_of_arrival(pid) for pid in (before, one, two)], [WAITING, CLEARED, CLEARED])
		self.assertEqual(waiting_ids(), [])
		self.assertEqual(arrivals.clear(), 0)
		events.receive([listing(one, at=now_datetime())])
		self.assertEqual(waiting_ids(), [one])


class TestCards(ArrivalsTestCase):

	def test_an_answer_has_every_card_asked_for(self):
		gun = self.site.product(name="Example Carbine", price=1295.0, hubs=(("example-model", "Example Model"),), sku="EX-1")
		hidden = self.site.product(name="Example Pistol", price=450.0, price_label="Add to cart to see price")
		no_price = self.site.product(price=None)
		sold = self.site.product(state="out_of_stock")
		gone = product_id()
		answer = arrivals.fetch_cards([gun, hidden, no_price, sold, gone, gun])
		self.assertEqual(answer["shop_url"], f"{SHOP}/shop/")
		self.assertEqual(answer["cards"][gun], {"id": gun, "state": LISTABLE, "name": "Example Carbine",
			"url": f"{SHOP}/product/p{gun}/", "image": f"{SHOP}/wp-content/uploads/p{gun}.jpg", "price_label": "$1,295.00",
			"sort_price": 1295.0, "sku": "EX-1", "hubs": [{"slug": "example-model", "label": "Example Model"}]})
		self.assertEqual(answer["cards"][hidden]["price_label"], "Add to cart to see price")
		self.assertEqual((answer["cards"][no_price]["price_label"], answer["cards"][no_price]["sort_price"]), ("Call for price", None))
		self.assertEqual(answer["cards"][sold], {"id": sold, "state": "out_of_stock"})
		self.assertEqual(answer["cards"][gone], {"id": gone, "state": "missing"})
		self.assertEqual(self.site.calls, [{"path": "digest-cards", "namespace": "ffl-core/v1",
			"ids": ",".join(str(pid) for pid in (gun, hidden, no_price, sold, gone))}])

	def test_more_than_fifty_products_are_asked_about_fifty_at_a_time(self):
		ids = [self.site.product() for _ in range(arrivals.MAX_IDS + 3)]
		answer = arrivals.fetch_cards(ids)
		self.assertEqual(sorted(answer["cards"]), sorted(ids))
		self.assertEqual([len(call["ids"].split(",")) for call in self.site.calls], [arrivals.MAX_IDS, 3])

	def test_a_website_that_does_not_answer_is_an_error_whatever_the_reason(self):
		from ffl_woo_sync.woocommerce.client import WooCommerceConfigError, WooCommerceError

		pid = self.site.product()
		for failure in (None, WooCommerceError("GET digest-cards → 503: unavailable", status_code=503),
				WooCommerceError("GET digest-cards → 400: {\"code\":\"too_many_ids\"}", status_code=400),
				WooCommerceConfigError("WooCommerce Settings: Store URL is empty."), TimeoutError("timed out")):
			with self.website_down(failure):
				with self.assertRaises(arrivals.WebsiteError, msg=repr(failure)):
					arrivals.fetch_cards([pid])

	def test_part_of_an_answer_is_no_answer(self):
		one, two = self.site.product(), self.site.product()

		def without(key):
			def tamper(answer):
				del answer["cards"][0][key]
				return answer
			return tamper

		def emptied(key, value=""):
			def tamper(answer):
				answer["cards"][0][key] = value
				return answer
			return tamper

		tampers = {
			"a card left out": lambda answer: {**answer, "cards": answer["cards"][:1]},
			"a card twice": lambda answer: {**answer, "cards": [answer["cards"][0], answer["cards"][0]]},
			"a card nobody asked for": lambda answer: {**answer, "cards": [answer["cards"][0], {"id": 1, "state": "missing"}]},
			"no cards": lambda answer: {"shop_url": answer["shop_url"]},
			"not an object": lambda answer: "<html>Maintenance</html>",
			"nothing": lambda answer: None,
			"no shop address": lambda answer: {**answer, "shop_url": ""},
			"an unknown state": emptied("state", "soon"),
			"an id as text": emptied("id", str(one)),
			"no name": without("name"), "an empty name": emptied("name"),
			"no page": without("url"), "a page that is not a web address": emptied("url", "javascript:alert(1)"),
			"no picture": emptied("image"), "no price label": emptied("price_label"),
			"a price that is not a number": emptied("sort_price", "1,295.00"), "no price key": without("sort_price"),
			"no models key": without("hubs"), "a model that is not a slug": emptied("hubs", [{"slug": "Example Model", "label": "x"}]),
		}
		for what, tamper in tampers.items():
			self.site.tamper = tamper
			with self.assertRaises(arrivals.WebsiteError, msg=what):
				arrivals.fetch_cards([one, two])
		self.site.tamper = None
		self.assertEqual(sorted(arrivals.fetch_cards([one, two])["cards"]), [one, two])

	def test_a_coupon_comes_with_the_cards_or_is_refused_by_its_code(self):
		one, two = self.site.product(), self.site.product()
		self.site.coupon("WINTER20", label="$20 off", minimum="100.00", expires_at="2027-01-01T08:00:00+00:00", excluded=(two,))
		self.site.coupon("OLD", expired=True)
		self.assertEqual(arrivals.fetch_cards([one, two], " winter20 ")["coupon"], {"code": "WINTER20", "label": "$20 off",
			"minimum": "100.00", "expires_at": "2027-01-01T08:00:00+00:00", "excluded_ids": [two]})
		self.assertIsNone(arrivals.fetch_cards([one, two])["coupon"])
		for code, reason in (("NOPE", "coupon_not_found"), ("OLD", "coupon_expired")):
			with self.assertRaises(arrivals.CouponError) as refused:
				arrivals.fetch_cards([one], code)
			self.assertEqual(refused.exception.code, reason)
		self.site.tamper = lambda answer: {**answer, "coupon": None}
		with self.assertRaises(arrivals.WebsiteError):
			arrivals.fetch_cards([one], "WINTER20")

	def test_cheapest_first_and_no_price_last(self):
		cards = [{"id": 3, "sort_price": None}, {"id": 2, "sort_price": 500.0}, {"id": 1, "sort_price": 500.0},
			{"id": 4, "sort_price": 0.0}, {"id": 5, "sort_price": 90.0}]
		self.assertEqual([card["id"] for card in arrivals.by_price(cards)], [4, 5, 1, 2, 3])


class TestCheck(ArrivalsTestCase):

	def test_the_answer_is_kept_on_the_rows(self):
		gun = self.list_product(name="Example Carbine", price=1295.0, hubs=(("example-model", "Example Model"),))
		no_price = self.list_product(price=None)
		arrivals.check()
		by_id = {int(row.web_product_id): arrivals.card_of(row) for row in arrivals.waiting()}
		self.assertEqual(by_id[gun], {**self.site.card(gun), "sku": ""})
		self.assertEqual((by_id[no_price]["sort_price"], by_id[no_price]["price_label"]), (None, "Call for price"))

	def test_a_product_that_was_sold_keeps_the_name_and_price_it_was_last_seen_with(self):
		gun = self.list_product(name="Example Carbine", price=1295.0)
		arrivals.check()
		self.site.product(gun, state="out_of_stock")
		arrivals.check()
		row = arrivals.waiting()[0]
		self.assertEqual((row.state, row.title, row.price_label), ("out_of_stock", "Example Carbine", "$1,295.00"))

	def test_while_the_website_does_not_answer_the_last_answer_stays(self):
		gun = self.list_product(name="Example Carbine")
		arrivals.check()
		checked = arrivals.waiting()[0].checked_at
		self.site.product(gun, name="Changed meanwhile")
		with self.website_down():
			with self.assertRaises(arrivals.WebsiteError):
				arrivals.check()
		row = arrivals.waiting()[0]
		self.assertEqual((row.title, row.checked_at, row.state), ("Example Carbine", checked, LISTABLE))
