"""An in-memory WooCommerce for tests: the ``requests`` session under a REAL client.

Everything above the HTTP call is the code that runs in a store; a test reads the
products the store ended up with (``FakeStore.products``) or the writes it received
(``FakeStore.writes``), and makes it fail with ``FakeStore.on_request``.
"""
from __future__ import annotations

import copy
import itertools
import json
import re
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ffl_woo_sync.woocommerce.client import WooCommerceClient, WooCommerceConfig

PREFIX = "https://store.example.test/wp-json/wc/v3/"


def _answer(status: int, body):
	text = json.dumps(body)
	return SimpleNamespace(status_code=status, content=text.encode(), text=text, json=lambda: json.loads(text))


class FakeStore:
	"""``products`` is ``{id: product}``; a variation carries ``parent_id``.

	``on_request(method, path, params, body)`` sees every request first: it may raise,
	return ``(status, body)`` to answer instead of the store, or return None."""

	def __init__(self):
		self.products: dict[int, dict] = {}
		self.writes: list[tuple[str, str, dict]] = []
		self.on_request = None
		self._ids = itertools.count(700001)

	def client(self) -> WooCommerceClient:
		return WooCommerceClient(WooCommerceConfig(store_url="https://store.example.test",
			consumer_key="ck_test", consumer_secret="cs_test", timeout=30), session=self)

	def add(self, sku: str, parent: int = 0, **fields) -> int:
		"""Put a product (or a variation of ``parent``) on the store; returns its id."""
		pid = next(self._ids)
		self.products[pid] = {"id": pid, "sku": sku, "status": "publish", "type": "variation" if parent else "simple",
			"parent_id": parent, "stock_quantity": 0, "regular_price": "0.00", "sale_price": "",
			"date_on_sale_from": None, "date_on_sale_to": None, "images": [], "meta_data": []}
		self._apply(pid, fields)
		return pid

	def _apply(self, pid: int, body: dict) -> dict:
		product = self.products[pid]
		body = copy.deepcopy(body)
		meta = {m["key"]: m["value"] for m in [*product["meta_data"], *(body.pop("meta_data", None) or [])]}
		product.update({k: v for k, v in body.items() if k != "id"})
		product["meta_data"] = [{"key": k, "value": v} for k, v in meta.items()]
		return copy.deepcopy(product)

	def _by_sku(self, sku: str) -> dict | None:
		return next((p for p in self.products.values() if p["sku"] == sku and p["status"] != "trash"), None)

	def request(self, method, url, timeout=None, params=None, json=None):
		path, params = url.removeprefix(PREFIX), params or {}
		if method != "GET":
			self.writes.append((method, path, copy.deepcopy(json)))
		answer = self.on_request(method, path, params, json) if self.on_request else None
		return _answer(*(answer or self._handle(method, path, params, json)))

	def _handle(self, method, path, params, body):
		if path == "products/batch":
			return 200, {"update": [self._apply(int(row["id"]), row) for row in body["update"]]}
		match = re.fullmatch(r"products(?:/(\d+)/variations)?(?:/(\d+))?", path)
		if not match:
			return 200, []  # attributes, brands, shipping classes, categories
		parent, pid = int(match[1] or 0), int(match[2] or 0)
		if method == "POST":
			taken = self._by_sku(body.get("sku"))
			if taken:
				return 400, {"code": "product_invalid_sku", "message": "Invalid or duplicated SKU.",
					"data": {"status": 400, "resource_id": taken["id"], "unique_sku": f"{taken['sku']}-1"}}
			return 201, self._apply(self.add(body.get("sku"), parent), body)
		if pid:
			product = self.products.get(pid)
			if not product or product["parent_id"] != parent:
				return 404, {"code": "woocommerce_rest_product_invalid_id", "message": "Invalid ID.",
					"data": {"status": 404}}
			return 200, self._apply(pid, body) if method == "PUT" else copy.deepcopy(product)
		rows = [p for p in self.products.values() if p["status"] != "trash" and (
			p["parent_id"] == parent if parent else p["type"] != "variation" or params.get("sku"))]
		if params.get("include"):
			rows = [p for p in rows if str(p["id"]) in params["include"].split(",")]
		if params.get("sku"):
			rows = [p for p in rows if p["sku"] == params["sku"]]
		return 200, copy.deepcopy(rows) if int(params.get("page") or 1) == 1 else []


