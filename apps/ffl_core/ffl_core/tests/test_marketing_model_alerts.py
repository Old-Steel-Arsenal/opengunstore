"""The model alert version of the new-arrivals email (ffl_core.marketing.model_alerts): who gets it,
what it shows first, that it goes before the campaign's own mail and instead of it, and what it leaves
on the request. Real campaigns, contacts, requests, queue rows and the real mailer; only the website's
cards route is a stand-in."""
from __future__ import annotations

import frappe

from ffl_core.marketing import REQUEST, SETTINGS, arrivals, arrivals_campaign, automations, campaigns, contacts, model_alerts, requests, tags
from ffl_core.marketing.contacts import BOUNCED, COMPLAINED, NOT_SUBSCRIBED, SUBSCRIBED, UNSUBSCRIBED
from ffl_core.tests.marketing_arrivals_support import SHOP, ArrivalsTestCase, set_mode, subject_of, subscribers, waiting_ids
from ffl_core.tests.marketing_campaign_support import confirm_and_send, status_of_campaign
from ffl_core.tests.marketing_mail_support import contact, html_of, queue_rows
from ffl_core.tests.marketing_support import events_of

CAMPAIGN = "Marketing Campaign"


def _model(label: str) -> tuple[str, str]:
	"""A model page nobody else watches: (slug, label)."""
	return f"{label.lower().replace(' ', '-')}-{frappe.generate_hash(length=6).lower()}", label


def watcher(*models: tuple[str, str], status: str = SUBSCRIBED, on_the_list: bool = False, **names) -> str:
	"""A new contact with an Open Model alert request for each of *models*."""
	email = contact(status, **names)
	for slug, label in models:
		requests.add(email, requests.MODEL_ALERT, model_key=slug, label=label)
	if on_the_list:
		tags.add(email, tags.NEW_ARRIVALS)
	return email


def _alerts(email: str) -> list[dict]:
	return frappe.get_all(REQUEST, filters={"contact": email}, fields=["name", "status", "model_key", "notified_at"],
		order_by="model_key asc")


def _card(pid: int, price: float | None, hubs=(), name: str | None = None) -> dict:
	return {"id": pid, "state": "listable", "name": name or f"Example {pid}", "url": f"{SHOP}/product/p{pid}/",
		"image": f"{SHOP}/p{pid}.jpg", "price_label": f"${price}", "sort_price": price,
		"sku": "", "hubs": [{"slug": slug, "label": label} for slug, label in hubs]}


class TestTheVersion(ArrivalsTestCase):
	"""What one version shows, from cards alone."""

	BASE = {"headline": "Just in.", "cards": [], "total": 0, "more": 0, "counted": [], "shop_url": f"{SHOP}/shop/",
		"coupon": None, "alert": None}

	def _shown(self, values: dict) -> list[tuple[int, str]]:
		return [(card["id"], card["url"].rsplit("utm_term=", 1)[1]) for card in values["cards"]]

	def test_their_models_first_cheapest_first_then_the_usual_products(self):
		rifle, pistol = ("rifle", "Example Rifles"), ("pistol", "Example Pistols")
		universe = [_card(1, 900.0), _card(2, 300.0, [rifle]), _card(3, 500.0), _card(4, 200.0, [rifle]), _card(5, 100.0, [pistol])]
		values = model_alerts.version(universe, ["rifle"], dict(self.BASE, total=5))
		self.assertEqual(self._shown(values), [(4, "alert01"), (2, "alert02"), (5, "tile03"), (3, "tile04"), (1, "tile05")])
		self.assertEqual(values["alert"], {"subject": "2 new Example Rifles just listed + 3 more", "labels": ["Example Rifles"], "pinned": 2})
		self.assertEqual((values["more"], values["total"]), (0, 5))
		both = model_alerts.version(universe, ["pistol", "rifle"], dict(self.BASE, total=5))
		self.assertEqual(self._shown(both)[:3], [(5, "alert01"), (4, "alert02"), (2, "alert03")])
		self.assertEqual(both["alert"]["subject"], "New Example Pistols & Example Rifles just listed + 2 more")

	def test_a_match_listed_ninth_is_shown_and_the_mail_still_has_eight(self):
		rifle = ("rifle", "Example Rifles")
		universe = [_card(n, 100.0 + n) for n in range(1, 11)]
		universe[8] = _card(9, 5000.0, [rifle], name="Example Carbine")
		values = model_alerts.version(universe, ["rifle"], dict(self.BASE, total=10))
		self.assertEqual(self._shown(values), [(9, "alert01")] + [(n, f"tile{n + 1:02d}") for n in range(1, 8)])
		self.assertEqual(values["more"], 2)
		self.assertEqual(values["alert"]["subject"], "New Example Carbine just listed + 9 more")

	def test_more_than_eight_matches_show_the_first_eight_listed(self):
		rifle = ("rifle", "Example Rifles")
		universe = [_card(n, 1000.0 - n, [rifle]) for n in range(1, 11)]
		values = model_alerts.version(universe, ["rifle"], dict(self.BASE, total=10))
		self.assertEqual([pid for pid, _term in self._shown(values)], [8, 7, 6, 5, 4, 3, 2, 1])
		self.assertEqual({term[:5] for _pid, term in self._shown(values)}, {"alert"})
		self.assertEqual(values["alert"]["subject"], "8 new Example Rifles just listed + 2 more")

	def test_the_subject(self):
		one = [{"name": "Example  Carbine,\twalnut"}]
		self.assertEqual(model_alerts.subject(one, ["Example Rifles"], 1), "New Example Carbine, walnut just listed")
		self.assertEqual(model_alerts.subject(one * 3, ["A", "B", "C"], 3), "New pieces for your model alerts")
		long = "Example Carbine with a very long name that goes on and on, and then some more words after"
		self.assertEqual(model_alerts.short(long), "Example Carbine with a very long name that goes on and on…")
		self.assertEqual(model_alerts.short("x" * 70), "x" * 60 + "…")


