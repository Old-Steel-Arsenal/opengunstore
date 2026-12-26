"""A Stock Entry takes a firearm out of stock with no 4473 and no bound-book exit: a manager's act only."""
from __future__ import annotations

import frappe

from ffl_core.firearm import issue_serial
from ffl_core.tests.test_storage import StorageFixtures


class TestFirearmOutByHand(StorageFixtures):
	def issue(self, user, **row):
		frappe.set_user(user)
		entry = frappe.get_doc({"doctype": "Stock Entry", "stock_entry_type": "Material Issue", "company": self.company,
			"items": [{"qty": 1, "s_warehouse": self.warehouse, "use_serial_batch_fields": 1, **row}]})
		entry.insert()
		entry.submit()
		return entry.docstatus

	def test_only_a_manager_takes_a_gun_out_by_hand(self):
		serial = self.gun()
		row = {"item_code": frappe.db.get_value("Serial No", serial, "item_code"), "serial_no": serial}
		with self.assertRaisesRegex(frappe.ValidationError, f"Only a manager.*{serial}"):
			self.issue(self.stocker, **row)
		self.assertEqual(self.issue(self.manager, **row), 1)

	def test_other_goods_and_the_pos_own_issues_go_out_as_before(self):
		serial, box = self.gun(), self.item()
		self.stock(box, 2)
		self.assertEqual(self.issue(self.stocker, item_code=box), 1)
		self.assertTrue(issue_serial(frappe.db.get_value("Serial No", serial, "item_code"), serial, self.warehouse))
