"""Handing a custody gun back to its owner — the ONE exit for every firearm
this feature takes in, and until now the only path with no test at all.

``start_transfer_for_pos_invoice`` appends each gun row and lets
``set_missing_values()`` fill the warehouse, which yields the POS Profile's
warehouse — it never asked where the serial actually is. That was invisible
before 2026-07-20 because transfer guns sat in the sellable warehouse, so the
POS default happened to be right. Custody moved them to ``Customer Custody``,
and a POS Invoice line pointing at the wrong warehouse does not fail quietly:
this repo already carries the judgement, in manual_order.py's own note —

    "Ship each firearm from the warehouse its serial is actually in, not the
     POS profile default — otherwise update_stock 404s on the gun."

Create Order pins the row warehouse for exactly that reason. The POS transfer
flow did not. The failure would land at the counter, after the 4473 was already
started, with the customer standing there to collect their own property.

The 4473 kickoff itself is stubbed: this is about the invoice the function
builds, not about FastBound.
"""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase
from unittest.mock import patch


from ffl_core.setup import custody
from ffl_core.setup.transfer_fee import TRANSFER_FEE_ITEM
from ffl_core.warehouses import default_stock_warehouse, ensure_custody_warehouse

CUSTOMER = "TCH Transfer Owner"


class _CustodyTicketFixture(FrappeTestCase):
	ITEM = "TCH-CUSTODY-GLOCK"
	CUSTODY_SERIAL = "TCH-CUSTODY-SN-1"
	SELLABLE_SERIAL = "TCH-SELLABLE-SN-1"

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		custody.ensure()
		from ffl_core.setup.transfer_fee import ensure as ensure_fee
		ensure_fee()
		# The transfer POS invoice pays by card; ERPNext needs the "Credit Card"
		# MoP's company account, which a full serial run inherited from an earlier module.
		from ffl_integrations.tests.site_fixtures import ensure_credit_card_mop_account
		ensure_credit_card_mop_account()

		cls.company = (frappe.new_doc("POS Invoice").company
					   or frappe.db.get_single_value("Global Defaults", "default_company"))
		cls.sellable = default_stock_warehouse(cls.company)
		cls.custody_warehouse = ensure_custody_warehouse(cls.company)

		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc({
				"doctype": "Customer", "customer_name": CUSTOMER,
				"customer_type": "Individual",
			}).insert(ignore_permissions=True)
		if not frappe.db.exists("Item", cls.ITEM):
			frappe.get_doc({
				"doctype": "Item", "item_code": cls.ITEM, "item_name": cls.ITEM,
				"item_group": "Pistol", "stock_uom": "Nos", "is_stock_item": 1,
				"has_serial_no": 1, "serial_no_series": f"{cls.ITEM}-.####",
			}).insert(ignore_permissions=True)

	def _ensure_pos_opening(self) -> None:
		"""The session user's Open shift, started today, on a POS Profile of the test's own company: the transfer
		builds its invoice on the profile of the cashier's own Open shift. Made here rather than taken from the
		site: test_pos_close.py deletes every non-Closed opening entry, and a shift another module left Open for
		this user on another profile made ERPNext refuse a second one ('Cashier is currently assigned to another
		POS') — todays_pos_opening closes that one first.

		No profile and none could be made fails the test (ensure_pos_profile raises), never skips it: these tests
		guard a BLOCKER, a custody gun that cannot be handed back."""
		from ffl_core.tests.pos_opening import ensure_pos_profile, todays_pos_opening
		profile = ensure_pos_profile(self.company)
		self.assertEqual(
			tuple(frappe.db.get_value("POS Profile", profile, ["company", "disabled"]) or ()), (self.company, 0),
			"the handback regression guard needs an enabled POS Profile of the test's company")
		todays_pos_opening(self.company, profile)

	def setUp(self) -> None:
		super().setUp()
		self._ensure_pos_opening()
		for serial, warehouse, flag in (
				(self.CUSTODY_SERIAL, self.custody_warehouse, 1),
				(self.SELLABLE_SERIAL, self.sellable, 0)):
			if not frappe.db.exists("Serial No", serial):
				frappe.get_doc({
					"doctype": "Serial No", "serial_no": serial,
					"item_code": self.ITEM, "company": self.company,
				}).insert(ignore_permissions=True)
			frappe.db.set_value("Serial No", serial, {
				"warehouse": warehouse, "is_transfer_gun": flag, "status": "Active",
			}, update_modified=False)

	def _start(self, serial):
		"""Drive the real function; capture the invoice it built. The 4473
		kickoff is stubbed — FastBound is not what this is testing."""
		from ffl_integrations.fastbound import pos_4473

		captured = {}

		def _fake_kickoff(invoice_name, serial_map):
			captured["invoice"] = invoice_name
			return {"ok": True}

		with patch.object(pos_4473, "start_4473_for_pos_invoice", _fake_kickoff):
			pos_4473.start_transfer_for_pos_invoice(
				serials=[serial], fee_item=TRANSFER_FEE_ITEM, fee_amount=25,
				customer=CUSTOMER, pos_profile="")
		return frappe.get_doc("POS Invoice", captured["invoice"])

	def _gun_row(self, doc, serial):
		return next(r for r in doc.items if (r.serial_no or "").strip() == serial)



