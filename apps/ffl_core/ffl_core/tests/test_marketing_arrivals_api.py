"""The Featured products endpoints (ffl_core.api.marketing_arrivals): who may call what, what the page is
told in each of its states, and a campaign made and sent through the endpoints staff use. The website's
routes are the stand-in of ``marketing_arrivals_support``."""
from __future__ import annotations

import frappe

from ffl_core.tests.http_methods import allowed_methods

from ffl_core.api import marketing_arrivals as api
from ffl_core.api import marketing_campaigns as campaign_api
from ffl_core.marketing import SETTINGS, automations, campaigns, requests
from ffl_core.setup import gunshop_sidebar
from ffl_core.tests.crm_support import user
from ffl_core.tests.marketing_arrivals_support import ArrivalsTestCase, featured_ids, set_mode, subscribers
from ffl_core.tests.marketing_mail_support import contact, queue_rows

STAFF, MANAGER, CLERK = "mkt-arrivals-staff@example.org", "mkt-arrivals-manager@example.org", "mkt-arrivals-clerk@example.org"


class ApiCase(ArrivalsTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		user(STAFF, "Marketing User")
		user(MANAGER, "Sales Manager")
		user(CLERK, "Sales User")

	def as_user(self, who: str):
		frappe.set_user(who)
		self.addCleanup(frappe.set_user, "Administrator")


class TestRolesAndMethods(ApiCase):

	def test_reads_are_get_and_writes_are_post(self):
		for fns, method in (((api.overview, api.recipients), "GET"), ((api.create_campaign,), "POST")):
			for fn in fns:
				self.assertIn(fn, frappe.whitelisted)
				self.assertEqual(allowed_methods(fn), [method], fn.__name__)

	def test_a_counter_clerk_gets_nothing(self):
		pid = self.list_product()
		self.as_user(CLERK)
		for call in (api.overview, api.recipients, lambda: api.create_campaign([pid])):
			with self.assertRaises(frappe.PermissionError):
				call()
		self.assertEqual(self.site.calls, [])   # refused before the website is asked

	def test_marketing_staff_make_the_draft_and_only_a_manager_sends(self):
		pid = self.list_product()
		emails = subscribers(1)
		self.as_user(STAFF)
		self.assertTrue(api.overview()["can_create"])
		made = api.create_campaign([pid])
		self.assertEqual((made["status"], made["mode"]), ("Draft", "Live"))
		preview = campaign_api.campaign_preview(made["campaign"])
		self.assertIsNone(preview["cannot_send"])
		with self.assertRaises(frappe.PermissionError):
			campaign_api.campaign_send(made["campaign"], preview["confirm"])
		self.assertEqual((featured_ids(), queue_rows(emails[0])), ([], []))
		frappe.set_user(MANAGER)
		sent = campaign_api.campaign_send(made["campaign"], preview["confirm"])
		self.assertEqual(sent["status"], "Sending")
		campaigns.tick()
		self.assertEqual((featured_ids(), len(queue_rows(emails[0]))), ([pid], 1))
		with self.assertRaises(frappe.ValidationError):   # and not a second time
			campaign_api.campaign_send(made["campaign"], preview["confirm"])

	def test_the_sidebar_row_follows_the_marketing_switch(self):
		self.assertNotIn("new-arrivals", gunshop_sidebar.integrations_off())
		self.set_single(SETTINGS, "enabled", 0)
		self.assertIn("new-arrivals", gunshop_sidebar.integrations_off())


class TestOverview(ApiCase):

	def test_the_products_as_the_website_shows_them_newest_first(self):
		ids = [self.list_product(name=f"Example Rifle No. {n}", price=100.0 + n) for n in range(25)]
		self.list_product(name="Example Carbine", state="out_of_stock")
		hidden = self.list_product(name="Example Pistol", price_label="Add to cart to see price", hubs=(("example-pistols", "Example Pistols"),))
		view = api.overview()
		self.assertEqual((view["mode"], view["max"], view["answered"], view["website_error"], view["coupon"], view["coupon_error"],
			view["cannot_send"], view["more"]), ("Live", 8, True, None, None, None, None, True))
		self.assertEqual([p["id"] for p in view["products"]], [hidden, *ids[::-1][:23]])
		by_id = {p["id"]: p for p in view["products"]}
		self.assertEqual({k: by_id[ids[-1]][k] for k in ("name", "price_label", "models", "no_coupon", "featured_at", "featured_in")},
			{"name": "Example Rifle No. 24", "price_label": "$124.00", "models": [], "no_coupon": False, "featured_at": None,
				"featured_in": None})
		self.assertEqual((by_id[hidden]["price_label"], by_id[hidden]["models"]), ("Add to cart to see price", ["Example Pistols"]))
		rest = api.overview(page=2)
		self.assertEqual(([p["id"] for p in rest["products"]], rest["more"]), (ids[::-1][23:], False))
		self.assertEqual([p["id"] for p in api.overview("no. 7")["products"]], [ids[7]])
		for bad in (0, -1, "x"):
			with self.assertRaises(frappe.ValidationError):
				api.overview(page=bad)

	def test_drop_ship_listings_when_asked(self):
		shop, dropship = self.list_product(), self.list_product(state="dropship")
		self.assertEqual([p["id"] for p in api.overview()["products"]], [shop])
		for yes in (1, "1", True, "true"):
			self.assertEqual([p["id"] for p in api.overview(dropship=yes)["products"]], [dropship, shop])
		with self.assertRaises(frappe.ValidationError):
			api.create_campaign([dropship])
		self.assertEqual(api.create_campaign([dropship], dropship=1)["status"], "Draft")

	def test_a_product_a_campaign_featured_says_when_and_which(self):
		one, two = self.list_product(), self.list_product()
		subscribers(1)
		made = api.create_campaign([one])
		campaign_api.campaign_send(made["campaign"], campaign_api.campaign_preview(made["campaign"])["confirm"])
		by_id = {p["id"]: p for p in api.overview()["products"]}
		self.assertEqual(by_id[one]["featured_in"], made["campaign"])
		self.assertIsNotNone(by_id[one]["featured_at"])
		self.assertIsNone(by_id[two]["featured_at"])

	def test_the_websites_answer_is_committed_though_the_call_is_a_read(self):
		from unittest.mock import patch

		self.list_product()
		with patch.object(api, "commit") as committed:   # Frappe rolls back what a GET writes
			api.overview()
		committed.assert_called_once_with()

	def test_while_the_website_does_not_answer_nothing_is_shown_and_no_draft_is_made(self):
		from ffl_woo_sync.woocommerce.client import WooCommerceError

		pid = self.list_product(name="Example Carbine")
		with self.website_down():
			view = api.overview()
			self.assertEqual((view["answered"], view["website_error"], view["products"]), (False, "The website did not answer.", []))
			with self.assertRaises(frappe.ValidationError):
				api.create_campaign([pid])
		with self.website_down(WooCommerceError("GET digest-search → 404", status_code=404)):
			self.assertIn("plugin is out of date", api.overview()["website_error"])
		self.assertEqual(api.overview()["products"][0]["name"], "Example Carbine")

	def test_a_coupon_the_website_refuses_is_said_and_one_it_takes_is_shown(self):
		one, two = self.list_product(), self.list_product()
		self.site.coupon("WINTER20", label="$20 off", minimum="100.00", excluded=(two,))
		self.site.coupon("OLD", expired=True)
		view = api.overview(coupon="winter20")
		self.assertEqual((view["coupon"], view["coupon_error"]),
			({"code": "WINTER20", "label": "$20 off", "minimum": "100", "expires": "", "excluded": False}, None))
		self.assertEqual([p["no_coupon"] for p in view["products"]], [True, False])   # newest first
		for code, said in (("nope", "The website has no coupon NOPE."), ("old", "The coupon OLD has expired.")):
			view = api.overview(coupon=code)
			self.assertEqual((view["coupon"], view["coupon_error"], view["answered"]), (None, said, True))
			self.assertEqual(len(view["products"]), 2)
			with self.assertRaises(frappe.ValidationError):
				api.create_campaign([one], code)
		self.assertEqual(frappe.db.count("Marketing Campaign", {"content": "new-arrivals"}), 0)

	def test_off_is_empty_with_its_reason_and_a_dry_run_says_so(self):
		pid = self.list_product()
		set_mode(automations.OFF)
		view = api.overview()
		self.assertEqual((view["mode"], view["products"], view["more"], view["can_create"]), ("Off", [], False, False))
		self.assertIn("Featured products is Off", view["cannot_send"])
		self.assertEqual(self.site.calls, [])   # and the website is not asked
		with self.assertRaises(frappe.ValidationError):
			api.create_campaign([pid])
		set_mode(automations.DRY_RUN)
		view = api.overview()
		self.assertEqual((view["mode"], [p["id"] for p in view["products"]], view["can_create"]), ("Dry run", [pid], True))
		self.assertIn("Dry run", view["cannot_send"])
		self.assertEqual(api.create_campaign([pid])["mode"], "Dry run")

	def test_what_keeps_mail_from_going_out_is_said(self):
		self.list_product()
		self.set_single(SETTINGS, "sns_confirmed_topic", "")
		self.assertTrue(api.overview()["cannot_send"])
		self.set_single(SETTINGS, "enabled", 0)
		view = api.overview()
		self.assertEqual((view["mode"], view["products"]), ("Off", []))
		self.assertIn("Marketing is switched off", view["cannot_send"])

	def test_nothing_for_sale(self):
		view = api.overview()
		self.assertEqual((view["products"], view["more"], view["answered"]), ([], False, True))
		self.assertEqual([call["path"] for call in self.site.calls], ["digest-search"])   # no ids: the cards are not asked


class TestRecipients(ApiCase):

	def test_the_list_and_the_model_alert_version_counted_once_each(self):
		rifle = (f"example-rifles-{frappe.generate_hash(length=6).lower()}", "Example Rifles")
		carbine = self.list_product(hubs=(rifle,))
		plain = self.list_product()
		api.overview()
		before = api.recipients([carbine, plain])
		on_list = subscribers(2)
		subscribers(1, "Unsubscribed")
		alert_only = contact("Subscribed")
		requests.add(alert_only, requests.MODEL_ALERT, model_key=rifle[0], label=rifle[1])
		requests.add(on_list[0], requests.MODEL_ALERT, model_key=rifle[0], label=rifle[1])
		after = api.recipients([carbine, plain])
		self.assertEqual({k: after[k] - before[k] for k in ("recipients", "list", "alert_version", "alert_only")},
			{"recipients": 3, "list": 2, "alert_version": 2, "alert_only": 1})
		self.assertEqual(after["models"], [{"model_key": rifle[0], "label": "Example Rifles", "people": 2}])
		only_plain = api.recipients([plain])   # nobody watches it
		self.assertEqual((only_plain["models"], only_plain["alert_version"], only_plain["list"]), ([], 0, after["list"]))
		self.assertEqual(api.recipients(frappe.as_json([carbine]))["alert_version"], 2)
		self.assertEqual((api.recipients()["models"], api.recipients()["defaults"]["subject"]), ([], ""))
		self.assertEqual(api.recipients([plain])["defaults"]["subject"], f"New arrival: Example Rifle {plain}")

	def test_product_ids_are_whole_positive_numbers(self):
		for bad in ("[1.5]", ["1"], [0], [-3], "{}", "nonsense", [True]):
			with self.assertRaises(frappe.ValidationError, msg=repr(bad)):
				api.recipients(bad)
			with self.assertRaises(frappe.ValidationError, msg=repr(bad)):
				api.create_campaign(bad)
