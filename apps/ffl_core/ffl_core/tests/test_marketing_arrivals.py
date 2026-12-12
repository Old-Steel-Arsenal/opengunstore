"""Featured products (ffl_core.marketing.arrivals): what the website's ``product.listed`` records, the
website's products a campaign can feature (search, pages), what is kept of its answers, and its cards
taken whole or not at all. Real rows and events; the website's route is the stand-in of
``marketing_arrivals_support``."""
from __future__ import annotations

import json
from datetime import timedelta

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import SETTINGS, arrivals, events
from ffl_core.marketing.arrivals import LISTABLE, SENT, WAITING
from ffl_core.tests.marketing_arrivals_support import SHOP, ArrivalsTestCase, listing, product_id, status_of_arrival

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

	def test_a_newer_listing_moves_when_it_was_listed_and_an_older_one_or_the_same_again_does_not(self):
		pid = product_id()
		start = now_datetime() - 5 * HOUR
		event = listing(pid, at=start)
		events.receive([event, listing(pid, at=start - HOUR)])
		self.assertEqual(_row(pid).listed_at, start.replace(microsecond=0))
		events.receive([listing(pid, at=start + HOUR), event])
		self.assertEqual(_row(pid).listed_at, (start + HOUR).replace(microsecond=0))

	def test_a_listing_does_not_change_whether_it_was_featured(self):
		pid = product_id()
		start = now_datetime() - 5 * HOUR
		events.receive([listing(pid, at=start)])
		arrivals.close([pid], "a-campaign")
		events.receive([listing(pid, at=start + HOUR)])
		row = _row(pid)
		self.assertEqual((row.status, row.campaign, row.listed_at), (SENT, "a-campaign", (start + HOUR).replace(microsecond=0)))
		self.assertEqual(status_of_arrival(pid), SENT)

	def test_marketing_off_refuses_the_event_so_the_website_sends_it_again(self):
		self.set_single(SETTINGS, "enabled", 0)
		with self.assertRaises(frappe.ValidationError):
			events.receive([listing(product_id())])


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


class TestBrowse(ArrivalsTestCase):

	def test_newest_first_only_what_can_be_featured_a_page_at_a_time(self):
		ids = [self.list_product(price=100.0 + n) for n in range(30)]
		for state in ("out_of_stock", "unpublished", "dropship"):
			self.list_product(state=state)
		first = arrivals.browse()
		self.assertEqual(([card["id"] for card in first["cards"]], first["more"]), (ids[::-1][:24], True))
		second = arrivals.browse(page=2)
		self.assertEqual(([card["id"] for card in second["cards"]], second["more"]), (ids[::-1][24:], False))
		self.assertEqual(first["cards"][0], self.site.card(ids[-1]))

	def test_drop_ship_listings_only_when_asked(self):
		shop = self.list_product()
		dropship = self.list_product(state="dropship")
		self.assertEqual([card["id"] for card in arrivals.browse()["cards"]], [shop])
		self.assertEqual([card["id"] for card in arrivals.browse(dropship=True)["cards"]], [dropship, shop])
		self.assertEqual([call.get("dropship") for call in self.site.calls[-2:]], [1, 1])   # the search, then the cards
		self.assertEqual(arrivals.fetch_cards([dropship])["cards"][dropship]["state"], "dropship")

	def test_a_search_by_name_or_sku(self):
		carbine = self.list_product(name="Example Carbine", sku="EX-CAR::1")
		self.list_product(name="Example Pistol", sku="EX-PIS::2")
		self.assertEqual([card["id"] for card in arrivals.browse("carbine")["cards"]], [carbine])
		self.assertEqual([card["id"] for card in arrivals.browse("ex-car")["cards"]], [carbine])
		self.assertEqual(arrivals.browse("nothing like it"), {"cards": [], "more": False, "coupon": None})
		self.assertEqual(self.site.calls[-1]["q"], "nothing like it")

	def test_a_product_the_cards_route_cannot_show_is_left_out(self):
		shown, sold = self.list_product(), self.list_product()
		self.site.tamper = lambda answer: {**answer, "ids": [sold, shown]} if "ids" in answer else answer
		self.site.product(sold, state="out_of_stock")   # sold between the search and the cards
		self.assertEqual([card["id"] for card in arrivals.browse()["cards"]], [shown])

	def test_a_search_answer_that_is_not_whole_is_no_answer(self):
		self.list_product()
		for bad in ({"ids": ["1"], "more": False}, {"ids": [0], "more": False}, {"ids": [], "more": "no"}, {"more": False}, []):
			self.site.tamper = lambda answer, bad=bad: bad if "ids" in answer else answer
			with self.assertRaises(arrivals.WebsiteError):
				arrivals.browse()

	def test_a_website_without_the_search_route_says_so(self):
		from ffl_woo_sync.woocommerce.client import WooCommerceError

		with self.website_down(WooCommerceError("GET digest-search → 404: rest_no_route", status_code=404)):
			with self.assertRaises(arrivals.WebsiteError) as caught:
				arrivals.browse()
		self.assertEqual(caught.exception.status, 404)

	def test_a_coupon_comes_with_the_page(self):
		one, two = self.list_product(), self.list_product()
		self.site.coupon("WINTER20", excluded=(one,))
		self.assertEqual(arrivals.browse(coupon="winter20")["coupon"]["excluded_ids"], [one])
		with self.assertRaises(arrivals.CouponError):
			arrivals.browse(coupon="nope")


class TestRemember(ArrivalsTestCase):

	def test_what_the_website_showed_is_kept_and_named_by(self):
		gun = self.list_product(name="Example Carbine", price=1295.0, hubs=(("example-model", "Example Model"),))
		no_price = self.list_product(price=None)
		arrivals.browse()
		by_id = {card["id"]: card for card in arrivals.on_file([gun, no_price, product_id()])}
		self.assertEqual(list(by_id), [gun, no_price])
		self.assertEqual(by_id[gun], {**self.site.card(gun), "sku": ""})
		self.assertEqual((by_id[no_price]["sort_price"], by_id[no_price]["price_label"]), (None, "Call for price"))
		self.assertEqual(_row(gun).status, WAITING)

	def test_a_product_never_reported_as_listed_gets_a_row_and_a_listed_one_keeps_its_listing(self):
		start = now_datetime() - 5 * HOUR
		listed = self.list_product(at=start, sku="EX-1")
		unlisted = self.site.product(name="Example Shotgun")
		arrivals.browse()
		self.assertEqual((_row(listed).listed_at, _row(listed).sku, _row(listed).title), (start.replace(microsecond=0), "EX-1", f"Example Rifle {listed}"))
		self.assertEqual((_row(unlisted).title, _row(unlisted).state), ("Example Shotgun", LISTABLE))

	def test_a_product_that_was_sold_keeps_the_name_and_price_it_was_last_seen_with(self):
		gun = self.list_product(name="Example Carbine", price=1295.0)
		arrivals.browse()
		self.site.product(gun, state="out_of_stock", name="Changed")
		arrivals.browse()
		self.assertEqual(arrivals.on_file([gun])[0]["name"], "Example Carbine")

	def test_featured_says_when_and_by_which_campaign_last(self):
		one, two = self.list_product(), self.list_product()
		arrivals.browse()
		self.assertEqual(arrivals.featured([one, two]), {})
		arrivals.close([one], "first")
		arrivals.close([one], "second")
		last = arrivals.featured([one, two])
		self.assertEqual((list(last), last[one]["campaign"]), ([one], "second"))
		self.assertIsNotNone(last[one]["at"])
