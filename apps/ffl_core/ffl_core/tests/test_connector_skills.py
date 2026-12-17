"""Connector skills: every SKILL.md an app ships is served whole, framework apps and
switched-off extensions stay out, and the text stays store-neutral (public repo)."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core.api import connector_skills as api

ROOT = Path(frappe.get_app_source_path("ffl_core", api.FOLDER))


class TestConnectorSkills(FrappeTestCase):
	def test_every_core_skill_is_listed_and_none_is_skipped(self):
		on_disk = {f"skill://ffl_core/{p.parent.name}/SKILL.md" for p in ROOT.glob("*/SKILL.md")}
		self.assertGreaterEqual(len(on_disk), 5)
		listed = api.list_skills()
		# Frappe's catalog drops a skill whose frontmatter it rejects; that must fail here.
		self.assertEqual({s["uri"] for s in listed["skills"]}, on_disk)
		for s in listed["skills"]:
			with self.subTest(s["uri"]):
				self.assertEqual(set(s["frontmatter"]), {"name", "description"})
				self.assertEqual(s["frontmatter"]["name"], s["uri"].split("/")[3])

	def test_files_match_their_manifest(self):
		for s in api.list_skills()["skills"]:
			for f in s["resources"]:
				with self.subTest(f["uri"]):
					c = api.read_skill_file(f["uri"])["contents"][0]
					data = c["text"].encode() if "text" in c else base64.b64decode(c["blob"])
					self.assertEqual(len(data), f["size"])
					self.assertEqual("sha256:" + hashlib.sha256(data).hexdigest(), f["digest"])
			self.assertEqual(api.get_skill(s["uri"])["skill"], s)

	def test_only_core_apps_and_switched_on_extensions_are_served(self):
		# hrms stands in for an extension: any non-core app counts only while is_enabled says on.
		apps = ["frappe", "erpnext", "hrms", "ffl_core", "ffl_integrations", "ffl_woo_sync"]
		core = {"ffl_core", "ffl_integrations", "ffl_woo_sync"}
		with patch("frappe.get_installed_apps", return_value=apps), \
				patch.object(api, "is_enabled", return_value=False):
			self.assertEqual(set(api.catalog().apps), core)
		with patch("frappe.get_installed_apps", return_value=apps), \
				patch.object(api, "is_enabled", side_effect=lambda app: app == "hrms"):
			self.assertEqual(set(api.catalog().apps), core | {"hrms"})

	def test_unknown_or_traversing_uri_is_refused(self):
		for uri in ("skill://ffl_core/nope/SKILL.md", "skill://frappe/studio-app-building/SKILL.md",
				"skill://ffl_core/../hooks.py", "https://example.com/SKILL.md"):
			with self.subTest(uri), self.assertRaises(frappe.DoesNotExistError):
				api.read_skill_file(uri)

	def test_a_website_user_is_refused(self):
		email = "connector-skills-web@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc({"doctype": "User", "email": email, "first_name": "Web",
				"user_type": "Website User", "send_welcome_email": 0}).insert(ignore_permissions=True)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(email)
		for call in (api.list_skills, lambda: api.read_skill_file("skill://ffl_core/receive-goods/SKILL.md")):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_store_names_stay_out(self):
		for p in ROOT.rglob("*"):
			if p.is_file():
				text = p.read_text(encoding="utf-8").lower()
				for store in ("old steel", "oldsteel", "caligunsandammo", "allalpha", "all alpha"):
					self.assertNotIn(store, text, p)
