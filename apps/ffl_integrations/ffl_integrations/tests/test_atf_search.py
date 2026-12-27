"""FFL search over the dealers this store has on file (no national listing)."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations.atf import search as atf_search
from ffl_integrations.atf.search import search


class LocalFflSearch(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for number, name, dba in (
			("1-99-877-01-8L-54321", "ATFSEARCH JOHN", "JOHN'S GUNS"),
			("1-99-877-07-7A-54322", "QUARTZITE GUNSMITHING LLC", "QUARTZITE"),
		):
			frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": number, "license_type": number[9:11],
				"licensee_name": name, "licensee_dba": dba, "state": "TX"}).insert(ignore_permissions=True)

	def setUp(self):
		# The merge with the national listing is test_data_service_provider's.
		patcher = patch.object(atf_search, "_remote_rows", return_value=None)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_search_by_exact_ffl_number(self):
		hits = search("1-99-877-01-8L-54321")
		self.assertEqual(len(hits), 1)
		self.assertEqual(hits[0]["licensee_name"], "ATFSEARCH JOHN")

	def test_search_by_name_like(self):
		hits = search("QUARTZITE")
		self.assertEqual(len(hits), 1)
		self.assertEqual(hits[0]["ffl_number"], "1-99-877-07-7A-54322")
