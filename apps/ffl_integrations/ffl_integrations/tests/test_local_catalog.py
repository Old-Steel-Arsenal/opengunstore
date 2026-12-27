"""The core's side of the local catalog (``distributor/local_catalog.py``): a Local site with the
extension reads it, one without it has no catalog and says what to install, and any other site
never asks. Also the Catalog source switch on Data Service Settings and the worker's queue.
The catalog itself is tested in the osa_local_catalog extension."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations import catalog_master as cm
from ffl_integrations import data_service as ds
from ffl_integrations.distributor import api, hub, local_catalog, remote_catalog
from ffl_integrations.tests import catalog_stub, local_catalog_stub
from ffl_integrations.tests.local_catalog_stub import IS_LOCAL, PROVIDER, FakeLocalCatalog
from ffl_integrations.tests.test_data_service_off import _Case


class TestWithAndWithoutTheExtension(_Case):
	def test_the_extension_serves_every_read(self):
		fake = local_catalog_stub.use(self)
		ds.clear_capabilities()
		self.assertIs(remote_catalog._backend("rsr"), fake.catalog)
		self.assertEqual(ds.capability(ds.CATALOG, house="rsr"), ds.LOCAL)
		out = hub.overview()
		self.assertEqual(out["catalog_local"]["warning"], "")
		self.assertTrue(out["can_sync_now"])
		self.assertTrue(all(r["catalog_lanes"] is not None for r in out["distributors"]))
		hub.sync_now("RSR")
		frappe.get_single("Lipseys Settings").run_method("on_update")
		self.assertEqual(fake.calls, [("sync_now", "rsr"), ("credentials_saved", "lipseys")])
		self.assertEqual([c["label"] for c in local_catalog.feed_checks("ss")], ["Catalog feed (ss)"])

	def test_without_it_the_catalog_is_off_and_the_page_says_what_to_install(self):
		self._service_configured.return_value = True     # a service left over in the settings is not used
		local_catalog_stub.use(self, installed=False)
		ds.clear_capabilities()
		before = self.error_logs()
		self.assertEqual((ds.capability(ds.CATALOG), ds.capability(ds.CATALOG, house="rsr"),
			ds.capability(ds.CATEGORY_TREE)), (ds.OFF, ds.OFF, ds.OFF))
		with self.assertRaises(ds.CapabilityOff) as ctx:
			remote_catalog._backend("rsr")
		self.assertIn("OSA Local Catalog", str(ctx.exception))
		with self.assertRaises(ds.CapabilityOff):         # an endpoint refuses with the same sentence
			api.quote(sku="LC-SEAM-1", distributor="RSR")
		out = hub.overview()
		self.assertIn("OSA Local Catalog", out["catalog_local"]["warning"])
		self.assertTrue(all(r["catalog_lanes"] is None for r in out["distributors"]))
		with self.assertRaises(frappe.ValidationError) as ctx:
			hub.sync_now("RSR")
		self.assertIn("OSA Local Catalog", str(ctx.exception))
		self.assertEqual(local_catalog.feed_checks("rsr"), [])
		frappe.get_single("Lipseys Settings").run_method("on_update")
		self.assertEqual(self.error_logs(), before)

	def test_a_site_on_a_service_never_asks_it(self):
		catalog_stub.install()
		with patch(PROVIDER, side_effect=AssertionError("asked")):
			ds.clear_capabilities()
			self.assertEqual(ds.capability(ds.CATALOG), ds.DATA_SERVICE)
			self.assertEqual(hub.overview()["catalog_local"], {"local": False, "worker_running": None, "warning": ""})
			self.assertEqual((local_catalog.feed_checks("rsr"), local_catalog.lane_health("rsr")), ([], None))

	def test_the_provider_is_the_first_extension_that_answers(self):
		real = frappe.get_hooks

		def hooks(hook=None, *a, **kw):
			return ["x.off", "x.on"] if hook == local_catalog.HOOK else real(hook, *a, **kw)

		on = FakeLocalCatalog()
		with patch.object(frappe, "get_hooks", side_effect=hooks), \
				patch.object(frappe, "get_attr", side_effect={"x.off": lambda: None, "x.on": lambda: on}.get):
			self.assertIs(local_catalog.provider(), on)

	def test_one_that_fails_to_load_reads_as_missing_and_is_logged_once(self):
		real = frappe.get_hooks
		key = f"{local_catalog.HOOK}_failed"
		frappe.cache().delete_value(key)
		self.addCleanup(frappe.cache().delete_value, key)

		def hooks(hook=None, *a, **kw):
			return ["no_such_app.provider"] if hook == local_catalog.HOOK else real(hook, *a, **kw)

		with patch.object(frappe, "get_hooks", side_effect=hooks), patch(IS_LOCAL, return_value=True), \
				patch("ffl_integrations.notifications.safe_log_error") as log:
			ds.clear_capabilities()
			self.assertEqual(ds.capabilities()["catalog"], ds.OFF)
			frappe.get_single("Data Service Settings").run_method("onload")
			self.assertIn("OSA Local Catalog", local_catalog.status()["warning"])
		log.assert_called_once()

	def test_the_hook_is_first_party(self):
		from ffl_core.extensions.lint import FIRST_PARTY_HOOKS, FIRST_PARTY_IDS

		self.assertIn(local_catalog.HOOK, FIRST_PARTY_HOOKS)
		self.assertIn("osa_local_catalog", FIRST_PARTY_IDS)

	def test_the_form_shows_the_feed_section_only_in_local_mode(self):
		meta = frappe.get_meta("RSR Settings")
		self.assertEqual(meta.get_field("section_catalog_feed").depends_on,
			"eval:doc.__onload && doc.__onload.catalog_local")
		self.assertEqual(meta.get_field("ftp_password").fieldtype, "Password")
		doc = frappe.get_single("RSR Settings")
		for local in (True, False):
			with patch(IS_LOCAL, return_value=local):
				doc.run_method("onload")
			self.assertIs(doc.get_onload().get("catalog_local"), local)


class TestFeedLegalMarks(_Case):
	CODE = "testhouse"
	group = "All Item Groups"

	def setUp(self):
		super().setUp()
		frappe.cache().delete_value(cm.FeedLegalMarks.KEY)
		self.addCleanup(frappe.cache().delete_value, cm.FeedLegalMarks.KEY)

	def test_a_difference_is_reported_once_per_conclusion(self):
		"""The local feed names a product again on every price / quantity change: the
		same difference is not reported again; an agreement resets it."""
		item = frappe._dict(name="D1-DEDUPE", item_name="D1-DEDUPE", item_group=self.group,
			catalog_category=None, is_firearm=0, has_serial_no=0)

		def product(ffl, qty=1, cost=10.0):
			return {"category": None, "legal": None, "offers": [{"house": self.CODE, "legal": None,
				"ffl_required": ffl, "product_class": "", "qty": qty, "cost": cost}]}

		def page(prod, row=item):
			"""One follower page: plan, then the marks recorded after its commit."""
			marks = cm.FeedLegalMarks()
			change = cm._feed_legal_change(row, prod, marks)
			marks.flush()
			return change

		self.assertTrue(page(product(True)))
		self.assertIsNone(page(product(True, qty=9, cost=12.5)))   # price / qty
		self.assertIsNone(page(product(False)))                    # agrees again
		self.assertTrue(page(product(True)))                       # a new difference
		self.assertIsNone(page(product(True), frappe._dict(item, has_serial_no=1)))
		# filed by the master: its answer stands, unless a difference is on record
		filed = frappe._dict(item, name="D1-FILED", catalog_category="accessories-other")
		self.assertIsNone(page(product(True), filed))
		marks = cm.FeedLegalMarks()
		marks.mark("D1-FILED", "old")
		marks.flush()
		self.assertTrue(page(product(True), filed))                # re-checked while on record
		self.assertIsNone(page(product(False), filed))             # agreement clears it
		self.assertNotIn("D1-FILED", cm.FeedLegalMarks().stored)


class TestSourceSwitch(FrappeTestCase):
	"""Data Service → Local is for new installs only (refused once a change cursor
	exists); Local → Data Service is allowed and starts every cursor over."""

	def setUp(self):
		self.before = {f: frappe.db.get_single_value("Data Service Settings", f, cache=False)
			for f in ("catalog_source", "category_products_cursor", "category_products_baselined",
				"endpoint", "client_id")}
		self.auth = frappe.db.sql("""SELECT * FROM `__Auth` WHERE doctype = 'Data Service Settings'
			AND fieldname = 'secret'""", as_dict=True)

	def tearDown(self):
		for field, value in self.before.items():
			frappe.db.set_single_value("Data Service Settings", field, value)
		frappe.db.sql("DELETE FROM `__Auth` WHERE doctype = 'Data Service Settings' AND fieldname = 'secret'")
		for row in self.auth:
			frappe.db.sql(f"INSERT INTO `__Auth` ({', '.join(f'`{k}`' for k in row)}) VALUES ({', '.join(['%s'] * len(row))})",
				list(row.values()))
		frappe.db.value_cache.clear()

	def _local_site(self, **fields):
		frappe.db.set_single_value("Data Service Settings", {"catalog_source": "Local",
			"category_products_cursor": "rsr:5", "category_products_baselined": 1,
			"endpoint": "", "client_id": "", **fields})
		frappe.db.sql("DELETE FROM `__Auth` WHERE doctype = 'Data Service Settings' AND fieldname = 'secret'")
		return frappe.get_single("Data Service Settings")

	def test_local_to_data_service_needs_the_connection(self):
		doc = self._local_site()
		doc.catalog_source = "Data Service"
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.save()
		self.assertIn("Fill in the endpoint, client ID and secret", str(ctx.exception))
		self.assertEqual(frappe.db.get_single_value("Data Service Settings", "catalog_source",
			cache=False), "Local")

	def test_local_to_data_service_starts_every_cursor_over(self):
		frappe.db.sql("""INSERT INTO `tabSingles` (doctype, field, value)
			VALUES ('Zz Cursor Test', 'sync_cursor', 'rsr:5;ss:9')""")
		self.addCleanup(frappe.db.sql, "DELETE FROM `tabSingles` WHERE doctype = 'Zz Cursor Test'")
		doc = self._local_site(category_tree_cursor="0")
		doc.update({"catalog_source": "Data Service", "endpoint": "https://catalog.example.com",
			"client_id": "store-1", "secret": "s3cret"})
		with self._hooks(["Zz Cursor Test.sync_cursor"]), \
				patch("ffl_integrations.data_service.client.get", return_value={}) as probe:
			doc.save()
		probe.assert_called_once()
		self.assertFalse(doc.flags.get("switching_to_service"))   # a second save of this doc resets nothing
		get = lambda dt, f: frappe.db.get_single_value(dt, f, cache=False)  # noqa: E731
		self.assertEqual(get("Data Service Settings", "catalog_source"), "Data Service")
		for field in ("category_products_cursor", "category_tree_cursor"):
			self.assertFalse(get("Data Service Settings", field))
			self.assertFalse(doc.get(field))   # the form gets the cleared doc back, not the old one
		self.assertEqual(int(get("Data Service Settings", "category_products_baselined") or 0), 0)
		self.assertEqual(int(doc.category_products_baselined or 0), 0)
		self.assertEqual(frappe.db.sql("""SELECT value FROM `tabSingles`
			WHERE doctype = 'Zz Cursor Test' AND field = 'sync_cursor'""")[0][0], "")

	def test_a_service_that_does_not_answer_keeps_the_local_catalog(self):
		from ffl_integrations.data_service import client

		doc = self._local_site()
		doc.update({"catalog_source": "Data Service", "endpoint": "https://catalog.example.com",
			"client_id": "store-1", "secret": "wrong"})
		frappe.db.savepoint("switch")   # a request rolls back on the error; so does this test
		with patch.object(client, "get", side_effect=client.DataServiceUnavailable("401 bad signature")):
			with self.assertRaises(frappe.ValidationError) as ctx:
				doc.save()
		frappe.db.rollback(save_point="switch")
		self.assertIn("check failed", str(ctx.exception))
		self.assertEqual(frappe.db.get_single_value("Data Service Settings", "catalog_source",
			cache=False), "Local")
		self.assertEqual(frappe.db.get_single_value("Data Service Settings",
			"category_products_cursor", cache=False), "rsr:5")

	def test_saving_without_a_switch_keeps_the_cursors(self):
		doc = self._local_site()
		doc.save()
		self.assertEqual(frappe.db.get_single_value("Data Service Settings",
			"category_products_cursor", cache=False), "rsr:5")

	def test_a_stored_cursor_refuses_the_switch(self):
		from ffl_integrations.ffl_integrations.doctype.data_service_settings import (
			data_service_settings as dss,
		)

		frappe.db.set_single_value("Data Service Settings", "catalog_source", "Data Service")
		frappe.db.set_single_value("Data Service Settings", "category_products_cursor", "rsr:5")
		self.assertIn("Data Service Settings.category_products_cursor", dss.stored_change_cursors())
		doc = frappe.get_single("Data Service Settings")
		doc.catalog_source = "Local"
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.save()
		self.assertIn("not supported yet", str(ctx.exception))
		self.assertIn("Data Service Settings.category_products_cursor", str(ctx.exception))

	def _hooks(self, extra):
		"""frappe.get_hooks with ``extra`` registered under the cursor hook."""
		from ffl_integrations.ffl_integrations.doctype.data_service_settings import (
			data_service_settings as dss,
		)

		real = frappe.get_hooks

		def get_hooks(hook=None, *a, **kw):
			out = real(hook, *a, **kw)
			return [*out, *extra] if hook == dss.CHANGE_CURSOR_HOOK else out

		return patch.object(frappe, "get_hooks", side_effect=get_hooks)

	def test_only_registered_cursor_fields_count(self):
		"""A field merely named like a cursor on some other Single does not block;
		one an extension registers does, and the refusal names it."""
		from ffl_integrations.ffl_integrations.doctype.data_service_settings import (
			data_service_settings as dss,
		)

		frappe.db.set_single_value("Data Service Settings", "catalog_source", "Data Service")
		frappe.db.set_single_value("Data Service Settings", "category_products_cursor", "")
		frappe.db.sql("""INSERT INTO `tabSingles` (doctype, field, value)
			VALUES ('Zz Cursor Test', 'sync_cursor', 'rsr:5')""")
		self.addCleanup(frappe.db.sql, "DELETE FROM `tabSingles` WHERE doctype = 'Zz Cursor Test'")
		self.assertEqual(dss.stored_change_cursors(), [])
		self.assertIn(("Data Service Settings", "category_products_cursor"), dss.change_cursor_fields())
		with self._hooks(["Zz Cursor Test.sync_cursor", "malformed", "Zz Cursor Test.empty_cursor"]):
			self.assertEqual(dss.stored_change_cursors(), ["Zz Cursor Test.sync_cursor"])
			doc = frappe.get_single("Data Service Settings")
			doc.catalog_source = "Local"
			with self.assertRaises(frappe.ValidationError) as ctx:
				doc.save()
		self.assertIn("Zz Cursor Test.sync_cursor", str(ctx.exception))

	def test_a_fresh_site_may_choose_local(self):
		p = patch(PROVIDER, return_value=FakeLocalCatalog())
		p.start()
		self.addCleanup(p.stop)
		from ffl_integrations.ffl_integrations.doctype.data_service_settings import (
			data_service_settings as dss,
		)

		frappe.db.set_single_value("Data Service Settings", "catalog_source", "Data Service")
		with patch.object(dss, "stored_change_cursors", return_value=[]):
			doc = frappe.get_single("Data Service Settings")
			doc.catalog_source = "Local"
			doc.save()
		self.assertEqual(frappe.db.get_single_value("Data Service Settings", "catalog_source",
			cache=False), "Local")

	def test_local_needs_the_extension(self):
		frappe.db.set_single_value("Data Service Settings", {"catalog_source": "Data Service",
			"category_products_cursor": ""})
		doc = frappe.get_single("Data Service Settings")
		for installed, shown in ((None, False), (FakeLocalCatalog(), True)):
			with patch(PROVIDER, return_value=installed):
				doc.run_method("onload")
			self.assertIs(doc.get_onload().get("local_catalog"), shown)
		doc.catalog_source = "Local"
		with patch(PROVIDER, return_value=None), self.assertRaises(frappe.ValidationError) as ctx:
			doc.save()
		self.assertIn("OSA Local Catalog", str(ctx.exception))
		# A site set to Local while the catalog was part of the core still shows its setting.
		with patch(PROVIDER, return_value=None), patch(IS_LOCAL, return_value=True):
			doc.run_method("onload")
		self.assertIs(doc.get_onload().get("local_catalog"), True)


class TestQueue(unittest.TestCase):
	def test_queue_declaration_merges(self):
		import json
		import os
		import tempfile

		from ffl_integrations.distributor import catalog_queue

		config, changed = catalog_queue.merged({"workers": {"long": {"timeout": 9}}, "db_host": "x"})
		self.assertTrue(changed)
		self.assertEqual(config["workers"], {"long": {"timeout": 9}, "catalog": {"timeout": 1500}})
		self.assertEqual(config["db_host"], "x")
		self.assertFalse(catalog_queue.merged({"workers": {"catalog": {"timeout": 60}}})[1])
		with tempfile.TemporaryDirectory() as tmp:
			path = os.path.join(tmp, "common_site_config.json")
			with open(path, "w") as fh:
				json.dump({"redis_queue": "redis://q"}, fh)
			self.assertTrue(catalog_queue.declare(path))
			self.assertFalse(catalog_queue.declare(path))
			with open(path) as fh:
				self.assertEqual(json.load(fh), {"redis_queue": "redis://q",
					"workers": {"catalog": {"timeout": 1500}}})