class StoreCase(FrappeTestCase):
	"""Real Item and Serial No rows against a :class:`FakeStore`. ``frappe.enqueue`` is
	captured; :meth:`run_jobs` runs the WooCommerce jobs it was given."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		self.store = FakeStore()
		self.token = frappe.generate_hash(length=6).upper()
		self.enqueue = self._start(patch("frappe.enqueue"))
		self._start(patch.object(WooCommerceClient, "from_settings", side_effect=lambda site="retail": self.store.client()))
		self.sleep = self._start(patch("ffl_woo_sync.woocommerce.sync.time.sleep"))

	def _start(self, patcher):
		mock = patcher.start()
		self.addCleanup(patcher.stop)
		return mock

	def make_item(self, code, group="Misc Accessory", *, qty=0, photos=(), **fields) -> str:
		"""A priced Item; ``qty`` units in a bin."""
		code = f"_T-{code}-{self.token}"
		gun = group == "Rifle"
		frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": group,
			"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": int(gun), "is_firearm": int(gun),
			"uniform_sell_price": fields.pop("uniform_sell_price", 0), "standard_rate": 100,
			"image": photos[0] if photos else None,
			"image_gallery": [{"image": url, "is_primary": int(i == 0)} for i, url in enumerate(photos)],
		}).insert(ignore_permissions=True)
		if fields:
			frappe.db.set_value("Item", code, fields)
		if qty:
			frappe.get_doc({"doctype": "Bin", "item_code": code, "warehouse": "Stores - FT"}).insert(
				ignore_permissions=True).db_set("actual_qty", qty)
		return code

	def list_item(self, code, **store) -> int:
		"""The Item's product, already on the store and in step."""
		pid = self.store.add(code, **{"regular_price": "100.00", **store})
		frappe.db.set_value("Item", code, {"woo_product_id": str(pid), "woo_listed": 1})
		return pid

	def make_gun(self, item, name="SN", **fields) -> str:
		"""An Active gun of ``item`` on the shelf, priced on its own."""
		serial = f"{name}{self.token}"
		frappe.get_doc({"doctype": "Serial No", "serial_no": serial, "item_code": item}).insert(
			ignore_permissions=True)
		frappe.db.set_value("Serial No", serial, {"status": "Active", "sell_price": 900,
			"warehouse": "Stores - FT", **fields})
		return serial

	def list_gun(self, serial, **store) -> int:
		"""The gun's own product, already on the store and in step."""
		item = frappe.db.get_value("Serial No", serial, "item_code")
		pid = self.store.add(f"{item}::{serial}", **{"stock_quantity": 1, "regular_price": "900.00", **store})
		frappe.db.set_value("Serial No", serial, "woo_product_id", str(pid))
		return pid

	def save(self, code, **values) -> None:
		"""Edit the Item as the form does, then run the jobs the save queued."""
		doc = frappe.get_doc("Item", code)
		doc.update(values)
		doc.save(ignore_permissions=True)
		self.run_jobs()

	def run_jobs(self) -> None:
		while self.enqueue.call_args_list:
			calls = list(self.enqueue.call_args_list)
			self.enqueue.reset_mock()
			for call in calls:
				path = call.args[0] if call.args else call.kwargs.get("method")
				if str(path).startswith("ffl_woo_sync.woocommerce.tasks."):
					frappe.get_attr(path)(**{k: v for k, v in call.kwargs.items() if k not in (
						"queue", "timeout", "enqueue_after_commit", "job_id", "job_name", "deduplicate", "method")})

	def shown(self, pid) -> tuple:
		"""``(status, stock)`` of a product as a shopper sees it."""
		return self.store.products[pid]["status"], self.store.products[pid]["stock_quantity"]
