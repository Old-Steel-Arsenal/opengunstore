"""ATFFormScraperProvider parser + cache layer tests. No real network."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime

from ffl_core.tests.narrow_stubs import answer_only, doctype_is
from ffl_integrations.atf import ez_check
from ffl_integrations.atf.scraper import ATFFormScraperProvider, _license_type_from_number


HERE = os.path.dirname(__file__)
MAINTENANCE_PAGE = "<html><body><h1>Service Temporarily Unavailable</h1></body></html>"


def _fixture(name: str) -> str:
	with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
		return f.read()


class ScraperParser(FrappeTestCase):
	def test_parse_verified_response(self):
		result = ATFFormScraperProvider._parse(_fixture("ez_check_verified.html"),
			ffl_number="1-99-888-01-XX-12345", today=date(2026, 5, 4))
		self.assertTrue(result.found)
		self.assertEqual(result.status, "Verified")
		self.assertEqual(result.licensee_name, "SMITH JOHN")
		self.assertEqual(result.licensee_dba, "JOHN'S GUNS")
		# License Type is derived from segment 4 of the FFL number (the public
		# EZ Check form doesn't return it). FFL "1-99-888-01-XX-12345" → "01".
		self.assertEqual(result.license_type,
			"01 - Dealer in Firearms Other Than Destructive Devices")
		self.assertEqual(result.expiry_date, date(2028, 12, 31))
		self.assertEqual(result.address, "123 MAIN ST, ANYTOWN, TX 75001")

	def test_parse_not_found_response(self):
		result = ATFFormScraperProvider._parse(_fixture("ez_check_not_found.html"),
			ffl_number="9-99-999-99-9X-99999", today=date(2026, 5, 4))
		self.assertFalse(result.found)
		self.assertEqual(result.status, "NotFound")

	def test_not_found_marker_survives_a_wrapped_line(self):
		html = _fixture("ez_check_not_found.html").replace("invalid and/or", "invalid\n  and/or")
		result = ATFFormScraperProvider._parse(html,
			ffl_number="9-99-999-99-9X-99999", today=date(2026, 5, 4))
		self.assertEqual(result.status, "NotFound")

	def test_a_label_or_value_wrapped_in_the_source_reads_the_same(self):
		html = (_fixture("ez_check_verified.html")
			.replace("Premise Address:", "Premise\n      Address:")
			.replace("123 MAIN ST,", "123 MAIN\n      ST,"))
		result = ATFFormScraperProvider._parse(html,
			ffl_number="1-99-888-01-XX-12345", today=date(2026, 5, 4))
		self.assertEqual(result.address, "123 MAIN ST, ANYTOWN, TX 75001")
		self.assertEqual(result.expiry_date, date(2028, 12, 31))

	def test_parse_page_without_fields_or_marker_raises(self):
		"""A maintenance or blocking page served as 200 is not a verdict on the FFL."""
		with self.assertRaises(ValueError):
			ATFFormScraperProvider._parse(MAINTENANCE_PAGE,
				ffl_number="9-99-999-99-9X-99999", today=date(2026, 5, 4))

	def test_license_fields_win_over_not_found_wording(self):
		html = _fixture("ez_check_verified.html").replace("</body>",
			"<p>You Entered FFL Number: 1-99-XXX-XX-XX-12345. It may be invalid and/or fraudulent.</p></body>")
		result = ATFFormScraperProvider._parse(html,
			ffl_number="1-99-888-01-XX-12345", today=date(2026, 5, 4))
		self.assertEqual(result.status, "Verified")
		self.assertEqual(result.expiry_date, date(2028, 12, 31))

	def test_parse_name_without_readable_expiry_raises(self):
		"""Even with not-found wording on the page: a parsed name is not a NotFound."""
		partial = _fixture("ez_check_verified.html").replace("12/31/2028", "December 31, 2028")
		worded = partial.replace("</body>",
			"<p>You Entered FFL Number: 1-99-XXX-XX-XX-12345. It may be invalid and/or fraudulent.</p></body>")
		for html in (partial, worded):
			with self.assertRaises(ValueError):
				ATFFormScraperProvider._parse(html,
					ffl_number="1-99-888-01-XX-12345", today=date(2026, 5, 4))

	def test_parse_blank_name_with_valid_expiry_is_found(self):
		html = _fixture("ez_check_verified.html").replace("SMITH JOHN", "")
		result = ATFFormScraperProvider._parse(html,
			ffl_number="1-99-888-01-XX-12345", today=date(2026, 5, 4))
		self.assertEqual(result.status, "Verified")
		self.assertIsNone(result.licensee_name)
		self.assertEqual(result.licensee_dba, "JOHN'S GUNS")
		self.assertEqual(result.expiry_date, date(2028, 12, 31))

	def test_parse_expired_response(self):
		result = ATFFormScraperProvider._parse(_fixture("ez_check_expired.html"),
			ffl_number="6-04-123-01-XX-11111", today=date(2026, 5, 4))
		self.assertTrue(result.found)
		self.assertEqual(result.status, "Expired")
		self.assertEqual(result.expiry_date, date(2024, 12, 31))

	# ATF finds a licence by region, district and sequence alone, so the page
	# for a forged number shows the real licence. The fixture echoes
	# 1-99-888-01-XX-12345.

	def _parse_verified(self, ffl_number, html=None):
		return ATFFormScraperProvider._parse(html or _fixture("ez_check_verified.html"),
			ffl_number=ffl_number, today=date(2026, 5, 4))

	def test_county_segment_mismatch_is_not_found(self):
		result = self._parse_verified("1-99-887-01-XX-12345")
		self.assertEqual((result.found, result.status, result.ffl_number),
			(False, "NotFound", "1-99-887-01-XX-12345"))
		self.assertIsNone(result.licensee_name)
		self.assertIsNone(result.license_type)
		self.assertIsNone(result.expiry_date)

	def test_type_segment_mismatch_is_not_found(self):
		result = self._parse_verified("1-99-888-07-XX-12345")
		self.assertEqual((result.found, result.status, result.ffl_number),
			(False, "NotFound", "1-99-888-07-XX-12345"))
		self.assertIsNone(result.licensee_name)
		self.assertIsNone(result.license_type)

	def test_expiration_code_difference_is_verified_under_the_submitted_number(self):
		result = self._parse_verified("1-99-888-01-8L-12345")
		self.assertEqual(result.status, "Verified")
		self.assertEqual(result.ffl_number, "1-99-888-01-8L-12345")
		self.assertEqual(result.licensee_name, "SMITH JOHN")
		self.assertEqual(result.expiry_date, date(2028, 12, 31))

	def test_echo_missing_or_not_a_full_number_changes_nothing(self):
		html = _fixture("ez_check_verified.html")
		echo_line = "<div><strong>License Number:</strong> 1-99-888-01-XX-12345</div>"
		self.assertIn(echo_line, html)
		variants = [html.replace(echo_line, "")] + [
			html.replace("1-99-888-01-XX-12345", echo)
			for echo in ("", "1-99-XXX-XX-XX-12345", "199888 01XX12345")]
		for variant in variants:
			result = self._parse_verified("1-99-888-07-8L-12345", variant)
			self.assertEqual(result.status, "Verified")
			self.assertEqual(result.ffl_number, "1-99-888-07-8L-12345")
			self.assertTrue(result.license_type.startswith("07 - "))
			self.assertEqual(result.expiry_date, date(2028, 12, 31))

	def test_empty_trade_name_does_not_bleed_into_next_field(self):
		"""Regression for the regex stop-anchor bug: when Trade Name is
		blank, the previous parser captured 'Premise Address : <addr>' as
		the Trade Name value. With the fix in _field, blank fields stay
		blank."""
		# Real-shape ATF response: blank Trade Name between License Name
		# and Premise Address (matches what production rows showed).
		text = (
			"License Number : 5-99-888-07-7L-12044 "
			"Expiration Date : 11/01/2027 "
			"License Name : CROSSED RIFLES ARMORY, LLC "
			"Trade Name : "
			"Premise Address : 100 N MAGNOLIA AVE HUBBARD TX - 76648 "
			"Mailing Address : 155 LA TIERRA HUBBARD TX - 76648"
		)
		from bs4 import BeautifulSoup
		# Wrap in HTML so the parser flows through its normal path
		html = f"<html><body>{text}</body></html>"
		result = ATFFormScraperProvider._parse(
			html, ffl_number="5-99-888-07-7L-12044", today=date(2026, 5, 4))
		self.assertEqual(result.licensee_name, "CROSSED RIFLES ARMORY, LLC")
		self.assertIsNone(result.licensee_dba)  # blank, NOT 'Premise Address: ...'
		self.assertEqual(result.address, "100 N MAGNOLIA AVE HUBBARD TX - 76648")

	def test_license_type_derived_from_ffl_number_segment_4(self):
		# Common license type codes
		self.assertEqual(_license_type_from_number("1-99-888-01-7L-12044"),
			"01 - Dealer in Firearms Other Than Destructive Devices")
		self.assertEqual(_license_type_from_number("1-99-888-07-XX-12345"),
			"07 - Manufacturer of Firearms Other Than Destructive Devices")
		self.assertEqual(_license_type_from_number("5-99-888-03-XX-99999"),
			"03 - Collector of Curios and Relics")
		# Unknown / malformed
		self.assertIsNone(_license_type_from_number("1-99-888-99-XX-12345"))  # 99 unknown
		self.assertIsNone(_license_type_from_number("not-an-ffl"))  # too few segments
		self.assertIsNone(_license_type_from_number(""))


class AddressParser(FrappeTestCase):
	"""ez_check._parse_address splits the ATF 'STREET [UNIT] CITY ST - ZIP'
	premise string. A secondary unit (UNIT/STE/APT/# …) that sits between the
	street and the city must land in its own `street2`, NOT get swept into the
	city (the bug that showed UNIT 103 inside the City field)."""

	def test_unit_after_street_type_goes_to_street2(self):
		r = ez_check._parse_address("100 MAIN ST UNIT 103 SPRINGFIELD NY - 10001")
		self.assertEqual(r["street"], "100 MAIN ST")
		self.assertEqual(r["street2"], "UNIT 103")
		self.assertEqual(r["city"], "SPRINGFIELD")
		self.assertEqual(r["state"], "NY")
		self.assertEqual(r["zip"], "10001")

	def test_no_unit_leaves_street2_empty(self):
		r = ez_check._parse_address("100 N MAGNOLIA AVE HUBBARD TX - 76648")
		self.assertEqual(r["street"], "100 N MAGNOLIA AVE")
		self.assertEqual(r.get("street2", ""), "")
		self.assertEqual(r["city"], "HUBBARD")

	def test_suite_designator(self):
		r = ez_check._parse_address("12 OAK ST STE 5 DALLAS TX - 75001")
		self.assertEqual(r["street"], "12 OAK ST")
		self.assertEqual(r["street2"], "STE 5")
		self.assertEqual(r["city"], "DALLAS")

	def test_pound_designator_combined_token(self):
		r = ez_check._parse_address("5 ELM RD #2 RENO NV - 89500")
		self.assertEqual(r["street"], "5 ELM RD")
		self.assertEqual(r["street2"], "#2")
		self.assertEqual(r["city"], "RENO")

	def test_multi_word_city_with_unit(self):
		r = ez_check._parse_address("10 BAY AVE APT 4 GROSSE POINTE MI - 48230")
		self.assertEqual(r["street"], "10 BAY AVE")
		self.assertEqual(r["street2"], "APT 4")
		self.assertEqual(r["city"], "GROSSE POINTE")

	def test_texas_fm_road_not_mistaken_for_unit(self):
		# "FM 936" is the road; no unit. City must stay clean, street2 empty.
		r = ez_check._parse_address("2721 FM 936 HUBBARD TX - 76648")
		self.assertEqual(r["street"], "2721 FM 936")
		self.assertEqual(r.get("street2", ""), "")
		self.assertEqual(r["city"], "HUBBARD")

	def test_city_named_like_designator_not_split(self):
		# 'KEY WEST' is a city, not a 'KEY' unit. A designator word with no unit
		# identifier after it must NOT trigger a split.
		r = ez_check._parse_address("100 OCEAN DR KEY WEST FL - 33040")
		self.assertEqual(r["street"], "100 OCEAN DR")
		self.assertEqual(r.get("street2", ""), "")
		self.assertEqual(r["city"], "KEY WEST")

	def test_unmatched_format_falls_back_to_street(self):
		# No ' - ZIP' tail → whole string preserved as street, no crash.
		r = ez_check._parse_address("123 MAIN ST, ANYTOWN, TX 75001")
		self.assertEqual(r["street"], "123 MAIN ST, ANYTOWN, TX 75001")
		self.assertEqual(r.get("street2", ""), "")


class CacheLayer(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Sane TTL + scraper provider — RESTORED afterwards: this used to flip the
		# shared dev site's provider switch off "Data Service" on every test run (see
		# site_fixtures.snapshot_single_values).
		from ffl_integrations.tests.site_fixtures import snapshot_single_values
		cls.addClassCleanup(snapshot_single_values(
			"FFL Settings", ("live_check_cache_ttl_minutes", "live_check_provider")))
		frappe.db.set_single_value("FFL Settings", "live_check_cache_ttl_minutes", 60)
		frappe.db.set_single_value("FFL Settings", "live_check_provider", "ATF Form Scraper")

	def setUp(self):
		# Clean any test FFL row.
		if frappe.db.exists("ATF FFL Record", "1-99-888-01-XX-12345"):
			frappe.db.delete("ATF FFL Record", {"ffl_number": "1-99-888-01-XX-12345"})

	def test_cache_miss_calls_provider_and_stores(self):
		stub = ez_check.EZCheckResult(
			ffl_number="1-99-888-01-XX-12345", found=True, status="Verified",
			licensee_name="SMITH JOHN", expiry_date=date(2028, 12, 31),
		)
		with patch.object(ATFFormScraperProvider, "verify", return_value=stub) as mocked:
			r = ez_check.verify("1-99-888-01-XX-12345")
		self.assertEqual(r.status, "Verified")
		self.assertEqual(mocked.call_count, 1)
		self.assertTrue(frappe.db.exists("ATF FFL Record", "1-99-888-01-XX-12345"))

	def test_cache_hit_within_ttl_skips_provider(self):
		# Pre-seed cache with a fresh live_verified_at.
		frappe.get_doc({
			"doctype": "ATF FFL Record",
			"ffl_number": "1-99-888-01-XX-12345",
			"licensee_name": "Cached Name",
			"loaded_from": "ez-check-live",
			"loaded_at": now_datetime(),
			"live_verified_at": now_datetime(),
		}).insert(ignore_permissions=True)

		with patch.object(ATFFormScraperProvider, "verify") as mocked:
			r = ez_check.verify("1-99-888-01-XX-12345")
		self.assertEqual(mocked.call_count, 0)
		self.assertEqual(r.licensee_name, "Cached Name")

	def test_cache_miss_outside_ttl_re_fetches(self):
		# Pre-seed cache with a stale live_verified_at (2h old, TTL 60min).
		frappe.get_doc({
			"doctype": "ATF FFL Record",
			"ffl_number": "1-99-888-01-XX-12345",
			"licensee_name": "Stale Name",
			"loaded_from": "ez-check-live",
			"loaded_at": now_datetime() - timedelta(hours=2),
			"live_verified_at": now_datetime() - timedelta(hours=2),
		}).insert(ignore_permissions=True)

		stub = ez_check.EZCheckResult(
			ffl_number="1-99-888-01-XX-12345", found=True, status="Verified",
			licensee_name="Fresh Name", expiry_date=date(2028, 12, 31),
		)
		with patch.object(ATFFormScraperProvider, "verify", return_value=stub) as mocked:
			r = ez_check.verify("1-99-888-01-XX-12345")
		self.assertEqual(mocked.call_count, 1)
		self.assertEqual(r.licensee_name, "Fresh Name")

	def test_provider_failure_falls_back_to_cache(self):
		# Pre-seed cache (any age).
		frappe.get_doc({
			"doctype": "ATF FFL Record",
			"ffl_number": "1-99-888-01-XX-12345",
			"licensee_name": "Cached",
			"loaded_from": "csv-bulk",
			"loaded_at": now_datetime() - timedelta(days=10),
		}).insert(ignore_permissions=True)

		def boom(*_a, **_k):
			raise ez_check.EZCheckUnavailable("ATF down")

		with patch.object(ATFFormScraperProvider, "verify", side_effect=boom):
			r = ez_check.verify("1-99-888-01-XX-12345", force_live=True)
		self.assertTrue(r.found)
		self.assertEqual(r.licensee_name, "Cached")
		self.assertEqual(r.status, "Failed")  # no expiry on file: nothing says it is valid

	def test_a_delisted_license_is_not_verified_by_the_library(self):
		"""Supplier Quick Entry copies this status: an outage must not turn it green."""
		frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": "1-99-888-01-XX-12345",
			"licensee_name": "Cached", "expiry_date": date(2029, 1, 31), "loaded_from": "manual",
			"loaded_at": now_datetime()}).insert(ignore_permissions=True)
		missing = ez_check.EZCheckResult(ffl_number="1-99-888-01-XX-12345", found=False, status="NotFound")
		with patch.object(ATFFormScraperProvider, "verify", return_value=missing):
			ez_check.verify("1-99-888-01-XX-12345", force_live=True)
		with patch.object(ATFFormScraperProvider, "verify", side_effect=ez_check.EZCheckUnavailable("ATF down")):
			out = ez_check.lookup_and_create("1-99-888-01-XX-12345")
		self.assertEqual(out["status"], "Failed")

	def test_with_live_checks_off_the_lookup_says_which_setting(self):
		self.addCleanup(frappe.db.set_single_value, "FFL Settings", "live_check_provider", "ATF Form Scraper")
		frappe.db.set_single_value("FFL Settings", "live_check_provider", "Manual Only")
		with self.assertRaises(frappe.ValidationError) as ctx:
			ez_check.lookup_and_create("1-99-888-01-XX-12399")
		said = str(ctx.exception)
		self.assertIn("Provider in FFL Settings is Manual Only", said)
		self.assertEqual(said.count(":"), 1)

	def test_unit_address_split_into_street2_on_store(self):
		"""End-to-end store path: a premise with a secondary unit caches street2
		separately and a clean city — not 'UNIT 103' swept into City."""
		stub = ez_check.EZCheckResult(
			ffl_number="1-99-888-01-XX-12345", found=True, status="Verified",
			licensee_name="BANG INC", expiry_date=date(2028, 12, 31),
			address="100 MAIN ST UNIT 103 SPRINGFIELD NY - 10001",
		)
		with patch.object(ATFFormScraperProvider, "verify", return_value=stub):
			ez_check.verify("1-99-888-01-XX-12345", force_live=True)
		row = frappe.db.get_value(
			"ATF FFL Record", "1-99-888-01-XX-12345",
			["street", "street2", "city"], as_dict=True)
		self.assertEqual(row.street, "100 MAIN ST")
		self.assertEqual(row.street2, "UNIT 103")
		self.assertEqual(row.city, "SPRINGFIELD")

	def test_an_address_split_by_hand_survives_the_next_check_until_the_dealer_moves(self):
		number = "1-99-888-01-XX-12345"

		def check(address):
			stub = ez_check.EZCheckResult(ffl_number=number, found=True, status="Verified",
				licensee_name="BANG INC", expiry_date=date(2028, 12, 31), address=address)
			with patch.object(ATFFormScraperProvider, "verify", return_value=stub):
				ez_check.verify(number, force_live=True)
			return frappe.db.get_value("ATF FFL Record", number, ["street", "city", "state", "zip"])

		line = "123 MAIN ST, ANYTOWN, TX 75001"
		self.assertEqual(check(line), (line, "", "", ""))
		frappe.db.set_value("ATF FFL Record", number,
			{"street": "123 Main St", "city": "Anytown", "state": "TX", "zip": "75001"})
		self.assertEqual(check(line), ("123 Main St", "Anytown", "TX", "75001"))
		for moved in ("9 OAK RD, ANYTOWN, TX 75001", "1123 MAIN ST, ANYTOWN, TX 75001",
				"123 MAIN ST, STE 9, ANYTOWN, TX 75001"):
			frappe.db.set_value("ATF FFL Record", number,
				{"street": "123 Main St", "city": "Anytown", "state": "TX", "zip": "75001"})
			self.assertEqual(check(moved), (moved, "", "", ""), "never the old premises")
		self.assertEqual(check("9 OAK RD ANYTOWN TX - 75001"), ("9 OAK RD", "ANYTOWN", "TX", "75001"))

	def test_lookup_and_create_returns_summary_dict(self):
		"""The list-view "+ Lookup by FFL #" wrapper returns a JSON summary
		and upserts the row."""
		stub = ez_check.EZCheckResult(
			ffl_number="1-99-888-01-XX-12345", found=True, status="Verified",
			licensee_name="SMITH JOHN", expiry_date=date(2028, 12, 31),
			address="123 Main, Anytown, IL 60000",
		)
		with patch.object(ATFFormScraperProvider, "verify", return_value=stub):
			out = ez_check.lookup_and_create("1-99-888-01-XX-12345")
		self.assertTrue(out["ok"])
		self.assertEqual(out["status"], "Verified")
		self.assertIsNone(out["error"])
		self.assertEqual(out["name"], "1-99-888-01-XX-12345")
		self.assertEqual(out["licensee_name"], "SMITH JOHN")
		self.assertEqual(out["expiry_date"], "2028-12-31")
		self.assertTrue(frappe.db.exists("ATF FFL Record", "1-99-888-01-XX-12345"))

	def test_lookup_and_create_rejects_obvious_garbage(self):
		"""<9 digits → rejected before hitting the provider."""
		with patch.object(ATFFormScraperProvider, "verify") as mocked:
			with self.assertRaises(frappe.ValidationError):
				ez_check.lookup_and_create("not-an-ffl")
		self.assertEqual(mocked.call_count, 0)

	def test_lookup_and_create_throws_on_not_found(self):
		stub = ez_check.EZCheckResult(
			ffl_number="9-99-999-99-9X-99999", found=False, status="NotFound",
		)
		with patch.object(ATFFormScraperProvider, "verify", return_value=stub):
			with self.assertRaises(frappe.ValidationError):
				ez_check.lookup_and_create("9-99-999-99-9X-99999")


class NotFoundKeepsRecord(FrappeTestCase):
	"""A NotFound from EZ Check must not blank the ATF FFL Record. Type 03
	collectors are never in EZ Check, so their hand-entered rows stay as they
	are; a dealer that dropped out keeps name/address but loses its expiry so
	atf_record_block refuses to ship to it; an unknown number inserts nothing."""

	CR = "5-99-888-03-XX-54321"
	DEALER = "1-99-888-01-XX-54321"
	UNKNOWN = "9-99-999-01-9X-54321"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_integrations.tests.site_fixtures import snapshot_single_values
		cls.addClassCleanup(snapshot_single_values("FFL Settings", ("live_check_provider",)))
		frappe.db.set_single_value("FFL Settings", "live_check_provider", "ATF Form Scraper")

	def setUp(self):
		frappe.db.delete("ATF FFL Record", {"ffl_number": ("in", [self.CR, self.DEALER, self.UNKNOWN])})
		for ffl in (self.CR, self.DEALER):
			frappe.get_doc({
				"doctype": "ATF FFL Record",
				"ffl_number": ffl,
				"licensee_name": "KEEP ME",
				"street": "1 MAIN ST",
				"city": "AUSTIN",
				"state": "TX",
				"zip": "78701",
				"expiry_date": date(2029, 1, 31),
				"loaded_from": "manual",
				"loaded_at": now_datetime(),
			}).insert(ignore_permissions=True)

	def _not_found(self, ffl):
		stub = ez_check.EZCheckResult(ffl_number=ffl, found=False, status="NotFound")
		return patch.object(ATFFormScraperProvider, "verify", return_value=stub)

	def test_cr_record_untouched(self):
		with self._not_found(self.CR):
			r = ez_check.verify(self.CR, force_live=True)
		self.assertFalse(r.found)
		row = frappe.db.get_value("ATF FFL Record", self.CR,
			["licensee_name", "street", "state", "expiry_date"], as_dict=True)
		self.assertEqual(row.licensee_name, "KEEP ME")
		self.assertEqual(row.street, "1 MAIN ST")
		self.assertEqual(row.state, "TX")
		self.assertEqual(row.expiry_date, date(2029, 1, 31))

	def test_dealer_keeps_name_but_expiry_voided_and_blocked(self):
		from ffl_core.compliance.dealer_transfer import FFL_BLOCK_EXPIRED, atf_record_block
		self.assertIsNone(atf_record_block(self.DEALER))
		with self._not_found(self.DEALER):
			ez_check.verify(self.DEALER, force_live=True)
		row = frappe.db.get_value("ATF FFL Record", self.DEALER,
			["licensee_name", "street", "expiry_date"], as_dict=True)
		self.assertEqual(row.licensee_name, "KEEP ME")
		self.assertEqual(row.street, "1 MAIN ST")
		self.assertIsNone(row.expiry_date)
		self.assertEqual(atf_record_block(self.DEALER)[0], FFL_BLOCK_EXPIRED)

	def test_unknown_number_inserts_nothing(self):
		with self._not_found(self.UNKNOWN):
			with self.assertRaises(frappe.ValidationError):
				ez_check.lookup_and_create(self.UNKNOWN)
		self.assertFalse(frappe.db.exists("ATF FFL Record", self.UNKNOWN))

	def _atf_answers(self, html):
		"""The real provider and parser, with only the outbound POST answered."""
		response = Mock(status_code=200, text=html)
		return patch("ffl_integrations.atf.scraper.requests.post", return_value=response)

	def test_unreadable_page_keeps_dealer_expiry_and_shipping_open(self):
		from ffl_core.compliance.dealer_transfer import atf_record_block
		with self._atf_answers(MAINTENANCE_PAGE):
			r = ez_check.verify(self.DEALER, force_live=True)
		self.assertTrue(r.found)   # the cached row answers
		self.assertEqual(frappe.db.get_value("ATF FFL Record", self.DEALER, "expiry_date"),
			date(2029, 1, 31))
		self.assertIsNone(atf_record_block(self.DEALER))

	def test_unreadable_expiry_keeps_dealer_expiry_and_shipping_open(self):
		from ffl_core.compliance.dealer_transfer import atf_record_block
		html = _fixture("ez_check_verified.html").replace("12/31/2028", "December 31, 2028")
		with self._atf_answers(html):
			ez_check.verify(self.DEALER, force_live=True)
		self.assertEqual(frappe.db.get_value("ATF FFL Record", self.DEALER, "expiry_date"),
			date(2029, 1, 31))
		self.assertIsNone(atf_record_block(self.DEALER))

	def test_unreadable_page_with_no_record_is_unavailable(self):
		with self._atf_answers(MAINTENANCE_PAGE), self.assertRaises(ez_check.EZCheckUnavailable):
			ez_check.verify(self.UNKNOWN, force_live=True)
		self.assertFalse(frappe.db.exists("ATF FFL Record", self.UNKNOWN))

	def _atf_echoes(self, echoed):
		# The name stays KEEP ME: a found answer is committed to the dealer's row,
		# and a stray "SMITH JOHN" left on this site would join other modules'
		# name searches on the next run.
		html = _fixture("ez_check_verified.html").replace("1-99-888-01-XX-12345", echoed)
		return self._atf_answers(html.replace("SMITH JOHN", "KEEP ME"))

	def test_forged_county_creates_no_record(self):
		forged = "1-99-887-01-XX-12345"   # the page shows 1-99-888-01-XX-12345
		frappe.db.delete("ATF FFL Record", {"ffl_number": forged})
		with self._atf_answers(_fixture("ez_check_verified.html")):
			with self.assertRaises(frappe.ValidationError):
				ez_check.lookup_and_create(forged)
		self.assertFalse(frappe.db.exists("ATF FFL Record", forged))

	def test_type_mismatch_with_the_echo_voids_dealer_expiry(self):
		from ffl_core.compliance.dealer_transfer import FFL_BLOCK_EXPIRED, atf_record_block
		with self._atf_echoes("1-99-888-07-XX-54321"):
			r = ez_check.verify(self.DEALER, force_live=True)
		self.assertEqual((r.found, r.status), (False, "NotFound"))
		row = frappe.db.get_value("ATF FFL Record", self.DEALER,
			["licensee_name", "expiry_date"], as_dict=True)
		self.assertEqual(row.licensee_name, "KEEP ME")
		self.assertIsNone(row.expiry_date)
		self.assertEqual(atf_record_block(self.DEALER)[0], FFL_BLOCK_EXPIRED)

	def test_other_expiration_code_refreshes_the_submitted_record(self):
		echoed = "1-99-888-01-9D-54321"
		frappe.db.delete("ATF FFL Record", {"ffl_number": echoed})
		with self._atf_echoes(echoed):
			r = ez_check.verify(self.DEALER, force_live=True)
		self.assertEqual((r.found, r.ffl_number), (True, self.DEALER))
		self.assertEqual(frappe.db.get_value("ATF FFL Record", self.DEALER, "expiry_date"),
			date(2028, 12, 31))
		self.assertFalse(frappe.db.exists("ATF FFL Record", echoed))

	def test_atf_not_found_page_still_voids_dealer_expiry(self):
		with self._atf_answers(_fixture("ez_check_not_found.html")):
			r = ez_check.verify(self.DEALER, force_live=True)
		self.assertEqual(r.status, "NotFound")
		self.assertIsNone(frappe.db.get_value("ATF FFL Record", self.DEALER, "expiry_date"))


class VerifyDuringAnOutage(FrappeTestCase):
	"""Verify FFL with the ATF out of reach says nothing about the licence: it must
	never end as "Verified", whatever the library still holds. The real provider and
	the real records; only the outbound POST is answered."""

	DEALER = "1-99-888-01-XX-65432"
	COLLECTOR = "5-99-888-03-XX-65432"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_integrations.tests.site_fixtures import snapshot_single_values
		cls.addClassCleanup(snapshot_single_values("FFL Settings", ("live_check_provider", "own_ffl_license")))
		frappe.db.set_single_value("FFL Settings", "live_check_provider", "ATF Form Scraper")

	def setUp(self):
		frappe.db.delete("ATF FFL Record", {"ffl_number": ("in", [self.DEALER, self.COLLECTOR])})
		for ffl in (self.DEALER, self.COLLECTOR):
			frappe.get_doc({"doctype": "ATF FFL Record", "ffl_number": ffl, "licensee_name": "KEEP ME",
				"street": "1 MAIN ST", "city": "AUSTIN", "state": "TX", "zip": "78701",
				"expiry_date": date(2029, 1, 31), "loaded_from": "manual", "loaded_at": now_datetime(),
			}).insert(ignore_permissions=True)

	def _customer(self, ffl_number):
		"""The dealer customer of this licence, as a good check left it."""
		name = frappe.db.get_value("Customer", {"ffl_number": ffl_number}) or frappe.get_doc({
			"doctype": "Customer", "customer_name": f"_EZ {ffl_number}", "customer_group": "Individual",
			"territory": "All Territories", "is_ffl_dealer": 1, "ffl_number": ffl_number,
		}).insert(ignore_permissions=True).name
		frappe.db.set_value("Customer", name, {"ez_check_status": "Verified",
			"ffl_expiry_date": date(2029, 1, 31)}, update_modified=False)
		return name

	def _verify(self, customer, **atf):
		from ffl_integrations.atf.ez_check_api import verify_customer_ffl
		with patch("ffl_integrations.atf.scraper.requests.post", **atf):
			out = verify_customer_ffl(customer)
		return out, frappe.db.get_value("Customer", customer, ["is_ffl_dealer", "ffl_number", "ez_check_status",
			"ffl_expiry_date"], as_dict=True)

	DOWN = {"side_effect": requests.ConnectionError("down")}
	NOT_LISTED = {"return_value": Mock(status_code=200, text=_fixture("ez_check_not_found.html"))}

	def test_an_outage_is_failed_with_the_reason_and_keeps_the_expiry(self):
		out, row = self._verify(self._customer(self.DEALER), **self.DOWN)
		self.assertEqual((out["status"], row.ez_check_status), ("Failed", "Failed"))
		self.assertIn("down", out["error"])
		self.assertEqual(row.ffl_expiry_date, date(2029, 1, 31))

	def test_a_delisted_dealer_stays_blocked_when_the_next_check_gets_no_answer(self):
		from ffl_core.compliance.dealer_transfer import customer_ffl_shippable
		customer = self._customer(self.DEALER)
		self.assertTrue(customer_ffl_shippable(frappe.db.get_value("Customer", customer,
			["ffl_number", "ez_check_status", "ffl_expiry_date"], as_dict=True))[0])
		out, row = self._verify(customer, **self.NOT_LISTED)
		self.assertIsNone(out["error"])
		self.assertIsNone(row.ffl_expiry_date)
		for _again in range(2):
			_out, row = self._verify(customer, **self.DOWN)
			self.assertEqual(row.ez_check_status, "Failed")
			self.assertFalse(customer_ffl_shippable(row)[0])

	def test_a_collectors_expiry_survives_not_being_listed(self):
		"""The ATF directory lists no Type 03, so a miss is no news about the licence."""
		_out, row = self._verify(self._customer(self.COLLECTOR), **self.NOT_LISTED)
		self.assertEqual((row.ez_check_status, row.ffl_expiry_date), ("Failed", date(2029, 1, 31)))

	def test_a_lookup_by_number_says_that_nobody_answered(self):
		"""The New Supplier dialog stamps this status on the supplier; name and address still fill in."""
		frappe.db.set_value("ATF FFL Record", self.DEALER, "expiry_date", None)  # delisted by an earlier check
		with patch("ffl_integrations.atf.scraper.requests.post", **self.DOWN):
			out = ez_check.lookup_and_create(self.DEALER)
		self.assertEqual((out["ok"], out["status"], out["name"], out["licensee_name"], out["city"]),
			(True, "Failed", self.DEALER, "KEEP ME", "AUSTIN"))
		self.assertIn("down", out["error"])

	def test_the_stores_own_licence_check_reports_the_outage(self):
		from ffl_integrations.atf.ez_check_api import verify_own_ffl
		frappe.db.set_single_value("FFL Settings", "own_ffl_license", self.DEALER)
		with patch("ffl_integrations.atf.scraper.requests.post", **self.DOWN):
			out = verify_own_ffl()
		self.assertEqual((out["ok"], out["status"]), (False, "Failed"))
		self.assertIn("down", out["error"])

	def test_re_verify_all_counts_an_unanswered_row_as_failed(self):
		with answer_only("frappe.get_all", doctype_is("ATF FFL Record"), return_value=[self.DEALER]), \
				patch("ffl_integrations.atf.scraper.requests.post", **self.DOWN):
			out = ez_check.re_verify_all()
		self.assertEqual((out["updated"], out["failed"], out["total"]), (0, 1, 1))
		self.assertIn(self.DEALER, out["errors"][0])

	def test_re_verify_all_over_the_web_is_queued_once_and_answers_at_once(self):
		total = frappe.db.count("ATF FFL Record")
		with patch.object(frappe.local, "request", frappe._dict(method="POST"), create=True), \
				patch("frappe.enqueue", side_effect=[object(), None]) as enqueue, \
				patch("ffl_integrations.atf.scraper.requests.post") as atf:
			first, while_it_runs = ez_check.re_verify_all(), ez_check.re_verify_all()
		atf.assert_not_called()
		self.assertEqual(first, {"queued": True, "total": total})
		self.assertEqual(while_it_runs, {"queued": False, "total": total})
		for call in enqueue.call_args_list:
			self.assertIs(frappe.get_attr(call.args[0]), ez_check.run_re_verify_all)
			self.assertEqual((call.kwargs["queue"], call.kwargs["job_id"], call.kwargs["deduplicate"]),
				("long", ez_check.REVERIFY_JOB, True))
			self.assertEqual(call.kwargs["started_by"], frappe.session.user)

	def test_the_queued_run_tells_who_started_it_how_it_went(self):
		with answer_only("frappe.get_all", doctype_is("ATF FFL Record"), return_value=[self.DEALER, self.COLLECTOR]), \
				patch("ffl_integrations.atf.scraper.requests.post",
					side_effect=[self.NOT_LISTED["return_value"], requests.ConnectionError("down")]):
			ez_check.run_re_verify_all(started_by="Administrator")
		note = frappe.get_last_doc("Notification Log", {"for_user": "Administrator"})
		self.assertEqual(note.subject, "FFL check done. Updated: 0. Not listed by ATF: 1. No answer: 1.")
		self.assertIn(self.COLLECTOR, note.email_content)
		self.assertNotIn(self.DEALER, note.email_content)
