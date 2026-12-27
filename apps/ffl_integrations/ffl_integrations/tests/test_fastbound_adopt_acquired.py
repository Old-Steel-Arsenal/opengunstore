"""Adopt-on-'already acquired' for the FastBound acquisition push.

When a firearm's serial is already in the FastBound book (entered directly in
FastBound, or a prior push that committed but lost the id), CreateAndCommit 400s
`<gun> has already been acquired` and the record stays stuck forever. The push
must instead ADOPT the existing FastBound item — resolve it live by serial,
take its id (+ parent acquisition id) and mark our record synced — so the bound
book and our mirror agree without a duplicate.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_integrations.fastbound.client import (
	FastBoundClient,
	FastBoundConfig,
	FastBoundError,
)
from ffl_integrations.fastbound import tasks
from ffl_integrations.tests.fastbound_stub import FastBoundStub


class FBAdoptAcquired(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		cls.company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")
		s = frappe.get_single("FastBound Settings")
		if not s.account_num:
			s.account_num = "TEST-ACC"
			s.flags.ignore_permissions = True
			s.save()

	def _client(self) -> FastBoundClient:
		cfg = FastBoundConfig(
			account_num="T", api_key="k", base_url="https://fb.test",
			api_version="1.0", audit_user="a@test", timeout=5,
		)
		return FastBoundClient(cfg, session=object())

	def test_find_item_by_serial_returns_live_match(self):
		"""Resolve the in-stock FastBound item for a serial (client-side verify, in
		case FastBound ignores the ?serial= filter like it does ?fflNumber=)."""
		client = self._client()
		pages = [{"items": [
			{"id": "it-1", "serial": "865829", "disposed": False, "deleted": False},
			{"id": "it-2", "serial": "999999", "disposed": False, "deleted": False},
		]}]
		with patch.object(client, "_request", side_effect=pages):
			found = client.find_item_by_serial("865829")
		self.assertEqual(found["id"], "it-1")

	def test_find_item_by_serial_prefers_in_stock_over_disposed(self):
		"""A re-acquired serial can have an old disposed item AND a current one;
		adopt the in-stock (non-disposed) one, unambiguously."""
		client = self._client()
		pages = [{"items": [
			{"id": "old", "serial": "865829", "disposed": True, "deleted": False},
			{"id": "new", "serial": "865829", "disposed": False, "deleted": False},
		]}]
		with patch.object(client, "_request", side_effect=pages):
			found = client.find_item_by_serial("865829")
		self.assertEqual(found["id"], "new")

	def test_find_item_by_serial_ambiguous_raises(self):
		"""Two in-stock items with the same serial is ambiguous — don't guess."""
		client = self._client()
		pages = [{"items": [
			{"id": "a", "serial": "865829", "disposed": False},
			{"id": "b", "serial": "865829", "disposed": False},
		]}]
		with patch.object(client, "_request", side_effect=pages):
			with self.assertRaises(FastBoundError):
				client.find_item_by_serial("865829")

	def _ffl_dealer_acquisition(self, serial: str) -> str:
		from ffl_core.acquisition import record_firearm_acquisition
		code = "ADOPT-ITEM"
		if not frappe.db.exists("Item", code):
			frappe.get_doc({
				"doctype": "Item", "item_code": code, "item_name": code,
				"item_group": "Rifle", "stock_uom": "Nos",
				"is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1,
			}).insert(ignore_permissions=True)
		return record_firearm_acquisition(
			item_code=code, serial=serial,
			source_type="FFL Dealer", source_name="CIVILIAN MARKSMANSHIP PROGRAM",
			source_ffl="1-99-888-07-7M-10282",
			cost=1263.6, company=self.__class__.company,
		)

	def test_push_adopts_existing_item_when_already_acquired(self):
		"""CreateAndCommit 400s 'already been acquired' (serial entered directly in
		FastBound). The push adopts the live item + its acquisition id instead of
		failing — returning the same shape a fresh push would, so the task stamps
		fastbound_id + Serial No.fastbound_item_id and clears the error."""
		a = self._ffl_dealer_acquisition("865829")
		doc = frappe.get_doc("FFL Acquisition", a)
		client = self._client()
		err = FastBoundError(
			'POST Acquisitions/CreateAndCommit → 400: {"errors":[{"message":'
			'"ITHACA GUN CO, INC. M1911A1 U.S.ARMY Pistol .45 ACP/Auto 865829 '
			'has already been acquired."}]}',
			status_code=400,
		)
		with patch.object(client, "_resolve_existing_contact_id", return_value=None), \
				patch.object(client, "find_item_by_serial",
					return_value={"id": "it-865829", "serial": "865829", "disposed": False, "deleted": False}), \
				patch.object(client, "find_acquisition_id_by_item", return_value="acq-xyz"), \
				patch.object(client, "_request", side_effect=err):
			result = client.post_acquisition(doc)
		self.assertEqual(result["acquisitionId"], "acq-xyz")
		self.assertEqual(result["items"], [{"fbItemId": "it-865829", "serial": "865829"}])

	def test_record_acquisition_push_stamps_acquisition_and_serials(self):
		"""The one write-back both push paths (async task + Receive Goods sync push)
		share: fastbound_id/synced_at/cleared error on the acquisition, and the FB
		item id on each returned Serial No that exists — unknown serials and items
		without an fbItemId are skipped, never invented."""
		from ffl_integrations.fastbound.tasks import _record_acquisition_push
		serial = "REC-PUSH-1"
		a = self._ffl_dealer_acquisition(serial)
		if not frappe.db.exists("Serial No", serial):
			frappe.get_doc({"doctype": "Serial No", "serial_no": serial,
				"item_code": "ADOPT-ITEM"}).insert(ignore_permissions=True)
		frappe.db.set_value("FFL Acquisition", a, "fastbound_sync_error", "old error")
		_record_acquisition_push(a, {"acquisitionId": "acq-rec-1", "items": [
			{"serial": serial, "fbItemId": "it-rec-1"},
			{"serial": "REC-PUSH-NOT-A-SERIAL", "fbItemId": "it-ghost"},
			{"serial": serial, "fbItemId": None},
		]})
		row = frappe.db.get_value("FFL Acquisition", a,
			["fastbound_id", "fastbound_synced_at", "fastbound_sync_error"], as_dict=True)
		self.assertEqual(row.fastbound_id, "acq-rec-1")
		self.assertTrue(row.fastbound_synced_at)
		self.assertFalse(row.fastbound_sync_error)
		self.assertEqual(frappe.db.get_value("Serial No", serial, "fastbound_item_id"), "it-rec-1")
		self.assertFalse(frappe.db.exists("Serial No", "REC-PUSH-NOT-A-SERIAL"))

	def test_adopt_raises_when_no_item_found(self):
		"""'Already acquired' but no item resolves — fail loudly (don't silently
		mark synced with nothing behind it)."""
		a = self._ffl_dealer_acquisition("NOITEM1")
		doc = frappe.get_doc("FFL Acquisition", a)
		client = self._client()
		err = FastBoundError('400: {"errors":[{"message":"x NOITEM1 has already been acquired."}]}',
			status_code=400)
		with patch.object(client, "_resolve_existing_contact_id", return_value=None), \
				patch.object(client, "find_item_by_serial", return_value=None), \
				patch.object(client, "_request", side_effect=err):
			with self.assertRaises(FastBoundError):
				client.post_acquisition(doc)

	def test_adopt_raises_when_existing_item_is_disposed(self):
		"""'Already acquired' but the matching item is DISPOSED — don't re-stock a
		sold gun; needs a human."""
		a = self._ffl_dealer_acquisition("DISPSN1")
		doc = frappe.get_doc("FFL Acquisition", a)
		client = self._client()
		err = FastBoundError('400: {"errors":[{"message":"x DISPSN1 has already been acquired."}]}',
			status_code=400)
		with patch.object(client, "_resolve_existing_contact_id", return_value=None), \
				patch.object(client, "find_item_by_serial",
					return_value={"id": "it-disp", "serial": "DISPSN1", "disposed": True}), \
				patch.object(client, "_request", side_effect=err):
			with self.assertRaises(FastBoundError):
				client.post_acquisition(doc)


