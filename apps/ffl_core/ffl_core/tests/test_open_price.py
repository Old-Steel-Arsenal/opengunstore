"""open_price: a service with no price is priced at each sale, and the typed price is never stored."""
from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_core import open_price, price_approval
from ffl_core.item_hooks import _default_selling_price_list
from ffl_core.setup.locked_lines import is_tombstone
from ffl_core.tests.test_item_price_sync import _ensure_item, _wipe_prices


def _prices(code: str) -> list:
	return frappe.get_all("Item Price", filters={"item_code": code},
		fields=["name", "price_list_rate", "valid_from", "valid_upto"])


class OpenPrice(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ffl_core.setup import test_bootstrap
		test_bootstrap.run()
		cls.price_list = _default_selling_price_list()

	def setUp(self):
		for field, value in (("auto_insert_price_list_rate_if_missing", 1), ("update_existing_price_list_rate", 0)):
			before = frappe.db.get_single_value("Stock Settings", field)
			frappe.db.set_single_value("Stock Settings", field, value)
			self.addCleanup(frappe.clear_document_cache, "Stock Settings", "Stock Settings")
			self.addCleanup(frappe.db.set_single_value, "Stock Settings", field, before)
		frappe.clear_document_cache("Stock Settings", "Stock Settings")

	def _service(self, code: str, **overrides):
		item = _ensure_item(code, **overrides)
		_wipe_prices(code)
		return item

	def _customer(self) -> str:
		if not frappe.db.exists("Customer", "OPR Customer"):
			frappe.get_doc({"doctype": "Customer", "customer_name": "OPR Customer",
				"customer_type": "Individual"}).insert(ignore_permissions=True)
		return "OPR Customer"

	def _sell(self, code: str, rate: float) -> dict:
		"""What ERPNext answers when a line of *code* at *rate* is priced by someone who may write Item Price."""
		from erpnext.stock.get_item_details import get_item_details

		return get_item_details(frappe._dict(item_code=code, doctype="POS Invoice", rate=rate, qty=1,
			company=frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name")[0],
			currency=frappe.db.get_value("Price List", self.price_list, "currency"), conversion_rate=1,
			plc_conversion_rate=1, price_list=self.price_list, selling_price_list=self.price_list,
			price_list_currency=frappe.db.get_value("Price List", self.price_list, "currency"),
			transaction_date=frappe.utils.nowdate(), conversion_factor=1))

	def test_erpnext_stores_the_first_price_without_the_hold(self):
		# The behaviour the hold is for: if ERPNext drops it, the hold can go.
		self._service("OPR-BARE")
		self._sell("OPR-BARE", 80)
		self.assertEqual([p.price_list_rate for p in _prices("OPR-BARE")], [80])

	def test_typed_price_is_not_stored(self):
		self._service("OPR-SERVICE")
		for _twice in range(2):
			self.assertTrue(open_price.asks_price("OPR-SERVICE", self.price_list))
			self.assertFalse(self._sell("OPR-SERVICE", 80).get("price_list_rate"))
		prices = _prices("OPR-SERVICE")
		self.assertEqual(len(prices), 1)
		self.assertTrue(is_tombstone(prices[0]))

	def test_document_save_holds_too(self):
		self._service("OPR-DOC")
		doc = frappe._dict(selling_price_list=None, items=[frappe._dict(item_code="OPR-DOC")])
		open_price.hold_open_prices(doc)
		self.assertTrue(is_tombstone(_prices("OPR-DOC")[0]))

	def test_not_asked(self):
		self._service("OPR-STOCK", is_stock_item=1)
		self._service("OPR-GUN", is_firearm=1)
		self._service("OPR-NOSALE", is_sales_item=0)
		for code in ("OPR-STOCK", "OPR-GUN", "OPR-NOSALE", "OPR-MISSING"):
			self.assertFalse(open_price.asks_price(code, self.price_list), code)
			self.assertEqual(_prices(code), [])

	def test_locked_item_not_asked(self):
		from ffl_core.setup import trade_in_credit

		trade_in_credit.ensure()
		self.assertFalse(open_price.asks_price(trade_in_credit.TRADE_IN_CREDIT_ITEM, self.price_list))
		before = len(_prices(trade_in_credit.TRADE_IN_CREDIT_ITEM))
		open_price.release(trade_in_credit.TRADE_IN_CREDIT_ITEM)
		self.assertEqual(len(_prices(trade_in_credit.TRADE_IN_CREDIT_ITEM)), before)

	def test_a_customers_own_price_does_not_count_as_a_hold(self):
		self._service("OPR-CUST")
		customer = self._customer()
		frappe.get_doc({"doctype": "Item Price", "item_code": "OPR-CUST", "price_list": self.price_list,
			"price_list_rate": 30, "customer": customer}).insert(ignore_permissions=True)
		self.assertTrue(open_price.asks_price("OPR-CUST", self.price_list))
		self._sell("OPR-CUST", 80)
		self.assertEqual(sorted(p.price_list_rate for p in _prices("OPR-CUST")), [0, 30])

	def _counter_list(self):
		if not frappe.db.exists("Price List", "OPR Counter"):
			frappe.get_doc({"doctype": "Price List", "price_list_name": "OPR Counter", "selling": 1, "enabled": 1,
				"currency": frappe.db.get_value("Price List", self.price_list, "currency")}).insert(ignore_permissions=True)

	def test_disabled_default_list_skipped(self):
		self._counter_list()
		self._service("OPR-DISABLED")
		self.addCleanup(frappe.clear_document_cache, "Price List", self.price_list)
		self.addCleanup(frappe.db.set_value, "Price List", self.price_list, "enabled", 1)
		frappe.db.set_value("Price List", self.price_list, "enabled", 0)
		self.assertTrue(open_price.asks_price("OPR-DISABLED", "OPR Counter"))
		self.assertEqual(frappe.get_all("Item Price", filters={"item_code": "OPR-DISABLED"}, pluck="price_list"),
			["OPR Counter"])

	def test_customers_own_list_held(self):
		self._counter_list()
		self._service("OPR-CLIST")
		customer = self._customer()
		self.addCleanup(frappe.clear_document_cache, "Customer", customer)
		self.addCleanup(frappe.db.set_value, "Customer", customer, "default_price_list",
			frappe.db.get_value("Customer", customer, "default_price_list"))
		frappe.db.set_value("Customer", customer, "default_price_list", "OPR Counter")
		open_price.hold_open_prices(frappe._dict(customer=customer, selling_price_list=self.price_list,
			items=[frappe._dict(item_code="OPR-CLIST")]))
		self.assertEqual(set(frappe.get_all("Item Price", filters={"item_code": "OPR-CLIST"}, pluck="price_list")),
			{"OPR Counter", self.price_list})

	def test_default_list_held_too(self):
		self._counter_list()
		self._service("OPR-LISTS")
		self.assertTrue(open_price.asks_price("OPR-LISTS", "OPR Counter"))
		self.assertEqual({p.price_list for p in frappe.get_all("Item Price", filters={"item_code": "OPR-LISTS"},
			fields=["price_list"])}, {"OPR Counter", self.price_list})

	def test_template_price_counts(self):
		self._service("OPR-VARIANT")
		_ensure_item("OPR-TEMPLATE", standard_rate=100)
		frappe.db.set_value("Item", "OPR-VARIANT", "variant_of", "OPR-TEMPLATE")
		self.assertFalse(open_price.asks_price("OPR-VARIANT", self.price_list))

	def test_live_price_untouched(self):
		_ensure_item("OPR-PRICED", standard_rate=40)
		self.assertFalse(open_price.asks_price("OPR-PRICED", self.price_list))
		self.assertEqual([p.price_list_rate for p in _prices("OPR-PRICED")], [40])

	def test_live_price_of_zero_not_asked(self):
		self._service("OPR-FREE")
		frappe.get_doc({"doctype": "Item Price", "item_code": "OPR-FREE", "price_list": self.price_list,
			"price_list_rate": 0}).insert(ignore_permissions=True)
		self.assertFalse(open_price.asks_price("OPR-FREE", self.price_list))

	def test_standard_rate_sets_a_price_later(self):
		item = self._service("OPR-LATER")
		open_price.asks_price("OPR-LATER", self.price_list)
		item.reload()
		item.standard_rate = 60
		item.save(ignore_permissions=True)
		prices = _prices("OPR-LATER")
		self.assertEqual([p.price_list_rate for p in prices], [60])
		self.assertFalse(is_tombstone(prices[0]))
		self.assertFalse(open_price.asks_price("OPR-LATER", self.price_list))

	def test_set_item_price_later(self):
		from ffl_core.pricing import _sync_selling_item_price

		self._service("OPR-HUB")
		open_price.asks_price("OPR-HUB", self.price_list)
		_sync_selling_item_price("OPR-HUB", 70)
		self.assertEqual(self._sell("OPR-HUB", 0).get("price_list_rate"), 70)

	def test_item_price_added_by_hand(self):
		self._service("OPR-HAND")
		open_price.asks_price("OPR-HAND", self.price_list)
		frappe.get_doc({"doctype": "Item Price", "item_code": "OPR-HAND", "price_list": self.price_list,
			"price_list_rate": 55}).insert(ignore_permissions=True)
		self.assertFalse(open_price.asks_price("OPR-HAND", self.price_list))
		self.assertEqual(self._sell("OPR-HAND", 0).get("price_list_rate"), 55)

	def test_typed_price_needs_no_approval(self):
		self._service("OPR-APPROVE")
		open_price.asks_price("OPR-APPROVE", self.price_list)
		row = frappe._dict(name="r1", idx=1, item_code="OPR-APPROVE", qty=1, rate=80, uom="Nos", stock_uom="Nos")
		doc = frappe._dict(doctype="POS Invoice", selling_price_list=self.price_list, items=[row])
		self.assertFalse(price_approval._any(price_approval.reductions(doc)))
