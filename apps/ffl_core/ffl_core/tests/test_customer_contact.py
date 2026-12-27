"""Email / Phone on the Customer form go to its primary Contact (ffl_core.customer_contact)."""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase


def _email() -> str:
	return f"t{frappe.generate_hash(length=8)}@example.com"


def _customer(**fields):
	doc = frappe.get_doc({"doctype": "Customer", "customer_name": f"_Test Contact {frappe.generate_hash(length=6)}",
		"customer_type": "Individual", "customer_group": "Individual", "territory": "All Territories", **fields})
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc


def _save(name: str, **fields):
	doc = frappe.get_doc("Customer", name)
	doc.update(fields)
	doc.flags.ignore_permissions = True
	doc.save()
	return doc


class CustomerEmailPhone(FrappeTestCase):
	def test_a_new_customer_gets_a_primary_contact(self):
		email = _email()
		doc = _customer(ffl_email=email, ffl_phone="5125550101")
		self.assertTrue(doc.customer_primary_contact)
		contact = frappe.get_doc("Contact", doc.customer_primary_contact)
		self.assertEqual((contact.email_id, contact.mobile_no), (email, "5125550101"))
		self.assertEqual(frappe.db.get_value("Customer", doc.name, "ffl_email"), email, "the form shows it")

	def test_a_customer_without_a_contact_gets_one_on_edit(self):
		doc = _customer()
		self.assertFalse(doc.customer_primary_contact)
		email = _email()
		doc = _save(doc.name, ffl_email=email)
		self.assertEqual(frappe.db.get_value("Contact", doc.customer_primary_contact, "email_id"), email)
		self.assertEqual(frappe.db.get_value("Customer", doc.name, "email_id"), email)

	def test_an_edit_becomes_primary_and_keeps_the_old_value(self):
		old, new = _email(), _email()
		doc = _customer(ffl_email=old, ffl_phone="5125550102")
		doc = _save(doc.name, ffl_email=new, ffl_phone="5125550103")
		contact = frappe.get_doc("Contact", doc.customer_primary_contact)
		self.assertEqual((contact.email_id, contact.mobile_no), (new, "5125550103"))
		self.assertEqual({r.email_id for r in contact.email_ids}, {old, new})
		self.assertEqual({r.phone for r in contact.phone_nos}, {"5125550102", "5125550103"})
		self.assertEqual(frappe.db.get_value("Customer", doc.name, ["email_id", "mobile_no"]), (new, "5125550103"))

	def test_a_save_without_the_fields_or_with_blanks_changes_nothing(self):
		email = _email()
		doc = _customer(ffl_email=email)
		_save(doc.name, customer_details="note")
		_save(doc.name, ffl_email="", ffl_phone="")
		self.assertEqual(frappe.db.get_value("Contact", doc.customer_primary_contact, "email_id"), email)

	def test_a_bad_email_is_refused(self):
		doc = _customer()
		with self.assertRaises(frappe.ValidationError):
			_save(doc.name, ffl_email="not-an-email")

	def test_an_edit_on_the_contact_reaches_the_form(self):
		doc = _customer(ffl_email=_email())
		contact = frappe.get_doc("Contact", doc.customer_primary_contact)
		new = _email()
		contact.append("email_ids", {"email_id": new})
		for row in contact.email_ids:
			row.is_primary = int(row.email_id == new)
		contact.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Customer", doc.name, ["email_id", "ffl_email"]), (new, new))

	def test_backfill_fills_older_customers(self):
		from ffl_core.customer_contact import backfill

		email = _email()
		doc = _customer(ffl_email=email)
		frappe.db.set_value("Customer", doc.name, "ffl_email", "", update_modified=False)
		backfill()
		self.assertEqual(frappe.db.get_value("Customer", doc.name, "ffl_email"), email)

	def test_a_linked_contact_becomes_primary_not_a_second_one(self):
		doc = _customer()
		linked = frappe.get_doc({"doctype": "Contact", "first_name": "Linked " + frappe.generate_hash(length=6),
			"links": [{"link_doctype": "Customer", "link_name": doc.name}]}).insert(ignore_permissions=True).name
		email = _email()
		doc = _save(doc.name, ffl_email=email)
		self.assertEqual(doc.customer_primary_contact, linked)
		self.assertEqual(frappe.db.get_value("Contact", linked, "email_id"), email)
		self.assertEqual(frappe.db.count("Dynamic Link", {"parenttype": "Contact", "link_name": doc.name}), 1)

	def test_a_quickly_made_customer_keeps_the_phone(self):
		from ffl_core.api.manual_order import quick_create_individual

		name = quick_create_individual({"customer_name": f"_Test Quick {frappe.generate_hash(length=6)}",
			"email_id": _email(), "phone": "5125550105"})["name"]
		self.assertEqual(frappe.db.get_value("Customer", name, ["mobile_no", "ffl_phone"]), ("5125550105", "5125550105"))
		frappe.get_doc("Contact", frappe.db.get_value("Customer", name, "customer_primary_contact")).save(ignore_permissions=True)
		_save(name, customer_details="note")
		self.assertEqual(frappe.db.get_value("Customer", name, ["mobile_no", "ffl_phone"]), ("5125550105", "5125550105"))

	def test_a_legacy_phone_does_not_block_a_save(self):
		doc = _customer(ffl_phone="5125550104")
		legacy = "937-626-0217 ext 2 (work, after 5pm only)"   # older data the Phone check would refuse
		frappe.db.set_value("Contact", doc.customer_primary_contact, "mobile_no", legacy)
		frappe.db.set_value("Customer", doc.name, {"mobile_no": legacy, "ffl_phone": legacy})
		_save(doc.name, customer_details="note")


class ContactSaveLocks(FrappeTestCase):
	def test_a_contact_that_is_nobodys_primary_locks_no_customer(self):
		from frappe.database import get_db

		contact = frappe.get_doc({"doctype": "Contact", "first_name": f"_Test Lock {frappe.generate_hash(length=6)}"})
		contact.insert(ignore_permissions=True)
		contact.add_email(_email(), is_primary=1)
		contact.save(ignore_permissions=True)
		conf = frappe.conf
		other = get_db(socket=conf.db_socket, host=conf.db_host, port=conf.db_port, user=conf.db_user or conf.db_name,
			password=conf.db_password, cur_db_name=conf.db_name)
		self.addCleanup(other.close)
		self.addCleanup(other.rollback)
		# Another register adds a customer: with the table locked it would wait, then raise QueryTimeoutError.
		other.sql("set innodb_lock_wait_timeout = 1")
		name = f"_Test Lock {frappe.generate_hash(length=6)}"
		other.sql("insert into `tabCustomer` (name) values (%s)", name)
		self.assertTrue(other.sql("select name from `tabCustomer` where name = %s", name))