class AdoptedEntryMatchesTheRecord(FrappeTestCase):
	"""FastBound keeps a committed acquisition for good, so an amendment (and a gun
	received again) always lands on the entry already there. That entry must end up
	saying what the POS says, or somebody must hear that it does not. Real records and
	the real client against a FastBound stub on 127.0.0.1."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		cls.company = frappe.db.get_value("Company", {"company_name": "FFL Test"}, "name")

	def _customer(self, name: str) -> str:
		if not frappe.db.exists("Customer", name):
			frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual",
				"customer_group": "Individual", "territory": "All Territories"}).insert(ignore_permissions=True)
		return name

	def _bought(self, serial: str, seller: str, cost: float, day: str, **over):
		"""A submitted private purchase of a gun the POS stocks."""
		from ffl_core.acquisition import record_firearm_acquisition
		code = "ADOPT-DETAIL-ITEM"
		if not frappe.db.exists("Item", code):
			frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": "Rifle",
				"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1}).insert(
				ignore_permissions=True)
		if not frappe.db.exists("Serial No", serial):
			frappe.get_doc({"doctype": "Serial No", "serial_no": serial, "item_code": code}).insert(
				ignore_permissions=True)
		return frappe.get_doc("FFL Acquisition", record_firearm_acquisition(**{
			"item_code": code, "serial": serial, "source_type": "Individual", "source_name": seller,
			"source_customer": self._customer(seller), "source_id_type": "Driver License",
			"source_id_number": "DL-1", "source_address": "1 Elm St, Springfield TX 75024",
			"cost": cost, "company": self.company, "acquisition_date": f"{day} 10:00:00", **over}))

	def _cancel(self, acq):
		"""Cancel it, and run the delete job the cancel queues."""
		acq.reload()
		acq.cancel()
		tasks.delete_acquisition_from_fastbound(acq.name, acq.fastbound_id, _commit=False)

	def _push(self, name: str):
		with patch("ffl_core.alerts.notify_staff") as bell:
			tasks.push_acquisition_to_fastbound(name, _commit=False)
		row = frappe.db.get_value("FFL Acquisition", name, ["fastbound_id", "fastbound_sync_error"], as_dict=True)
		comments = frappe.get_all("Comment", {"reference_doctype": "FFL Acquisition", "reference_name": name,
			"comment_type": "Comment"}, pluck="content")
		return row, comments, [c.args[2] for c in bell.call_args_list]

	def _amend(self, acq, **values):
		doc = frappe.copy_doc(acq, ignore_no_copy=False)  # as the desk's Amend does
		doc.update({"docstatus": 0, "amended_from": acq.name, **values})
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc

	def _book_says(self, fb) -> tuple:
		(item,) = fb.items.values()
		return (f"{item['acquire_FirstName']} {item['acquire_LastName']}", item["acquire_Date"][:10],
			float(item["cost"]), item["acquisitionType"])

	def test_an_amendment_rewrites_the_entry(self):
		with FastBoundStub() as fb:
			wrong = self._bought("ADOPT-AMEND-1", "Wrong Person", 100, "2026-12-01")
			self._push(wrong.name)
			self.assertEqual(self._book_says(fb), ("Wrong Person", "2026-12-01", 100, "Individual"))
			self._cancel(wrong)
			right = self._amend(wrong, source_name="Right Seller", source_customer=self._customer("Right Seller"),
				cost=350, acquisition_date="2026-12-05 10:00:00", transaction_type="Trade")

			fb.fail["PUT"] = 400  # the correction is refused: not synced, and retried daily
			row, _comments, _bells = self._push(right.name)
			self.assertFalse(row.fastbound_id)
			self.assertIn("before the amendment", row.fastbound_sync_error)
			self.assertIn(right.name, [r["name"] for r in tasks.unsynced_records() if not r["terminal"]])

			fb.fail.clear()
			row, comments, bells = self._push(right.name)
			self.assertEqual(self._book_says(fb), ("Right Seller", "2026-12-05", 350, "Trade"))
			self.assertTrue(row.fastbound_id)
			self.assertFalse(row.fastbound_sync_error)
			self.assertEqual((comments, bells), ([], []))

	def test_an_amended_address_that_the_book_keeps_is_told(self):
		"""The seller's contact is shared by every gun bought from them, so it is not rewritten from here."""
		with FastBoundStub() as fb:
			acq = self._bought("ADOPT-ADDR-1", "Pat Sampleton", 100, "2026-12-01",
				source_address="1 Wrong St, Springfield TX 75024")
			self._push(acq.name)
			self._cancel(acq)
			acq = self._amend(acq, source_address="99 Right Ave, Franklin TX 75025")
			row, comments, bells = self._push(acq.name)
			self.assertEqual(fb.sent("PUT", "Contacts"), [])
			self.assertTrue(row.fastbound_id)
			self.assertIn("address: 1 Wrong St, Springfield, TX, 75024 in FastBound, 99 Right Ave, Franklin, TX, 75025 here",
				comments[0])
			self.assertEqual(bells, [f"A&D book: FastBound has a different address for {acq.name}"])

			# Written another way, or not known here: no difference.
			(contact,) = fb.contacts
			contact.update(premiseAddress1="99 RIGHT AVE.", premiseCity="FRANKLIN", premiseZipCode="75025-1234")
			for address, state in (("99 Right Ave, Franklin TX 75025", "TX"), ("", "NV")):
				contact["premiseState"] = state
				self._cancel(acq)
				acq = self._amend(acq, source_address=address)
				row, comments, bells = self._push(acq.name)
				self.assertTrue(row.fastbound_id)
				self.assertEqual((comments, bells), ([], []), address)

	def test_an_amendment_keeps_the_types_a_person_set_in_fastbound(self):
		"""The POS does not know either type here. What FastBound got was a guess, corrected there by hand."""
		with FastBoundStub() as fb:
			acq = self._bought("ADOPT-TYPES-1", "Pat Sampleton", 100, "2026-12-01")
			self._push(acq.name)
			(item,) = fb.items.values()
			self.assertEqual((item["acquisitionType"], item["type"]), ("Individual", "Other Firearm"))
			item.update(acquisitionType="Trade", type="Rifle")
			self._cancel(acq)
			acq = self._amend(acq, cost=350)
			self._push(acq.name)
			self.assertEqual((item["acquisitionType"], item["type"], float(item["cost"])), ("Trade", "Rifle", 350))

	def test_an_amendment_corrects_a_type_that_came_from_the_pos(self):
		dealer = {"source_type": "FFL Dealer", "source_name": "EXAMPLE SUPPLY LLC", "source_customer": None,
			"source_ffl": "1-12-345-07-8K-99999"}
		for n, (picked, change, expected) in enumerate((
			(None, dealer, "FFL"),  # the default for a private seller, who was a dealer
			("Trade", {"transaction_type": None}, "Individual"),  # picked by mistake and cleared
			(None, {"transaction_type": "Trade"}, "Trade"),
		)):
			with FastBoundStub() as fb:
				acq = self._bought(f"ADOPT-TYPES-2{n}", "Pat Sampleton", 100, "2026-12-01", transaction_type=picked)
				self._push(acq.name)
				self._cancel(acq)
				acq = self._amend(acq, **change)
				self._push(acq.name)
				(item,) = fb.items.values()
				self.assertEqual(item["acquisitionType"], expected)

	def test_a_gun_received_again_with_other_details_is_told_not_overwritten(self):
		with FastBoundStub() as fb:
			first = self._bought("ADOPT-AGAIN-1", "Wrong Person", 100, "2026-12-01")
			self._push(first.name)
			self._cancel(first)
			again = self._bought("ADOPT-AGAIN-1", "Right Seller", 350, "2026-12-05")
			row, comments, bells = self._push(again.name)
			self.assertEqual(self._book_says(fb), ("Wrong Person", "2026-12-01", 100, "Individual"))
			self.assertEqual(fb.sent("PUT"), [])
		self.assertTrue(row.fastbound_id)
		self.assertIn("seller: Wrong Person in FastBound, Right Seller here", comments[0])
		self.assertEqual(bells,
			[f"A&D book: FastBound has a different seller, date, cost for {again.name}"])

	def test_an_entry_that_agrees_is_linked_in_silence(self):
		"""A push whose answer was lost, and a dealer whose licence was renewed since."""
		with FastBoundStub() as fb:
			dealer = {"source_type": "FFL Dealer", "source_name": "EXAMPLE SUPPLY LLC", "source_customer": None}
			acq = self._bought("ADOPT-SAME-1", "Pat Sampleton", 100, "2026-12-01", **dealer,
				source_ffl="1-12-345-07-8K-99999")
			self._push(acq.name)
			frappe.db.set_value("FFL Acquisition", acq.name, {"fastbound_id": "",
				"source_ffl": "1-12-345-07-9L-99999"}, update_modified=False)
			row, comments, bells = self._push(acq.name)
			self.assertEqual(len(fb.items), 1)
		self.assertTrue(row.fastbound_id)
		self.assertEqual((comments, bells), ([], []))


if __name__ == "__main__":
	unittest.main()