class ACustodyGunIsIssuedFromTheWarehouseItIsActuallyIn(_CustodyTicketFixture):

	def test_the_gun_row_is_issued_from_the_custody_warehouse(self):
		"""The regression guard: the row must name the warehouse the gun
		is actually in, not the POS profile's."""
		doc = self._start(self.CUSTODY_SERIAL)
		self.assertEqual(
			self._gun_row(doc, self.CUSTODY_SERIAL).warehouse, self.custody_warehouse)

	def test_the_gun_row_is_not_left_on_the_pos_profile_default(self):
		"""Stated separately because it is the actual failure: a row pointing at
		the sellable warehouse has no stock to issue, and update_stock 404s on a
		gun the store is physically holding."""
		doc = self._start(self.CUSTODY_SERIAL)
		self.assertNotEqual(
			self._gun_row(doc, self.CUSTODY_SERIAL).warehouse, self.sellable)

	def test_an_ordinary_gun_still_issues_from_its_own_warehouse(self):
		"""The control — the pin follows the serial, it is not a custody
		special case. A transfer of a gun sitting in normal stock (the shape
		every transfer had before this run) must still work."""
		doc = self._start(self.SELLABLE_SERIAL)
		self.assertEqual(
			self._gun_row(doc, self.SELLABLE_SERIAL).warehouse, self.sellable)

	def test_the_gun_is_still_handed_over_at_zero_and_only_the_fee_is_charged(self):
		"""The delivery half, at the invoice level: the customer already owns
		the gun, so the only thing with a price on this ticket is the service."""
		doc = self._start(self.CUSTODY_SERIAL)
		self.assertEqual(float(self._gun_row(doc, self.CUSTODY_SERIAL).rate), 0.0)
		fee_rows = [r for r in doc.items if r.item_code == TRANSFER_FEE_ITEM]
		self.assertEqual(len(fee_rows), 1)
		self.assertEqual(float(fee_rows[0].rate), 25.0)
		self.assertEqual(
			float(sum(r.amount for r in doc.items)), 25.0)

	def test_the_invoice_is_marked_as_a_customer_transfer(self):
		doc = self._start(self.CUSTODY_SERIAL)
		self.assertTrue(doc.is_ffl_transfer)


class ARegisterSaveCannotMoveACustodyGunOffItsShelf(_CustodyTicketFixture):
	"""The register re-points every line at its own warehouse whenever it saves a ticket
	(point_of_sale sets ``set_warehouse``, and the form's trigger copies it onto each row).
	A transfer ticket that the cashier then edits — a store gun added to the same ticket —
	came back with the customer's gun on the sellable warehouse, where it is not, and the
	ticket could no longer be completed with the 4473 done and the card charged. The
	server now puts a custody gun's line back on custody whatever the client sent."""

	def _register_resave(self, doc):
		"""What the register's save does to the lines: every row onto the profile's warehouse."""
		doc.set_warehouse = self.sellable
		for row in doc.items:
			row.warehouse = self.sellable
		doc.save(ignore_permissions=True)
		return frappe.get_doc("POS Invoice", doc.name)

	def test_a_resaved_custody_gun_line_is_back_on_custody(self):
		doc = self._register_resave(self._start(self.CUSTODY_SERIAL))
		self.assertEqual(self._gun_row(doc, self.CUSTODY_SERIAL).warehouse, self.custody_warehouse)

	def _pin(self, doc, warehouse):
		"""Every line onto *warehouse*, then the hook alone — no save, so ERPNext's own stock
		check cannot be what keeps a line where it is."""
		from ffl_core.custody import keep_custody_lines_on_custody
		for row in doc.items:
			row.warehouse = warehouse
		keep_custody_lines_on_custody(doc)
		return doc

	def test_a_gun_in_ordinary_stock_keeps_the_line_the_client_chose(self):
		"""Only custody is pinned: a store gun's line, even on the wrong warehouse, is left for
		ERPNext to refuse."""
		elsewhere = "TCH Elsewhere - Not A Real Warehouse"
		doc = self._pin(self._start(self.SELLABLE_SERIAL), elsewhere)
		self.assertEqual(self._gun_row(doc, self.SELLABLE_SERIAL).warehouse, elsewhere)

	def test_a_custody_gun_on_an_ordinary_ticket_is_not_pinned(self):
		"""Off a transfer ticket the pin would let a customer's gun be sold: the line stays on
		the sellable warehouse, where ERPNext finds no such serial and refuses."""
		doc = self._start(self.CUSTODY_SERIAL)
		doc.is_ffl_transfer = 0
		self._pin(doc, self.sellable)
		self.assertEqual(self._gun_row(doc, self.CUSTODY_SERIAL).warehouse, self.sellable)

	def test_the_fee_line_is_left_where_the_register_put_it(self):
		doc = self._register_resave(self._start(self.CUSTODY_SERIAL))
		fee = next(r for r in doc.items if r.item_code == TRANSFER_FEE_ITEM)
		self.assertEqual(fee.warehouse, self.sellable)


