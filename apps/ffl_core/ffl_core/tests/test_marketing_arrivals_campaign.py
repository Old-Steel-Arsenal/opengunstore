"""The new-arrivals email (ffl_core.marketing.arrivals_campaign): the draft made from New arrivals, what
keeps it from being sent, what it mails to whom, and what leaves the list when it goes. Real campaigns,
contacts, queue rows and the real mailer; only the website's cards route is a stand-in
(``marketing_arrivals_support.Website``)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import add_to_date, now_datetime

from ffl_core.marketing import SETTINGS, arrivals, arrivals_campaign, automations, campaigns, events
from ffl_core.marketing.arrivals import CLEARED, DROPPED, SENT
from ffl_core.marketing.campaigns import DRAFT, SENDING
from ffl_core.marketing.contacts import BOUNCED, COMPLAINED, NOT_SUBSCRIBED, UNSUBSCRIBED
from ffl_core.tests.marketing_arrivals_support import (SHOP, ArrivalsTestCase, listing, set_mode,
	status_of_arrival, subject_of, subscribers, waiting_ids)
from ffl_core.tests.marketing_campaign_support import confirm_and_send, status_of_campaign
from ffl_core.tests.marketing_mail_support import html_of, queue_rows
from ffl_core.tests.marketing_support import events_of

CAMPAIGN = "Marketing Campaign"
HOUR = timedelta(hours=1)


def _doc(name: str):
	return frappe.get_doc(CAMPAIGN, name)


def _preview(doc) -> dict:
	return campaigns.preview(_doc(doc.name))


def _values(doc) -> dict:
	return frappe.parse_json(_doc(doc.name).variables)


class _Arrivals(ArrivalsTestCase):

	def refused(self, fn, *args, **kwargs) -> str:
		"""*fn* refused, with nothing it wrote left behind (as the failed request rolls back); the reason."""
		frappe.db.savepoint("a_request")
		with self.assertRaises(frappe.ValidationError) as caught:
			fn(*args, **kwargs)
		frappe.db.rollback(save_point="a_request")
		frappe.clear_messages()
		return str(caught.exception)

	def send_refused(self, doc) -> str:
		"""A send of *doc* with its current code, refused; the reason."""
		code = _preview(doc)["confirm"]
		return self.refused(campaigns.send, doc.name, code)

	def assert_nothing_sent(self, doc, emails, waiting: list[int]):
		self.assertEqual(status_of_campaign(doc.name), DRAFT)
		self.assertEqual([queue_rows(email) for email in emails], [[] for _ in emails])
		self.assertEqual(waiting_ids(), waiting)


class TestDraft(_Arrivals):

	def test_a_draft_shows_the_picked_products_cheapest_first_as_the_website_has_them(self):
		dear = self.list_product(name="Example Carbine", price=1295.0)
		cheap = self.list_product(name="Example Pistol", price=450.0)
		hidden = self.list_product(name="Example Revolver", price=700.0, price_label="Add to cart to see price")
		doc = arrivals_campaign.draft([dear, cheap, hidden])
		values = _values(doc)
		today = now_datetime()
		self.assertEqual((doc.status, doc.template, doc.include_tags, doc.content, doc.direct_links, doc.utm_campaign),
			(DRAFT, "new-arrivals", "new-arrivals", "new-arrivals", 1, f"new-arrivals-{today:%Y%m%d}"))
		self.assertTrue(doc.name.startswith(f"new-arrivals-{today:%Y-%m-%d}"))
		self.assertEqual([(card["id"], card["name"], card["price"]) for card in values["cards"]],
			[(cheap, "Example Pistol", "$450.00"), (hidden, "Example Revolver", "Add to cart to see price"),
			 (dear, "Example Carbine", "$1,295.00")])
		self.assertEqual(values["cards"][0]["url"], f"{SHOP}/product/p{cheap}/?utm_content={cheap}&utm_term=tile01")
		self.assertEqual(values["cards"][2]["url"], f"{SHOP}/product/p{dear}/?utm_content={dear}&utm_term=tile03")
		self.assertEqual((values["total"], values["more"], values["counted"]), (3, 0, [dear, cheap, hidden]))
		self.assertEqual(values["shop_url"], f"{SHOP}/shop/?orderby=date&utm_content=cta-shop-new-arrivals")
		self.assertIsNone(values["coupon"])
		self.assertEqual(waiting_ids(), [dear, cheap, hidden])   # making a draft takes nothing off the list

	def test_staff_name_the_campaign_or_it_is_named_by_the_day(self):
		pid = self.list_product()
		today = now_datetime()
		self.assertEqual(arrivals_campaign.draft([pid]).title, f"Featured products {today:%b} {today.day}")
		self.assertEqual(arrivals_campaign.draft([pid], title="  Holiday picks  ").title, "Holiday picks")

	def test_a_second_draft_on_the_same_day_gets_its_own_key(self):
		pid = self.list_product()
		first, second = arrivals_campaign.draft([pid]), arrivals_campaign.draft([pid])
		self.assertEqual(second.name, f"{first.name}-2")
		self.assertEqual(first.utm_campaign, second.utm_campaign)

	def test_the_offered_picks_count_everything_that_can_be_announced(self):
		ids = [self.list_product(price=100.0 + n) for n in range(11)]
		sold = self.list_product(state="out_of_stock")
		doc = arrivals_campaign.draft(ids[:8])
		values = _values(doc)
		self.assertEqual((values["total"], values["more"], sorted(values["counted"])), (11, 3, ids))
		other = _values(arrivals_campaign.draft(ids[1:9]))   # not the offered picks: only they count
		self.assertEqual((other["total"], other["more"], sorted(other["counted"])), (8, 0, ids[1:9]))
		self.assertNotIn(sold, values["counted"])

	def test_one_to_eight_products_that_wait_and_can_be_announced(self):
		ids = [self.list_product() for _ in range(9)]
		sold = self.list_product(state="out_of_stock")
		unpublished = self.list_product(state="unpublished")
		dropship = self.list_product(state="dropship")
		never_listed = self.site.product()
		cleared = self.list_product()
		arrivals.close([str(cleared)], CLEARED)
		for picks in ([], ids, [sold], [unpublished], [dropship], [never_listed], [cleared], [ids[0], sold], [str(ids[0])], None):
			self.refused(arrivals_campaign.draft, picks)
		self.assertEqual(frappe.db.count(CAMPAIGN, {"content": "new-arrivals"}), 0)

	def test_no_draft_when_nothing_waits(self):
		self.assertEqual(waiting_ids(), [])
		self.refused(arrivals_campaign.draft, [self.site.product()])

	def test_a_product_listed_before_the_email_was_switched_on_cannot_be_drafted(self):
		switched = now_datetime() - 2 * HOUR
		set_mode(automations.OFF, since=switched - 10 * HOUR)
		before = self.site.product()
		events.receive([listing(before, at=switched - HOUR)])
		set_mode(automations.LIVE, since=switched)
		after = self.list_product(at=switched + HOUR)
		self.assertIn("Not in Featured products", self.refused(arrivals_campaign.draft, [before]))
		self.refused(arrivals_campaign.draft, [before, after])
		self.assertEqual(_values(arrivals_campaign.draft([after]))["counted"], [after])

	def test_no_draft_while_the_website_does_not_answer_or_answers_in_part(self):
		pid = self.list_product()
		with self.website_down():
			self.assertIn("The website did not answer", self.refused(arrivals_campaign.draft, [pid]))
		self.site.tamper = lambda answer: {**answer, "cards": []}
		self.assertIn("The website did not answer", self.refused(arrivals_campaign.draft, [pid]))
		self.assertEqual(frappe.db.count(CAMPAIGN, {"content": "new-arrivals"}), 0)

	def test_no_draft_while_the_email_or_marketing_is_off(self):
		pid = self.list_product()
		set_mode(automations.OFF)
		self.assertIn("Off", self.refused(arrivals_campaign.draft, [pid]))
		set_mode(automations.LIVE)
		self.set_single(SETTINGS, "enabled", 0)
		self.refused(arrivals_campaign.draft, [pid])

	def test_a_coupon_is_the_websites_or_the_draft_is_refused(self):
		pid = self.list_product()
		self.site.coupon("WINTER20", label="$20 off", minimum="100.00", expires_at="2027-01-02T07:59:00+00:00")
		self.site.coupon("PLAIN", label="10% off")
		self.site.coupon("OLD", expired=True)
		local = datetime(2027, 1, 2, 7, 59, tzinfo=timezone.utc).astimezone(ZoneInfo(frappe.utils.get_system_timezone()))
		self.assertEqual(_values(arrivals_campaign.draft([pid], " winter20 "))["coupon"],
			{"code": "WINTER20", "label": "$20 off", "minimum": "100", "expires": arrivals_campaign.deadline(local),
				"excluded": False})
		at = datetime(2027, 1, 1, 23, 59, tzinfo=ZoneInfo("America/Los_Angeles"))   # the moment above, where the store is
		self.assertEqual(arrivals_campaign.deadline(at), "Friday, Jan 1 at 11:59pm PST")
		self.assertEqual(arrivals_campaign.deadline(at.replace(month=7, day=4, hour=0, minute=5)), "Sunday, Jul 4 at 12:05am PDT")
		self.assertEqual(_values(arrivals_campaign.draft([pid], "plain"))["coupon"],
			{"code": "PLAIN", "label": "10% off", "minimum": "", "expires": "", "excluded": False})
		self.assertIn("no coupon NOPE", self.refused(arrivals_campaign.draft, [pid], "nope"))
		self.assertIn("OLD has expired", self.refused(arrivals_campaign.draft, [pid], "old"))


class TestTheMail(_Arrivals):

	def test_what_a_subscriber_gets(self):
		dear = self.list_product(name="Example Carbine & Sling", price=1295.0)
		cheap = self.list_product(name="Example Pistol", price=450.0, price_label="Add to cart to see price")
		self.site.coupon("WINTER20", label="$20 off", minimum="100.00")
		(email,) = subscribers(1, first_name="Pat")
		self.set_single(SETTINGS, "track_clicks", 1)
		self.set_single(SETTINGS, "track_opens", 1)
		doc = arrivals_campaign.draft([dear, cheap], "WINTER20")
		confirm_and_send(doc)
		campaigns.tick()
		(row,) = queue_rows(email)
		html = html_of(row.message)
		utm = f"utm_source=newsletter&amp;utm_medium=email&amp;utm_campaign={doc.utm_campaign}"
		self.assertEqual(subject_of(row.message), "2 new arrivals just hit the floor")
		self.assertIn("Thanks for being with us, Pat", html)
		self.assertIn("Example Carbine &amp; Sling", html)
		self.assertIn("$1,295.00", html)
		self.assertIn("Add to cart to see price", html)
		self.assertNotIn("$450.00", html)   # the POS prints the website's label, never a price of its own
		self.assertLess(html.index("Example Pistol"), html.index("Example Carbine"))
		self.assertIn(f'href="{SHOP}/product/p{cheap}/?utm_content={cheap}&amp;utm_term=tile01&amp;{utm}"', html)
		self.assertIn(f'href="{SHOP}/product/p{dear}/?utm_content={dear}&amp;utm_term=tile02&amp;{utm}"', html)
		self.assertIn(f'href="{SHOP}/shop/?orderby=date&amp;utm_content=cta-shop-new-arrivals&amp;{utm}"', html)
		self.assertNotIn("ffl_core.marketing.track.click", html)   # direct links, whatever Track clicks says
		self.assertIn("ffl_core.marketing.track.open", html)
		self.assertIn("$20 off your order on orders over $100", html)
		self.assertIn("WINTER20", html)
		self.assertNotIn("more new arrival", html)
		self.assertNotIn("You asked us to tell you", html)

	def test_one_product_is_named_in_the_subject_and_the_rest_are_counted(self):
		ids = [self.list_product(name=f"Example Rifle No. {n}", price=100.0 + n) for n in range(10)]
		(email,) = subscribers(1)
		confirm_and_send(arrivals_campaign.draft(ids[:8]))
		campaigns.tick()
		(row,) = queue_rows(email)
		self.assertEqual(subject_of(row.message), "10 new arrivals just hit the floor")
		self.assertIn("plus 2 more new arrivals on the floor.", html_of(row.message))
		self.assertEqual(html_of(row.message).count("utm_term=tile"), 8)
		for pid in waiting_ids():
			arrivals.close([str(pid)], CLEARED)
		only = self.list_product(name="Example Shotgun")
		other = subscribers(1)[0]
		confirm_and_send(arrivals_campaign.draft([only]))
		campaigns.tick()
		row = queue_rows(other)[-1]
		self.assertEqual(subject_of(row.message), "New arrival: Example Shotgun")
		self.assertNotIn("more new arrival", html_of(row.message))

	def test_staff_write_the_subject_and_the_headline(self):
		pid = self.list_product(name="Example Pistol")
		(email,) = subscribers(1)
		confirm_and_send(arrivals_campaign.draft([pid], subject="Holiday picks for you", headline="Gift ideas."))
		campaigns.tick()
		(row,) = queue_rows(email)
		self.assertEqual(subject_of(row.message), "Holiday picks for you")
		self.assertIn("Gift ideas.", html_of(row.message))
		self.assertNotIn("Just in.", html_of(row.message))

	def test_left_empty_the_subject_and_headline_are_the_defaults(self):
		ids = [self.list_product(price=100.0 + n) for n in range(2)]
		arrivals.check()   # the website's answer, as the page asks for it before the defaults are shown
		cards = [arrivals.card_of(row) for row in arrivals.waiting()]
		universe, listed = arrivals_campaign.pick(cards, ids)
		self.assertEqual(arrivals_campaign.default_subject(universe, listed), "2 new arrivals just hit the floor")
		self.assertEqual(arrivals_campaign.default_subject(universe[:1], listed[:1]), f"New arrival: {listed[0]['name']}")
		values = _values(arrivals_campaign.draft(ids, subject=" ", headline=""))
		self.assertEqual((values["subject"], values["headline"]), ("", "Just in."))

	def test_the_preview_is_the_mail(self):
		pid = self.list_product(name="Example Carbine")
		subscribers(1)
		preview = _preview(arrivals_campaign.draft([pid]))
		self.assertIsNone(preview["cannot_send"])
		self.assertEqual(preview["subject"], "New arrival: Example Carbine")
		self.assertIn("Example Carbine", preview["html"])
		self.assertNotIn("ffl_core.marketing.track.click", preview["html"])


class TestWhoGetsIt(_Arrivals):

	def test_only_subscribed_contacts_on_the_list(self):
		pid = self.list_product()
		(subscribed,) = subscribers(1)
		others = [subscribers(1, status)[0] for status in (NOT_SUBSCRIBED, UNSUBSCRIBED, BOUNCED, COMPLAINED)]
		(not_on_the_list,) = subscribers(1, tag="in-store")
		doc = arrivals_campaign.draft([pid])
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual(len(queue_rows(subscribed)), 1)
		for email in [*others, not_on_the_list]:
			self.assertEqual(queue_rows(email), [], email)
			self.assertEqual(events_of(email, "Sent"), [])

	def test_someone_who_unsubscribes_after_the_send_was_confirmed_gets_nothing(self):
		from ffl_core.marketing import contacts

		pid = self.list_product()
		stays, leaves = subscribers(2)
		doc = arrivals_campaign.draft([pid])
		confirm_and_send(doc)
		contacts.set_status(leaves, UNSUBSCRIBED, channel="test")
		campaigns.tick()
		self.assertEqual((len(queue_rows(stays)), queue_rows(leaves)), (1, []))


class TestWhatKeepsItFromBeingSent(_Arrivals):

	def test_not_while_the_email_is_off_or_in_a_dry_run(self):
		pid = self.list_product()
		emails = subscribers(2)
		doc = arrivals_campaign.draft([pid])
		for mode, said in ((automations.OFF, "is Off"), (automations.DRY_RUN, "Dry run")):
			set_mode(mode)
			self.assertIn(said, _preview(doc)["cannot_send"])
			self.assertIn(said, self.send_refused(doc))
		frappe.db.delete(automations.ROW, {"parent": SETTINGS, "key": arrivals.KEY})   # as on a new or upgraded site
		self.assertIn("is Off", self.send_refused(doc))
		campaigns.tick()
		set_mode(automations.LIVE)
		self.assert_nothing_sent(doc, emails, [pid])

	def test_not_while_marketing_is_switched_off(self):
		pid = self.list_product()
		emails = subscribers(1)
		doc = arrivals_campaign.draft([pid])
		self.set_single(SETTINGS, "enabled", 0)
		self.send_refused(doc)
		campaigns.tick()
		self.set_single(SETTINGS, "enabled", 1)
		self.assert_nothing_sent(doc, emails, [pid])

	def test_not_while_bounces_and_complaints_are_not_connected(self):
		pid = self.list_product()
		emails = subscribers(1)
		doc = arrivals_campaign.draft([pid])
		self.set_single(SETTINGS, "sns_confirmed_topic", "")
		self.send_refused(doc)
		self.assert_nothing_sent(doc, emails, [pid])

	def test_not_at_a_later_time(self):
		pid = self.list_product()
		emails = subscribers(1)
		doc = arrivals_campaign.draft([pid])
		frappe.db.set_value(CAMPAIGN, doc.name, "scheduled_at", add_to_date(now_datetime(), days=1))
		code = _preview(doc)["confirm"]
		self.assertIn("not at a later time", _preview(doc)["cannot_send"])
		self.assertIn("not at a later time", self.refused(campaigns.schedule, doc.name, code))
		self.refused(campaigns.send, doc.name, code)
		self.assert_nothing_sent(doc, emails, [pid])

	def test_not_when_a_product_was_sold_or_unpublished_since_the_draft(self):
		for state in ("out_of_stock", "unpublished", "dropship", None):
			keep, lost = self.list_product(), self.list_product(name="Example Carbine")
			emails = subscribers(1)
			doc = arrivals_campaign.draft([keep, lost])
			if state:
				self.site.product(lost, state=state)
			else:
				del self.site.products[lost]   # deleted on the website
			self.assertIn("No longer for sale on the website: Example Carbine", _preview(doc)["cannot_send"])
			self.assertIn("No longer for sale", self.send_refused(doc))
			self.assert_nothing_sent(doc, emails, [keep, lost])
			arrivals.clear()

	def test_not_when_one_that_is_only_counted_was_sold(self):
		ids = [self.list_product(price=100.0 + n) for n in range(9)]
		emails = subscribers(1)
		doc = arrivals_campaign.draft(ids[:8])
		self.site.product(ids[8], state="out_of_stock")   # the "plus 1 more"
		self.assertIn("No longer for sale", self.send_refused(doc))
		self.assert_nothing_sent(doc, emails, ids)

	def test_not_when_what_the_draft_shows_changed_on_the_website(self):
		changes = {
			"the price": dict(price=999.0),
			"the price is hidden now": dict(price=500.0, price_label="Add to cart to see price"),
			"the name": dict(name="Example Carbine, refinished"),
		}
		for what, change in changes.items():
			pid = self.list_product(name="Example Carbine", price=500.0)
			emails = subscribers(1)
			doc = arrivals_campaign.draft([pid])
			self.site.product(pid, **{"name": "Example Carbine", **change})
			self.assertIn("Changed on the website since this campaign was made: Example Carbine", self.send_refused(doc), what)
			self.assert_nothing_sent(doc, emails, [pid])
			arrivals.clear()

	def test_the_mail_says_when_the_coupon_leaves_out_one_of_its_products(self):
		one, two, other = self.list_product(), self.list_product(), self.list_product()
		(email,) = subscribers(1)
		self.site.coupon("WINTER20", label="$20 off", excluded=(other,))   # not one of the products shown
		self.assertFalse(_values(arrivals_campaign.draft([one, two], "WINTER20"))["coupon"]["excluded"])
		self.site.coupon("WINTER20", label="$20 off", excluded=(two,))
		doc = arrivals_campaign.draft([one, two], "WINTER20")
		self.assertTrue(_values(doc)["coupon"]["excluded"])
		confirm_and_send(doc)
		campaigns.tick()
		(row,) = queue_rows(email)
		self.assertIn("Not valid on every item above.", html_of(row.message))

	def test_not_when_the_coupon_changed_or_ran_out(self):
		pid = self.list_product()
		emails = subscribers(1)
		self.site.coupon("WINTER20", label="$20 off")
		doc = arrivals_campaign.draft([pid], "WINTER20")
		self.site.coupon("WINTER20", label="$10 off")
		self.assertIn("The coupon changed", self.send_refused(doc))
		self.site.coupon("WINTER20", label="$20 off", expired=True)
		self.assertIn("WINTER20 has expired", self.send_refused(doc))
		del self.site.coupons["WINTER20"]
		self.assertIn("no coupon WINTER20", self.send_refused(doc))
		self.assert_nothing_sent(doc, emails, [pid])

	def test_not_while_the_website_does_not_answer_or_answers_in_part(self):
		one, two = self.list_product(), self.list_product()
		emails = subscribers(1)
		doc = arrivals_campaign.draft([one, two])
		with self.website_down():
			self.assertEqual(_preview(doc)["cannot_send"], "The website did not answer.")
			self.assertIn("The website did not answer", self.send_refused(doc))
		self.site.tamper = lambda answer: {**answer, "cards": answer["cards"][:1]}
		self.assertIn("The website did not answer", self.send_refused(doc))

		def no_picture(answer):
			answer["cards"][0]["image"] = ""
			return answer

		self.site.tamper = no_picture
		self.assertIn("The website did not answer", self.send_refused(doc))
		self.site.tamper = None
		self.assert_nothing_sent(doc, emails, [one, two])
		confirm_and_send(doc)   # and once it answers again, the same draft goes
		self.assertEqual(status_of_campaign(doc.name), SENDING)

	def test_not_when_the_variables_were_edited_into_something_else(self):
		pid, other = self.list_product(), self.list_product()
		emails = subscribers(1)
		edits = {
			"another product's page under this one's name": lambda v: v["cards"][0].update(url=f"{SHOP}/product/p{other}/"),
			"a price of the store's own": lambda v: v["cards"][0].update(price="$1.00"),
			"a product that is not in New arrivals": lambda v: (v["cards"][0].update(id=1), v.update(counted=[1])),
			"a count that is not the list's": lambda v: v.update(total=40),
			"no products": lambda v: v.update(cards=[]),
			"the shop somewhere else": lambda v: v.update(shop_url="https://elsewhere.example.com/"),
		}
		for what, edit in edits.items():
			doc = arrivals_campaign.draft([pid])
			values = _values(doc)
			edit(values)
			doc.variables = frappe.as_json(values)
			doc.save()
			try:
				self.assertTrue(_preview(doc)["cannot_send"], what)
			except frappe.ValidationError:   # it does not even render
				frappe.clear_messages()
			else:
				self.send_refused(doc)
			self.assert_nothing_sent(doc, emails, [pid, other])
		doc = arrivals_campaign.draft([pid])
		values = _values(doc)
		values["headline"] = "Fresh on the rack."
		doc.variables = frappe.as_json(values)
		doc.save()
		confirm_and_send(doc)   # the headline is the store's to write
		self.assertEqual(status_of_campaign(doc.name), SENDING)


class TestOnce(_Arrivals):

	def test_a_second_click_sends_nothing_more(self):
		pid = self.list_product()
		emails = subscribers(3)
		doc = arrivals_campaign.draft([pid])
		code = _preview(doc)["confirm"]
		campaigns.send(doc.name, code)
		self.refused(campaigns.send, doc.name, code)
		for _ in range(3):
			campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [1, 1, 1])
		for email in emails:
			self.assertEqual([event.dedupe_key for event in events_of(email, "Sent")], [f"sent:{doc.name}:{email}"])

	def test_two_drafts_of_the_same_products_send_once(self):
		one, two = self.list_product(), self.list_product()
		emails = subscribers(2)
		first, second = arrivals_campaign.draft([one, two]), arrivals_campaign.draft([one, two])
		overlapping = arrivals_campaign.draft([two])
		confirm_and_send(first)
		for late in (second, overlapping):
			self.assertIn("Already in another campaign", _preview(late)["cannot_send"])
			self.assertIn("Already in another campaign", self.send_refused(late))
			self.assertEqual(status_of_campaign(late.name), DRAFT)
		campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [1, 1])
		self.assertEqual(waiting_ids(), [])

	def test_two_sends_that_both_passed_the_check_do_not_both_take_the_products(self):
		pid = self.list_product()
		first, second = arrivals_campaign.draft([pid]), arrivals_campaign.draft([pid])
		confirm_and_send(first)
		# The second send's check ran before the first one's products left the list; its turn comes after.
		self.assertIn("Already in another campaign", self.refused(arrivals_campaign.started, _doc(second.name)))
		self.assertEqual(frappe.db.get_value(arrivals.ARRIVAL, str(pid), ["status", "campaign"]), (SENT, first.name))

	def test_a_send_that_fails_half_way_goes_on_without_mailing_anyone_twice(self):
		pid = self.list_product()
		emails = subscribers(5)
		doc = arrivals_campaign.draft([pid])
		confirm_and_send(doc)
		campaigns.push(doc.name, limit=2)   # the worker stops after two
		self.assertEqual(sum(len(queue_rows(email)) for email in emails), 2)
		for _ in range(3):
			campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [1] * 5)
		self.assertEqual(campaigns.stats(doc.name)["sent"], 5)

	def test_a_turn_that_fails_leaves_everything_as_it_was_and_the_next_send_goes(self):
		from unittest.mock import patch

		pid = self.list_product()
		emails = subscribers(2)
		doc = arrivals_campaign.draft([pid])
		with patch.object(arrivals, "close", side_effect=RuntimeError("lost the database")):
			frappe.db.savepoint("a_request")
			with self.assertRaises(RuntimeError):
				campaigns.send(doc.name, _preview(doc)["confirm"])
			frappe.db.rollback(save_point="a_request")
		self.assert_nothing_sent(doc, emails, [pid])
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [1, 1])


class TestWhatLeavesTheList(_Arrivals):

	def test_the_products_shown_leave_with_those_no_longer_for_sale_and_the_rest_wait(self):
		ids = [self.list_product(price=100.0 + n) for n in range(10)]
		sold = self.list_product(state="out_of_stock")
		subscribers(1)
		doc = arrivals_campaign.draft(ids[:8])
		sold_since = self.list_product()   # listed after the draft, sold before the send: never announced
		self.site.product(sold_since, state="out_of_stock")
		listed_since = self.list_product()
		confirm_and_send(doc)
		self.assertEqual({status_of_arrival(pid) for pid in ids[:8]}, {SENT})
		self.assertEqual([status_of_arrival(pid) for pid in (sold, sold_since)], [DROPPED, DROPPED])
		self.assertEqual(waiting_ids(), [ids[8], ids[9], listed_since])
		self.assertEqual(frappe.db.get_value(arrivals.ARRIVAL, str(ids[0]), "campaign"), doc.name)
		again = arrivals_campaign.draft([ids[8], ids[9], listed_since])   # the next issue shows them
		self.assertEqual(sorted(_values(again)["counted"]), [ids[8], ids[9], listed_since])

	def test_a_cancelled_or_paused_campaign_gives_nothing_back(self):
		pid = self.list_product()
		subscribers(1)
		doc = arrivals_campaign.draft([pid])
		confirm_and_send(doc)
		campaigns.pause(doc.name)
		campaigns.cancel(doc.name)
		self.assertEqual(status_of_arrival(pid), SENT)
		self.assertEqual(waiting_ids(), [])

	def test_a_paused_campaign_is_held_while_the_email_is_not_live(self):
		pid = self.list_product()
		emails = subscribers(2)
		doc = arrivals_campaign.draft([pid])
		confirm_and_send(doc)
		set_mode(automations.OFF)
		campaigns.tick()
		self.assertEqual([queue_rows(email) for email in emails], [[], []])
		self.assertIn("is Off", frappe.db.get_value(CAMPAIGN, doc.name, "last_error"))
		set_mode(automations.LIVE)
		campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [1, 1])


class TestSentAgain(_Arrivals):

	def setUp(self):
		super().setUp()
		self.set_single(SETTINGS, "track_opens", 1)   # who did not open is known only where opens are recorded

	def _again(self, first, **over):
		return frappe.get_doc({"doctype": CAMPAIGN, "key": f"{first.name}-again", "template": first.template,
			"variables": _doc(first.name).variables, "include_tags": first.include_tags, "utm_campaign": first.utm_campaign,
			"not_opened": first.name, **over}).insert()

	def test_to_who_did_not_open_it_with_nothing_more_leaving_the_list(self):
		pid = self.list_product(name="Example Carbine")
		emails = subscribers(2)
		first = arrivals_campaign.draft([pid])
		confirm_and_send(first)
		campaigns.tick()
		waits = self.list_product()
		again = self._again(first)
		self.assertEqual((again.content, again.direct_links), ("new-arrivals", 1))
		confirm_and_send(again)
		campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [2, 2])
		self.assertEqual(waiting_ids(), [waits])
		self.assertEqual(frappe.db.get_value(arrivals.ARRIVAL, str(pid), "campaign"), first.name)

	def test_again_after_it_was_sent_again(self):
		pid = self.list_product(name="Example Carbine")
		emails = subscribers(2)
		first = arrivals_campaign.draft([pid])
		confirm_and_send(first)
		campaigns.tick()
		again = self._again(first)
		confirm_and_send(again)
		campaigns.tick()
		third = self._again(again)   # the products' rows name the first campaign, not the one sent again
		confirm_and_send(third)
		campaigns.tick()
		self.assertEqual([len(queue_rows(email)) for email in emails], [3, 3])
		self.assertEqual(frappe.db.get_value(arrivals.ARRIVAL, str(pid), "campaign"), first.name)

	def test_not_when_its_product_was_sold_meanwhile_or_was_never_in_that_campaign(self):
		pid = self.list_product(name="Example Carbine")
		other = self.list_product(name="Example Pistol")
		emails = subscribers(1)
		first = arrivals_campaign.draft([pid])
		confirm_and_send(first)
		campaigns.tick()
		foreign = _values(arrivals_campaign.draft([other]))
		swapped = self._again(first, key=f"{first.name}-swapped", variables=frappe.as_json(foreign))
		self.assertIn("Already in another campaign, or no longer in Featured products: Example Pistol", self.send_refused(swapped))
		again = self._again(first)
		self.site.product(pid, state="out_of_stock")
		self.assertIn("No longer for sale on the website: Example Carbine", self.send_refused(again))
		self.assertEqual([len(queue_rows(email)) for email in emails], [1])


class TestDryRun(_Arrivals):

	def test_a_draft_logs_who_would_get_it_and_nothing_is_sent(self):
		set_mode(automations.DRY_RUN)
		pid = self.list_product()
		emails = subscribers(2)
		(unsubscribed,) = subscribers(1, UNSUBSCRIBED)
		doc = arrivals_campaign.draft([pid])
		for email in emails:
			(event,) = events_of(email, automations.WOULD_SEND)
			self.assertEqual(frappe.db.get_value("Marketing Event", {"dedupe_key": event.dedupe_key}, "mail"), "new-arrivals")
			self.assertTrue(event.dedupe_key.startswith("dry:sent:new-arrivals:"))
			self.assertTrue(event.dedupe_key.endswith(f":{email}"))
		self.assertEqual(events_of(unsubscribed, automations.WOULD_SEND), [])
		self.assertIn("Dry run", self.send_refused(doc))
		self.assert_nothing_sent(doc, emails, [pid])
		self.assertEqual([events_of(email, "Sent") for email in emails], [[], []])

	def test_the_same_products_drafted_again_count_nobody_twice(self):
		set_mode(automations.DRY_RUN)
		one, two = self.list_product(), self.list_product()
		(email,) = subscribers(1)
		arrivals_campaign.draft([one, two])
		arrivals_campaign.draft([two, one])
		self.assertEqual(len(events_of(email, automations.WOULD_SEND)), 1)
		arrivals_campaign.draft([one])   # other products: another issue
		self.assertEqual(len(events_of(email, automations.WOULD_SEND)), 2)

	def test_a_dry_run_takes_no_key_from_the_live_mail(self):
		set_mode(automations.DRY_RUN)
		pid = self.list_product()
		(email,) = subscribers(1)
		arrivals_campaign.draft([pid])
		set_mode(automations.LIVE, since=now_datetime() - HOUR)
		live = self.list_product()
		doc = arrivals_campaign.draft([live])
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual(len(queue_rows(email)), 1)
		self.assertEqual(len(events_of(email, automations.WOULD_SEND)), 1)   # a live draft logs none


class TestInstalled(_Arrivals):

	def test_the_email_is_registered_off_and_its_template_passes_the_checks(self):
		frappe.db.delete(automations.ROW, {"parent": SETTINGS, "key": arrivals.KEY})
		row = next(row for row in automations.summary() if row["key"] == "new-arrivals")
		self.assertEqual((row["label"], row["template"], row["mode"]), ("Featured products", "new-arrivals", automations.OFF))
		self.assertEqual(automations.active_mode("new-arrivals"), automations.OFF)
		from ffl_core.marketing import templating

		content, sample = arrivals_campaign.automation.default, arrivals_campaign.automation.sample
		self.assertEqual(templating.problems(content, sample), [])
		for name in ("flex", "grid", "@media"):
			self.assertNotIn(name, content.body)

	def test_sends_count_on_the_settings_row(self):
		pid = self.list_product()
		subscribers(2)
		before = next(row for row in automations.summary() if row["key"] == "new-arrivals")["sent"]
		confirm_and_send(arrivals_campaign.draft([pid]))
		campaigns.tick()
		after = next(row for row in automations.summary() if row["key"] == "new-arrivals")["sent"]
		self.assertGreaterEqual(after - before, 2)
