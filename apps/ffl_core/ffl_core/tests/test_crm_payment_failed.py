"""A web order whose payment failed (the Woo webhook, ffl_core.crm.web_orders): nothing goes into the CRM.
The payment-failed tasks made before that still close when the customer pays. Real webhook handler, real
CRM documents; only the Woo REST fallback the handler tries for an order's FFL is stood in for."""
from __future__ import annotations

import random
from unittest.mock import patch

import frappe
from frappe.desk.form.assign_to import _add as assign

from ffl_core.crm import web_orders
from ffl_core.tests.test_crm_deal_pos import OWNER, DealPOSCase, _deal
from ffl_core.tests.crm_support import user
from ffl_woo_sync.woocommerce import webhook

EMAIL = "pay-failed-buyer@example.org"


def _id() -> str:
	return str(random.randint(10**8, 10**9))


def _body(order_id: str, status: str, email: str = EMAIL, **over) -> dict:
	body = {"id": order_id, "status": status, "total": "125.50", "currency": "USD", "order_key": "wc_order_k3y",
		"date_paid": None, "created_via": "checkout", "payment_method_title": "Credit card", "line_items": [{"name": "Range Bag", "quantity": 2}],
		"billing": {"first_name": "Pat", "last_name": "Buyer", "email": email, "phone": "555-0100"}}
	body.update(over)
	return body


def _tasks(deal: str | None = None) -> list:
	filters = {"title": ["like", web_orders._TASK_LIKE]}
	if deal:
		filters.update(reference_doctype="CRM Deal", reference_docname=deal)
	return frappe.get_all(web_orders.TASK, filters=filters, fields=["name", "status"])


def _deals_of(email: str) -> list[str]:
	contacts = web_orders.contacts_with_email(email)
	return frappe.get_all("CRM Contacts", filters={"parenttype": "CRM Deal", "contact": ["in", list(contacts) or [""]]}, pluck="parent")


def _notes(deal: str) -> list[str]:
	return frappe.get_all(web_orders.NOTE, filters={"reference_doctype": "CRM Deal", "reference_docname": deal},
		pluck="title", order_by="creation asc")


def _old_task(deal: str, order_id: str) -> str:
	"""A payment-failed task as the webhook made them before failures left the CRM, assigned to OWNER."""
	name = frappe.get_doc({"doctype": web_orders.TASK, "title": f"Payment failed on web order {order_id} — contact customer",
		"status": "Todo", "reference_doctype": "CRM Deal", "reference_docname": deal}).insert(ignore_permissions=True).name
	assign({"assign_to": [OWNER], "doctype": web_orders.TASK, "name": name}, ignore_permissions=True)
	return name


class TestPaymentFailed(DealPOSCase):
	def setUp(self):
		super().setUp()
		p = patch.object(webhook, "_fetch_order_ffl", return_value=webhook._extract_ffl([]))
		p.start()
		self.addCleanup(p.stop)
		user(OWNER, "Sales User")
		self.order = _id()

	def _send(self, body: dict) -> None:
		with webhook.woo_site("retail"):
			webhook._handle_order_upsert(body)

	def test_a_failed_or_unpaid_cancelled_order_leaves_nothing_in_the_crm(self):
		lead = frappe.get_doc({"doctype": "CRM Lead", "first_name": "Pat", "last_name": "Buyer", "email": EMAIL,
			"lead_owner": OWNER}).insert(ignore_permissions=True).name
		tasks, notes, todos = (frappe.db.count(d) for d in (web_orders.TASK, web_orders.NOTE, "ToDo"))
		self._send(_body(self.order, "failed"))
		self._send(_body(_id(), "cancelled"))
		self.assertFalse(_deals_of(EMAIL), "no deal is made")
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "converted"), 0, "nor is the lead converted")
		self.assertEqual((frappe.db.count(web_orders.TASK), frappe.db.count(web_orders.NOTE), frappe.db.count("ToDo")),
			(tasks, notes, todos), "no task, no note, nobody assigned")

	def test_the_customers_open_deal_gets_nothing_either(self):
		deal = _deal(web_orders._contact_of(EMAIL, "Pat Buyer", ""), owner=OWNER).name
		self._send(_body(self.order, "failed"))
		self.assertEqual(_notes(deal), [])
		self.assertEqual(_tasks(deal), [])

	def test_a_later_paid_order_closes_an_old_task(self):
		deal = _deal(web_orders._contact_of(EMAIL, "Pat Buyer", ""), owner=None).name
		task = _old_task(deal, self.order)
		paid = _id()
		self._send(_body(paid, "processing", date_paid="2026-11-01T10:00:00"))
		self.assertEqual(frappe.db.get_value(web_orders.TASK, task, "status"), "Done")
		self.assertIn(f"Recovered by web order {paid}", _notes(deal))
		self.assertFalse(frappe.db.exists("ToDo", {"reference_type": web_orders.TASK, "reference_name": task, "status": "Open"}))
		self._send(_body(paid, "completed"))
		self.assertEqual(_notes(deal).count(f"Recovered by web order {paid}"), 1)

	def test_another_customers_payment_does_not_close_it(self):
		deal = _deal(web_orders._contact_of(EMAIL, "Pat Buyer", ""), owner=None).name
		_old_task(deal, self.order)
		self._send(_body(_id(), "processing", email="someone-else@example.org", date_paid="2026-11-01T10:00:00"))
		self.assertEqual([t.status for t in _tasks(deal)], ["Todo"])

	def test_an_invoice_made_from_the_deal_closes_an_old_task(self):
		deal = _deal(web_orders._contact_of(EMAIL, "Pat Buyer", ""), owner=None).name
		_old_task(deal, self.order)
		self._sale(deal)
		self.assertEqual([t.status for t in _tasks(deal)], ["Done"])
		self.assertTrue(any(n.startswith("Recovered by invoice") for n in _notes(deal)))