class TestWhoGetsIt(ArrivalsTestCase):

	def test_someone_who_only_asked_about_the_model_gets_it_and_the_list_gets_the_usual_mail(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(name="Example Carbine", price=900.0, hubs=(rifle,))
		pistol = self.list_product(name="Example Pistol", price=400.0)
		(listed,) = subscribers(1)
		alert_only = watcher(rifle, first_name="Sam")
		doc = arrivals_campaign.draft([carbine, pistol])
		confirm_and_send(doc)
		(row,) = queue_rows(alert_only)   # queued as the send is confirmed, before any tick
		self.assertEqual(queue_rows(listed), [])
		campaigns.tick()
		html = html_of(row.message)
		self.assertEqual(subject_of(row.message), "New Example Carbine just listed + 1 more")
		self.assertIn("You asked us to tell you when we list more Example Rifles", html)
		self.assertIn("it\u2019s first below", html)
		self.assertLess(html.index("Example Carbine"), html.index("Example Pistol"))
		self.assertIn(f"{SHOP}/product/p{carbine}/?utm_content={carbine}&amp;utm_term=alert01&amp;utm_source=newsletter"
			f"&amp;utm_medium=email&amp;utm_campaign={doc.utm_campaign}", html)
		self.assertIn(f"utm_content={pistol}&amp;utm_term=tile02", html)
		self.assertNotIn("ffl_core.marketing.track.click", html)
		self.assertIn("Thanks for being with us, Sam", html)
		(usual,) = queue_rows(listed)
		self.assertEqual(subject_of(usual.message), "2 new arrivals just hit the floor")
		self.assertNotIn("You asked us", html_of(usual.message))
		self.assertEqual([event.dedupe_key for event in events_of(alert_only, "Sent")], [f"sent:{doc.name}:{alert_only}"])
		self.assertEqual(campaigns.stats(doc.name)["sent"], 2)

	def test_someone_on_the_list_who_also_asked_gets_one_mail_the_alert_version(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(name="Example Carbine", hubs=(rifle,))
		both = watcher(rifle, on_the_list=True)
		doc = arrivals_campaign.draft([carbine])
		confirm_and_send(doc)
		for _ in range(3):
			campaigns.tick()
		(row,) = queue_rows(both)
		self.assertIn("You asked us", html_of(row.message))
		self.assertEqual(len(events_of(both, "Sent")), 1)
		self.assertEqual(status_of_campaign(doc.name), campaigns.DONE)

	def test_nothing_for_someone_whose_model_is_not_among_the_products(self):
		rifle, pistol = _model("Example Rifles"), _model("Example Pistols")
		carbine = self.list_product(hubs=(rifle,))
		other_model = watcher(pistol)
		on_the_list = watcher(pistol, on_the_list=True)
		confirm_and_send(arrivals_campaign.draft([carbine]))
		campaigns.tick()
		self.assertEqual(queue_rows(other_model), [])
		self.assertEqual(events_of(other_model, "Sent") + events_of(other_model, "Skipped"), [])
		self.assertNotIn("You asked us", html_of(queue_rows(on_the_list)[0].message))   # the usual mail

	def test_only_subscribed_contacts(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		others = [watcher(rifle, status=status) for status in (NOT_SUBSCRIBED, UNSUBSCRIBED, BOUNCED, COMPLAINED)]
		subscribed = watcher(rifle)
		confirm_and_send(arrivals_campaign.draft([carbine]))
		campaigns.tick()
		self.assertEqual(len(queue_rows(subscribed)), 1)
		for email in others:
			self.assertEqual(queue_rows(email), [], email)
			self.assertEqual(events_of(email, "Sent"), [])
			self.assertIsNone(_alerts(email)[0].notified_at)

	def test_not_for_a_request_that_is_closed_or_is_not_a_model_alert(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		closed = watcher(rifle)
		requests.close(_alerts(closed)[0].name)
		back_in_stock = contact(SUBSCRIBED)
		requests.add(back_in_stock, requests.BACK_IN_STOCK, web_product_id=str(carbine), label="Example Carbine")
		confirm_and_send(arrivals_campaign.draft([carbine]))
		campaigns.tick()
		self.assertEqual(queue_rows(closed) + queue_rows(back_in_stock), [])

	def test_the_campaigns_exclude_tag_keeps_them_out(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		kept_out, gets_it = watcher(rifle), watcher(rifle)
		tags.add(kept_out, "staff")
		doc = arrivals_campaign.draft([carbine])
		doc.exclude_tags = "staff"
		doc.save()
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual((queue_rows(kept_out), len(queue_rows(gets_it))), ([], 1))

	def test_one_version_per_set_of_models(self):
		rifle, pistol = _model("Example Rifles"), _model("Example Pistols")
		self.list_product(name="Example Carbine", price=900.0, hubs=(rifle,))
		self.list_product(name="Example Pistol", price=400.0, hubs=(pistol,))
		self.list_product(name="Example Shotgun", price=100.0)
		rifles, pistols, both = watcher(rifle), watcher(pistol), watcher(rifle, pistol)
		confirm_and_send(arrivals_campaign.draft(waiting_ids()))
		subjects = {email: subject_of(queue_rows(email)[0].message) for email in (rifles, pistols, both)}
		self.assertEqual(subjects[rifles], "New Example Carbine just listed + 2 more")
		self.assertEqual(subjects[pistols], "New Example Pistol just listed + 2 more")
		self.assertIn(subjects[both], ("New Example Pistols & Example Rifles just listed + 1 more",
			"New Example Rifles & Example Pistols just listed + 1 more"))
		self.assertIn("they\u2019re first below", html_of(queue_rows(both)[0].message))


class TestOnceAndAfter(ArrivalsTestCase):

	def test_the_request_stays_open_and_keeps_when_it_was_answered(self):
		rifle, pistol = _model("Example Rifles"), _model("Example Pistols")
		carbine = self.list_product(hubs=(rifle,))
		email = watcher(rifle, pistol)
		confirm_and_send(arrivals_campaign.draft([carbine]))
		by_model = {row.model_key: row for row in _alerts(email)}
		self.assertEqual({row.status for row in by_model.values()}, {requests.OPEN})
		self.assertIsNotNone(by_model[rifle[0]].notified_at)
		self.assertIsNone(by_model[pistol[0]].notified_at)   # nothing of that model was listed
		next_one = self.list_product(hubs=(rifle,))   # the alert stands: the next one is announced too
		confirm_and_send(arrivals_campaign.draft([next_one]))
		self.assertEqual(len(queue_rows(email)), 2)

	def test_a_send_that_is_refused_mails_no_alert_version(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(name="Example Carbine", hubs=(rifle,))
		email = watcher(rifle)
		doc = arrivals_campaign.draft([carbine])
		self.site.product(carbine, state="out_of_stock")
		with self.assertRaises(frappe.ValidationError):
			confirm_and_send(doc)
		with self.website_down():
			with self.assertRaises(frappe.ValidationError):
				confirm_and_send(doc)
		set_mode(automations.DRY_RUN)
		self.site.product(carbine, name="Example Carbine", hubs=(rifle,))
		with self.assertRaises(frappe.ValidationError):
			confirm_and_send(doc)
		self.assertEqual(queue_rows(email), [])
		self.assertIsNone(_alerts(email)[0].notified_at)

	def test_a_turn_that_fails_after_the_alert_version_takes_it_back_and_the_next_send_mails_once(self):
		from unittest.mock import patch

		rifle = _model("Example Rifles")
		carbine, sold = self.list_product(hubs=(rifle,)), self.list_product(state="out_of_stock")
		email = watcher(rifle)
		doc = arrivals_campaign.draft([carbine])
		real, calls = arrivals.close, []

		def fails_on_the_second(names, status, campaign=None):   # the first call takes the shown products, then the mail, then this
			calls.append(status)
			if len(calls) == 2:
				raise RuntimeError("lost the database")
			return real(names, status, campaign)

		frappe.db.savepoint("a_request")
		with patch.object(arrivals, "close", side_effect=fails_on_the_second):
			with self.assertRaises(RuntimeError):
				campaigns.send(doc.name, campaigns.preview(frappe.get_doc(CAMPAIGN, doc.name))["confirm"])
		frappe.db.rollback(save_point="a_request")   # what the failed request does
		self.assertEqual((queue_rows(email), events_of(email, "Sent"), waiting_ids()), ([], [], [carbine, sold]))
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual(len(queue_rows(email)), 1)

	def test_someone_who_unsubscribed_before_the_send_gets_nothing(self):
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		email = watcher(rifle)
		doc = arrivals_campaign.draft([carbine])
		contacts.set_status(email, UNSUBSCRIBED, channel="test")
		confirm_and_send(doc)
		campaigns.tick()
		self.assertEqual(queue_rows(email), [])

	def test_a_campaign_sent_again_has_no_alert_version(self):
		self.set_single(SETTINGS, "track_opens", 1)   # who did not open is known only where opens are recorded
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		subscribers(1)
		email = watcher(rifle)
		first = arrivals_campaign.draft([carbine])
		confirm_and_send(first)
		campaigns.tick()
		again = frappe.get_doc({"doctype": CAMPAIGN, "key": f"{first.name}-again", "template": first.template,
			"variables": frappe.get_doc(CAMPAIGN, first.name).variables, "include_tags": first.include_tags,
			"not_opened": first.name}).insert()
		confirm_and_send(again)
		campaigns.tick()
		self.assertEqual(len(queue_rows(email)), 1)   # not on the list: only the first one's alert version


class TestDryRunAndThePage(ArrivalsTestCase):

	def test_a_dry_run_logs_the_alert_version_too_once_each(self):
		set_mode(automations.DRY_RUN)
		rifle = _model("Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		(listed,) = subscribers(1)
		alert_only, both = watcher(rifle), watcher(rifle, on_the_list=True)
		unsubscribed = watcher(rifle, status=UNSUBSCRIBED)
		arrivals_campaign.draft([carbine])
		arrivals_campaign.draft([carbine])
		for email in (listed, alert_only, both):
			self.assertEqual(len(events_of(email, automations.WOULD_SEND)), 1, email)
		self.assertEqual(events_of(unsubscribed, automations.WOULD_SEND), [])
		self.assertIn("Example Rifles", events_of(alert_only, automations.WOULD_SEND)[0].detail)
		self.assertEqual([queue_rows(email) for email in (listed, alert_only, both)], [[], [], []])

	def test_who_watches_the_models_among_the_products(self):
		rifle, pistol, nobody = _model("Example Rifles"), _model("Example Pistols"), _model("Example Shotguns")
		cards = [_card(1, 1.0, [rifle, pistol]), _card(2, 2.0, [nobody]), _card(3, 3.0)]
		watcher(rifle), watcher(rifle, pistol), watcher(rifle, status=UNSUBSCRIBED)
		self.assertEqual(model_alerts.watching(cards), [
			{"model_key": pistol[0], "label": "Example Pistols", "people": 1},
			{"model_key": rifle[0], "label": "Example Rifles", "people": 2}])
		self.assertEqual(model_alerts.watching([]), [])