class TheDialogOfATransferTicket(_CustodyTicketFixture):
	ITEM = "TCH-DIALOG-GLOCK"   # guns no other test has parked on a ticket
	CUSTODY_SERIAL = "TCH-DIALOG-SN-1"
	SELLABLE_SERIAL = "TCH-DIALOG-SN-2"

	def test_it_offers_the_customers_own_gun_there_and_nowhere_else(self):
		from ffl_core.firearm import available_serials_for_items
		ticket = self._start(self.CUSTODY_SERIAL).name
		offered = lambda **kw: available_serials_for_items([self.ITEM], **kw)[self.ITEM]
		self.assertIn(self.CUSTODY_SERIAL, offered(current_invoice=ticket))
		self.assertEqual(offered(), [self.SELLABLE_SERIAL])
		frappe.db.set_value("POS Invoice", ticket, "is_ffl_transfer", 0)
		self.assertEqual(offered(current_invoice=ticket), [self.SELLABLE_SERIAL])


class AGunReceivedForSomebodyElse(_CustodyTicketFixture):
	"""The type-ahead offers every gun in the shop. The one another customer is waiting for goes
	to nobody else unless a manager puts it on the ticket."""

	OWNER = "TCH Waiting Owner"

	def setUp(self) -> None:
		super().setUp()
		if not frappe.db.exists("Customer", self.OWNER):
			frappe.get_doc({"doctype": "Customer", "customer_name": self.OWNER,
				"customer_type": "Individual"}).insert(ignore_permissions=True)
		frappe.db.delete("FFL Acquisition", {"serial": self.CUSTODY_SERIAL})
		self._received_for(self.OWNER)

	def _received_for(self, customer) -> None:
		from ffl_core.acquisition import record_firearm_acquisition
		record_firearm_acquisition(item_code=self.ITEM, serial=self.CUSTODY_SERIAL, source_type="FFL Dealer",
			source_name="Sending Dealer", source_ffl="1-99-888-01-2D-00001", cost=0, company=self.company,
			transaction_type="FFL Transfer", transfer_for_customer=customer)

	def _as_clerk(self):
		return patch("ffl_integrations.fastbound.pos_4473.frappe.get_roles", return_value=["Sales User"])

	def test_a_clerk_cannot_put_it_on_another_customers_ticket(self):
		tickets = frappe.db.count("POS Invoice Item", {"serial_no": self.CUSTODY_SERIAL})
		with self._as_clerk(), self.assertRaises(frappe.ValidationError) as ctx:
			self._start(self.CUSTODY_SERIAL)
		self.assertIn(self.OWNER, str(ctx.exception))
		self.assertEqual(frappe.db.count("POS Invoice Item", {"serial_no": self.CUSTODY_SERIAL}), tickets)

	def test_a_manager_can(self):
		self.assertTrue(self._gun_row(self._start(self.CUSTODY_SERIAL), self.CUSTODY_SERIAL))

	def test_its_own_customer_collects_it_with_a_clerk(self):
		frappe.db.set_value("FFL Acquisition", {"serial": self.CUSTODY_SERIAL}, "transfer_for_customer", CUSTOMER)
		with self._as_clerk():
			self.assertTrue(self._gun_row(self._start(self.CUSTODY_SERIAL), self.CUSTODY_SERIAL))

	def test_a_store_gun_leaves_at_zero_only_with_a_manager(self):
		with self._as_clerk(), self.assertRaises(frappe.ValidationError) as ctx:
			self._start(self.SELLABLE_SERIAL)
		self.assertIn("store gun", str(ctx.exception))
		self.assertTrue(self._gun_row(self._start(self.SELLABLE_SERIAL), self.SELLABLE_SERIAL))

	def test_a_clerk_cannot_swap_the_customers_gun_for_a_store_gun(self):
		"""The 4473 dialog writes the serial picked there onto the $0 line."""
		from ffl_integrations.fastbound.pos_4473 import _stamp_serials_and_save
		frappe.db.set_value("FFL Acquisition", {"serial": self.CUSTODY_SERIAL}, "transfer_for_customer", CUSTOMER)
		with self._as_clerk():
			ticket = self._start(self.CUSTODY_SERIAL)
			line = self._gun_row(ticket, self.CUSTODY_SERIAL).name
			with self.assertRaises(frappe.ValidationError) as ctx:
				_stamp_serials_and_save(frappe.get_doc("POS Invoice", ticket.name), {line: self.SELLABLE_SERIAL})
			self.assertIn("store gun", str(ctx.exception))
			_stamp_serials_and_save(frappe.get_doc("POS Invoice", ticket.name), {line: self.CUSTODY_SERIAL})
		self.assertTrue(self._gun_row(frappe.get_doc("POS Invoice", ticket.name), self.CUSTODY_SERIAL))

	def test_a_clerk_cannot_turn_a_store_gun_being_sold_into_a_transfer(self):
		from ffl_integrations.fastbound import pos_4473
		sale = frappe.new_doc("POS Invoice")
		sale.update({"customer": CUSTOMER, "company": self.company, "pos_profile": frappe.db.get_value(
			"POS Opening Entry", {"user": frappe.session.user, "status": "Open", "docstatus": 1}, "pos_profile")})
		sale.append("items", {"item_code": self.ITEM, "qty": 1, "rate": 500, "price_list_rate": 500,
			"serial_no": self.SELLABLE_SERIAL, "use_serial_batch_fields": 1, "warehouse": self.sellable})
		sale.set_missing_values()
		sale.insert(ignore_permissions=True)
		with self._as_clerk(), patch.object(pos_4473, "start_4473_for_pos_invoice", return_value={"ok": True}), \
				self.assertRaises(frappe.ValidationError) as ctx:
			pos_4473.start_transfer_for_pos_invoice(serials=[self.SELLABLE_SERIAL], fee_item=TRANSFER_FEE_ITEM,
				fee_amount=25, customer=CUSTOMER, pos_profile="", invoice_name=sale.name)
		self.assertIn("store gun", str(ctx.exception))

	def test_a_clerk_finishes_a_store_guns_transfer_a_manager_started(self):
		ticket = self._start(self.SELLABLE_SERIAL)
		with self._as_clerk():
			frappe.get_doc("POS Invoice", ticket.name).save(ignore_permissions=True)

	def test_a_store_gun_sold_on_a_transfer_ticket_needs_no_manager(self):
		frappe.db.set_value("FFL Acquisition", {"serial": self.CUSTODY_SERIAL}, "transfer_for_customer", CUSTOMER)
		with self._as_clerk():
			doc = frappe.get_doc("POS Invoice", self._start(self.CUSTODY_SERIAL).name)
			doc.append("items", {"item_code": self.ITEM, "qty": 1, "rate": 500, "price_list_rate": 500,
				"serial_no": self.SELLABLE_SERIAL, "use_serial_batch_fields": 1, "warehouse": self.sellable})
			doc.save(ignore_permissions=True)

	def test_an_unsold_consigned_gun_goes_home_with_its_consignor(self):
		from ffl_core.acquisition import record_firearm_acquisition
		record_firearm_acquisition(item_code=self.ITEM, serial=self.SELLABLE_SERIAL, source_type="Individual",
			source_name=CUSTOMER, source_customer=CUSTOMER, source_id_type="Driver License", source_id_number="D1",
			cost=0, company=self.company, transaction_type="Consignment")
		with self._as_clerk():
			self.assertTrue(self._gun_row(self._start(self.SELLABLE_SERIAL), self.SELLABLE_SERIAL))
		# One bought by mistake on paper and ticked Consignment on its Serial No afterwards.
		frappe.db.set_value("FFL Acquisition", {"serial": self.SELLABLE_SERIAL}, "transaction_type", "Purchase")
		with self._as_clerk(), self.assertRaises(frappe.ValidationError):
			self._start(self.SELLABLE_SERIAL)
		frappe.db.set_value("Serial No", self.SELLABLE_SERIAL, {"is_consignment": 1, "consignment_commission_pct": 20})
		with self._as_clerk():
			self._start(self.SELLABLE_SERIAL)
		frappe.db.set_value("FFL Acquisition", {"serial": self.SELLABLE_SERIAL}, "source_customer", self.OWNER)
		with self._as_clerk(), self.assertRaises(frappe.ValidationError) as ctx:
			self._start(self.SELLABLE_SERIAL)
		self.assertIn("store gun", str(ctx.exception))

	def test_a_custody_gun_nobody_was_named_for_goes_out_with_a_clerk(self):
		frappe.db.delete("FFL Acquisition", {"serial": self.CUSTODY_SERIAL})
		with self._as_clerk():
			self.assertTrue(self._gun_row(self._start(self.CUSTODY_SERIAL), self.CUSTODY_SERIAL))

	def test_a_gun_that_left_and_came_back_is_judged_by_its_new_stay(self):
		"""The customer it was received for the first time collected it; now it is somebody else's."""
		frappe.get_doc({"doctype": "FFL Disposition", "disposition_date": frappe.utils.now_datetime(),
			"disposition_type": "Retail Sale", "company": self.company, "customer": self.OWNER, "item": self.ITEM,
			"serial": self.CUSTODY_SERIAL, "form_4473_status": "Completed", "nics_status": "Proceed",
			"manual_override": 1, "override_reason": "collected"}).insert(ignore_permissions=True).submit()
		self._received_for(CUSTOMER)
		with self._as_clerk():
			self.assertTrue(self._gun_row(self._start(self.CUSTODY_SERIAL), self.CUSTODY_SERIAL))

	def _saved_as(self, ticket, customer: str) -> None:
		"""The parked ticket reopened at the register, its customer (and lines) changed, and saved."""
		doc = frappe.get_doc("POS Invoice", ticket.name)
		doc.customer = customer
		if not any(r.serial_no == self.CUSTODY_SERIAL for r in doc.items):
			doc.append("items", {"item_code": self.ITEM, "qty": 1, "rate": 0, "price_list_rate": 0, "is_free_item": 1,
				"serial_no": self.CUSTODY_SERIAL, "use_serial_batch_fields": 1, "allow_zero_valuation_rate": 1})
		doc.save(ignore_permissions=True)

	def test_a_clerk_cannot_hand_the_parked_ticket_to_another_customer(self):
		frappe.db.set_value("FFL Acquisition", {"serial": self.CUSTODY_SERIAL}, "transfer_for_customer", CUSTOMER)
		with self._as_clerk():
			ticket = self._start(self.CUSTODY_SERIAL)
			with self.assertRaises(frappe.ValidationError) as ctx:
				self._saved_as(ticket, self.OWNER)
		self.assertIn(CUSTOMER, str(ctx.exception))
		self._saved_as(ticket, self.OWNER)   # a manager
		with self._as_clerk():
			self._saved_as(ticket, self.OWNER)   # and the clerk finishes it

	def test_a_clerk_cannot_add_it_to_a_transfer_already_parked(self):
		ticket = self._start(self.SELLABLE_SERIAL)
		with self._as_clerk(), self.assertRaises(frappe.ValidationError) as ctx:
			self._saved_as(ticket, CUSTOMER)
		self.assertIn(self.OWNER, str(ctx.exception))
		self._saved_as(ticket, CUSTOMER)

	def _left_by(self, customer: str, transaction_type: str) -> None:
		from ffl_core.acquisition import record_firearm_acquisition
		frappe.db.delete("FFL Acquisition", {"serial": self.CUSTODY_SERIAL})
		record_firearm_acquisition(item_code=self.ITEM, serial=self.CUSTODY_SERIAL, source_type="Individual",
			source_name=customer, source_customer=customer, source_id_type="Driver License", source_id_number="D1",
			cost=0, company=self.company, transaction_type=transaction_type)

	def test_a_gun_left_for_repair_is_its_owners(self):
		self._left_by(self.OWNER, "Gunsmithing")
		with self._as_clerk(), self.assertRaises(frappe.ValidationError) as ctx:
			self._start(self.CUSTODY_SERIAL)
		self.assertIn(self.OWNER, str(ctx.exception))
		self._start(self.CUSTODY_SERIAL)

	def test_a_gun_brought_in_to_be_transferred_goes_to_its_buyer(self):
		"""A private sale through the store: the seller brought the gun, the buyer collects it."""
		self._left_by(self.OWNER, "Transfer")
		with self._as_clerk():
			self.assertTrue(self._gun_row(self._start(self.CUSTODY_SERIAL), self.CUSTODY_SERIAL))
