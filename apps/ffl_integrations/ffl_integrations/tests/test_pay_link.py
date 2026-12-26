"""Payment links (payments.pay_link): ERPNext's Payment Request carries a link the customer pays
on the card processor's own page.

The processor is a fake registered through ``gunshop_card_processors`` — no Payroc anywhere — so
these tests also hold the link layer to the processor contract alone. Real schema throughout: a
counter order's Sales Invoice, a submitted Payment Request, the Card Terminal Payment row and the
Payment Entry the approval books.
"""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, flt, getdate, now_datetime, nowdate

from ffl_core.api import manual_order
from ffl_core.tests.test_build_order import BuildOrderMixin
from ffl_integrations.payments import api, pay_link
from ffl_integrations.payments.base import APPROVED, DECLINED, PENDING, CardProcessor, CardResult
from ffl_integrations.tests.site_fixtures import ensure_credit_card_mop_account
from ffl_integrations.tests.test_card_processor_seam import card_hooks

HERE = "ffl_integrations.tests.test_pay_link"
PAGE_HOST = "https://pay.example/page"


class Gateway:
	"""The fake processor's gateway: orders a customer has paid, and every call."""
	paid: dict = {}
	declined: set = set()
	calls: list = []

	@classmethod
	def reset(cls):
		cls.paid, cls.declined, cls.calls = {}, set(), []


class PagePay(CardProcessor):
	code = "pagepay"
	label = "PagePay"
	settings_doctype = "Payroc Settings"

	def enabled(self):
		return True

	def ready(self, require_device=False):
		return not require_device

	def supports_keyed_entry(self):
		return True

	def start_keyed_charge(self, *, document, attempt, amount):
		return f"page:{self.order_reference(document, attempt)}:{flt(amount):.2f}"

	def is_keyed_handle(self, handle):
		return handle.startswith("page:")

	def keyed_page(self, handle, return_url, billing=None):
		Gateway.calls.append(("page", handle, return_url))
		return f"{PAGE_HOST}?h={handle}"

	def poll(self, handle):
		Gateway.calls.append(("poll", handle))
		if handle in Gateway.declined:
			return CardResult(status=DECLINED, message="Declined", raw={"handle": handle})
		amount = Gateway.paid.get(handle)
		if amount is None:
			return CardResult(status=PENDING)
		return CardResult(status=APPROVED, amount=amount, unique_reference=f"R-{handle[-12:]}",
			approval_code="OK", card_summary="Visa 4242", raw={"handle": handle})

	def cancel(self, handle):
		Gateway.calls.append(("cancel", handle))
		return CardResult(status="CANCELED", raw={})

	def void(self, unique_reference, reason=None):
		Gateway.calls.append(("void", unique_reference))
		return CardResult(status=APPROVED, unique_reference=f"V-{unique_reference}", raw={})


def page_pay():
	return PagePay()


PRIMARY = f"pay-link-primary-{frappe.generate_hash(length=8)}@example.com"


class PayLink(BuildOrderMixin, FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_credit_card_mop_account()

	def setUp(self):
		super().setUp()
		Gateway.reset()
		hooks = card_hooks(f"{HERE}.page_pay")
		hooks.__enter__()
		self.addCleanup(hooks.__exit__, None, None, None)

	def _invoice(self, name="Pay Link Buyer", rate=100):
		out = manual_order.create_order({
			"buyer_type": "individual", "customer": self._indiv(name),
			"dispose_now": 0, "payment_received": 0,
			"items": [{"item_code": "BO-ACC", "qty": 1, "rate": rate, "serials": []}],
		})
		return out["sales_invoice"]

	def _request(self, si, email="", **kw):
		# create_order commits: a shared address would leak onto other suites' lookups.
		if email == "":
			email = f"pay-link-{frappe.generate_hash(length=8)}@example.com"
		if email:
			frappe.db.set_value("Sales Invoice", si, "contact_email", email)
		from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

		# Muted: the email (send_link_email, with the invoice PDF attached) is tested on its own; what goes in it is
		# checked on the request. The address check runs unmuted (test_a_customer_without_email...).
		return make_payment_request(dt="Sales Invoice", dn=si, submit_doc=1, return_doc=1,
			**{"mute_email": 1, **kw})

	def _token(self, pr):
		return pr.payment_url.split("#t=", 1)[1]

	# ------------------------------------------------------------------ sending

	def test_submit_addresses_the_customer_and_puts_a_14_day_link_in_the_email(self):
		si = self._invoice()
		pr = self._request(si)
		self.assertEqual(pr.email_to, frappe.db.get_value("Sales Invoice", si, "contact_email"))
		self.assertTrue(pr.payment_url.startswith(frappe.utils.get_url("/pay#t=")))
		self.assertEqual(getdate(pr.pay_link_expires), getdate(add_days(nowdate(), 14)))
		self.assertEqual(pr.pay_link_hash, pay_link._hash(self._token(pr)))
		self.assertNotIn(self._token(pr), pr.pay_link_hash)
		self.assertIn(pr.payment_url, pr.get_message())

	def test_the_customers_primary_contact_is_used_when_the_invoice_has_none(self):
		si = self._invoice("Pay Link Contact Buyer")
		cust = frappe.db.get_value("Sales Invoice", si, "customer")
		contact = frappe.get_doc({"doctype": "Contact", "first_name": "Primary",
			"email_ids": [{"email_id": PRIMARY, "is_primary": 1}],
			"links": [{"link_doctype": "Customer", "link_name": cust}]}).insert(ignore_permissions=True)
		frappe.db.set_value("Customer", cust, "customer_primary_contact", contact.name)
		frappe.db.set_value("Sales Invoice", si, {"contact_email": None, "contact_person": None})
		self.assertEqual(self._request(si, email=None).email_to, PRIMARY)

	def test_a_customer_without_email_is_refused_never_sent_to_the_clerk(self):
		si = self._invoice("Pay Link No Email Buyer")
		frappe.db.set_value("Sales Invoice", si, {"contact_email": None, "contact_person": None})
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._request(si, email=None, mute_email=0)
		self.assertIn("has no email address", str(ctx.exception))

	def test_no_processor_with_a_payment_page_no_link(self):
		si = self._invoice()
		with card_hooks():
			with self.assertRaises(frappe.ValidationError) as ctx:
				self._request(si)
		self.assertIn("card processor", str(ctx.exception))

	# ------------------------------------------------------------------ paying

	def test_the_customer_pays_on_the_page_and_the_approval_books_the_invoice(self):
		si = self._invoice()
		pr = self._request(si)
		token = self._token(pr)
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")

		view = pay_link.load(token)
		self.assertEqual((view["invoice"], view["state"]), (si, "open"))
		out = pay_link.start(token)
		self.assertTrue(out["url"].startswith(PAGE_HOST))
		row = frappe.get_all(api.TERMINAL_PAYMENT, filters={"payment_request": pr.name},
			fields=["instruction_id", "status", "amount"])
		self.assertEqual(len(row), 1)
		self.assertEqual((row[0].status, flt(row[0].amount)), ("IN_PROGRESS", flt(pr.grand_total)))
		# The page sends the customer back to the link, not to the counter's page.
		self.assertTrue(Gateway.calls[-1][2].endswith(pay_link.PAGE))
		# Opening the page again hands back the same charge.
		self.assertEqual(pay_link.start(token)["url"], out["url"])
		self.assertEqual(frappe.db.count(api.TERMINAL_PAYMENT, {"payment_request": pr.name}), 1)

		Gateway.paid[row[0].instruction_id] = flt(pr.grand_total)
		self.assertEqual(pay_link.load(token)["state"], "paid")
		frappe.set_user("Administrator")
		self.assertLessEqual(flt(frappe.db.get_value("Sales Invoice", si, "outstanding_amount")), 0.01)
		pe = frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "payment_entry")
		self.assertTrue(pe)
		self.assertEqual(frappe.db.get_value("Payment Entry", pe, "docstatus"), 1)
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Paid")
		self.assertEqual(pay_link.start(token), {"state": "paid"})

	def test_every_bad_token_gets_the_same_answer(self):
		for token in ("", "short", "x" * 43):
			with self.assertRaises(frappe.ValidationError) as ctx:
				pay_link.load(token)
			self.assertIn("not valid", str(ctx.exception))

	def test_an_expired_link_opens_no_page(self):
		pr = self._request(self._invoice())
		frappe.db.set_value("Payment Request", pr.name, "pay_link_expires", add_days(nowdate(), -1))
		self.assertEqual(pay_link.start(self._token(pr)), {"state": "expired"})
		self.assertFalse(frappe.db.exists(api.TERMINAL_PAYMENT, {"payment_request": pr.name}))

	def test_a_charge_running_at_the_counter_is_not_taken_over(self):
		si = self._invoice()
		pr = self._request(si)
		with patch.object(api, "_check_perm"), patch.object(api, "_check_manager"):
			api.charge_sales_invoice(si, keyed=1)
		with self.assertRaises(frappe.ValidationError) as ctx:
			pay_link.start(self._token(pr))
		self.assertIn(pay_link.UNAVAILABLE, str(ctx.exception))
		self.assertFalse(frappe.db.exists(api.TERMINAL_PAYMENT, {"payment_request": pr.name}))

	# ------------------------------------------------------------------ the sweep

	def test_the_sweep_records_a_payment_the_customer_never_came_back_from(self):
		si = self._invoice()
		pr = self._request(si)
		pay_link.start(self._token(pr))
		handle = frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "instruction_id")
		pay_link.sweep()
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "status"),
			"IN_PROGRESS")
		Gateway.paid[handle] = flt(pr.grand_total)
		pay_link.sweep()
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "status"),
			"CHARGED")
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Paid")

	def test_the_sweep_cancels_an_unpaid_charge_once_the_link_expired(self):
		pr = self._request(self._invoice())
		pay_link.start(self._token(pr))
		frappe.db.set_value("Payment Request", pr.name, "pay_link_expires", add_days(nowdate(), -1))
		pay_link.load(self._token(pr))       # the page never cancels
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "status"),
			"IN_PROGRESS")
		pay_link.sweep()
		self.assertEqual(frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, "status"),
			"CANCELED")
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Requested")

	def _row(self, pr, field="status"):
		return frappe.db.get_value(api.TERMINAL_PAYMENT, {"payment_request": pr.name}, field)

	def test_a_page_left_open_frees_the_invoice_after_an_hour(self):
		si = self._invoice()
		pr = self._request(si)
		pay_link.start(self._token(pr))
		with patch.object(api, "_check_perm"), patch.object(api, "_check_manager"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				api.charge_sales_invoice(si, keyed=1)
		self.assertIn(pr.name, str(ctx.exception))
		pay_link.sweep()
		self.assertEqual(self._row(pr), "IN_PROGRESS")
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "creation",
			add_to_date(now_datetime(), minutes=-(pay_link.OPEN_MINUTES + 5)), update_modified=False)
		pay_link.sweep()
		self.assertEqual(self._row(pr), "CANCELED")
		with patch.object(api, "_check_perm"), patch.object(api, "_check_manager"):
			self.assertTrue(api.charge_sales_invoice(si, keyed=1)["keyed_url"])

	def test_a_payment_submitted_after_the_cancel_is_still_recorded(self):
		pr = self._request(self._invoice())
		pay_link.start(self._token(pr))
		name = self._row(pr, "name")
		frappe.db.set_value(api.TERMINAL_PAYMENT, name, "creation",
			add_to_date(now_datetime(), minutes=-(pay_link.OPEN_MINUTES + 5)), update_modified=False)
		pay_link.sweep()
		Gateway.paid[self._row(pr, "instruction_id")] = flt(pr.grand_total)
		self.assertEqual(pay_link.load(self._token(pr))["state"], "paid")
		self.assertEqual(self._row(pr), "CHARGED")

	def test_a_page_paid_after_its_cancel_is_recorded_before_the_order_changes(self):
		si = self._invoice()
		pr = self._request(si)
		pay_link.start(self._token(pr))
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "status", "CANCELED")
		Gateway.paid[self._row(pr, "instruction_id")] = flt(pr.grand_total)
		with self.assertRaisesRegex(frappe.ValidationError, "just recorded"):
			manual_order.cancel_order(si, "changed their mind")
		self.assertEqual((self._row(pr), frappe.db.get_value("Sales Invoice", si, "docstatus")), ("CHARGED", 1))

	def test_money_taken_but_not_booked_is_never_asked_for_again(self):
		pr = self._request(self._invoice())
		pay_link.start(self._token(pr))
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "status", "CHARGED")
		self.assertEqual(pay_link.load(self._token(pr))["state"], "paid")
		self.assertEqual(pay_link.start(self._token(pr)), {"state": "paid"})

	def test_a_declined_card_is_shown_and_can_be_retried(self):
		pr = self._request(self._invoice())
		token = self._token(pr)
		pay_link.start(token)
		Gateway.declined.add(self._row(pr, "instruction_id"))
		view = pay_link.load(token)
		self.assertEqual((view["state"], view["charge"]), ("open", "declined"))
		self.assertTrue(pay_link.start(token)["url"])
		self.assertEqual(frappe.db.count(api.TERMINAL_PAYMENT, {"payment_request": pr.name}), 2)

	def test_a_reversed_link_charge_puts_the_request_back(self):
		pr = self._request(self._invoice())
		pay_link.start(self._token(pr))
		Gateway.paid[self._row(pr, "instruction_id")] = flt(pr.grand_total)
		pay_link.sweep()
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Paid")
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "status", "VOIDED")
		pay_link.sweep()
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, ["status", "outstanding_amount"]),
			("Requested", flt(pr.grand_total)))

	# ------------------------------------------------------------------ sending from the counter

	def _clerk(self):
		email = "pay-link-clerk@example.com"
		if not frappe.db.exists("User", email):
			u = frappe.get_doc({"doctype": "User", "email": email, "first_name": "Clerk",
				"send_welcome_email": 0, "user_type": "System User"}).insert(ignore_permissions=True)
			u.add_roles("Sales User")
		return email

	def test_a_clerk_sends_a_link_without_payment_request_rights(self):
		si = self._invoice("Pay Link Counter Buyer")
		frappe.db.set_value("Sales Invoice", si, {"contact_email": None, "contact_person": None})
		clerk = self._clerk()
		self.assertFalse(frappe.has_permission("Payment Request", "submit", user=clerk))
		frappe.set_user(clerk)
		self.addCleanup(frappe.set_user, "Administrator")
		# In a web request the session is saved after the response: sending must not empty it.
		frappe.local.session.sid, frappe.local.session.data = "clerk-sid", frappe._dict(csrf_token="t")
		with patch("ffl_integrations.payments.pay_link._queue_link_email") as sent:
			with self.assertRaises(frappe.ValidationError) as ctx:
				pay_link.send_payment_link(si)
			self.assertIn("has no email address", str(ctx.exception))
			out = pay_link.send_payment_link(si, amount=40, email="counter-typed@example.com")
			sent.assert_called_once()
		self.assertEqual((frappe.session.user, frappe.local.session.sid, frappe.local.session.data),
			(clerk, "clerk-sid", {"csrf_token": "t"}))
		frappe.set_user("Administrator")
		pr = frappe.get_doc("Payment Request", out["payment_request"])
		self.assertEqual((pr.docstatus, pr.owner, pr.email_to, flt(pr.grand_total)),
			(1, clerk, "counter-typed@example.com", 40.0))
		self.assertTrue(pr.payment_url and pr.pay_link_hash)
		cust = frappe.db.get_value("Sales Invoice", si, "customer")
		self.assertEqual(frappe.db.get_value("Customer", cust, "email_id"), "counter-typed@example.com")

	def test_a_new_link_replaces_the_unpaid_one(self):
		si = self._invoice()
		with patch("ffl_integrations.payments.pay_link._queue_link_email"):
			first = pay_link.send_payment_link(si, email=f"a-{frappe.generate_hash(length=6)}@example.com")
			second = pay_link.send_payment_link(si)
		self.assertEqual(frappe.db.get_value("Payment Request", first["payment_request"], "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Payment Request", second["payment_request"], "docstatus"), 1)
		pay_link.start(frappe.db.get_value("Payment Request", second["payment_request"],
			"payment_url").split("#t=")[1])
		with patch("ffl_integrations.payments.pay_link._queue_link_email"):
			with self.assertRaises(frappe.ValidationError) as ctx:
				pay_link.send_payment_link(si)
		self.assertIn("open", str(ctx.exception))

	def test_more_than_the_balance_is_refused(self):
		si = self._invoice()
		with self.assertRaises(frappe.ValidationError):
			pay_link.send_payment_link(si, amount=10_000, email="x@example.com")

	def test_a_role_that_never_takes_cards_cannot_send_one(self):
		si = self._invoice()
		email = "pay-link-stock@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc({"doctype": "User", "email": email, "first_name": "Stock",
				"send_welcome_email": 0, "user_type": "System User"}).insert(
				ignore_permissions=True).add_roles("Stock Manager")
		frappe.set_user(email)
		self.addCleanup(frappe.set_user, "Administrator")
		with self.assertRaises(frappe.PermissionError):
			pay_link.send_payment_link(si, email="x@example.com")

	def test_a_page_that_may_still_take_a_card_is_never_replaced(self):
		si = self._invoice()
		mute = patch("ffl_integrations.payments.pay_link._queue_link_email")
		with mute:
			first = pay_link.send_payment_link(si, email=f"b-{frappe.generate_hash(length=6)}@example.com")
		pr = frappe.get_doc("Payment Request", first["payment_request"])
		pay_link.start(self._token(pr))
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "status", "CANCELED")
		with mute, self.assertRaises(frappe.ValidationError):
			pay_link.send_payment_link(si)          # cancelled just now: the page may still be up
		frappe.db.set_value(api.TERMINAL_PAYMENT, self._row(pr, "name"), "creation",
			add_to_date(now_datetime(), minutes=-(pay_link.OPEN_MINUTES + 20)), update_modified=False)
		Gateway.paid[self._row(pr, "instruction_id")] = flt(pr.grand_total)
		with mute, self.assertRaises(frappe.ValidationError):
			pay_link.send_payment_link(si)          # the late payment is booked first: nothing owed
		self.assertEqual(self._row(pr), "CHARGED")

	def test_a_partly_refunded_link_is_replaced(self):
		si = self._invoice()
		mute = patch("ffl_integrations.payments.pay_link._queue_link_email")
		with mute:
			first = pay_link.send_payment_link(si, email=f"c-{frappe.generate_hash(length=6)}@example.com")
		frappe.db.set_value("Payment Request", first["payment_request"],
			{"status": "Partially Paid", "outstanding_amount": 30})
		with mute:
			second = pay_link.send_payment_link(si, amount=30)
		self.assertEqual(frappe.db.get_value("Payment Request", first["payment_request"], "docstatus"), 2)
		self.assertEqual(second["amount"], 30.0)

	def test_a_request_from_before_payment_links_is_replaced(self):
		si = self._invoice()
		old = self._request(si)
		frappe.db.set_value("Payment Request", old.name, {"pay_link_hash": None, "payment_url": None,
			"pay_link_expires": None})
		with patch("ffl_integrations.payments.pay_link._queue_link_email"):
			out = pay_link.send_payment_link(si, email=f"d-{frappe.generate_hash(length=6)}@example.com")
		self.assertEqual(frappe.db.get_value("Payment Request", old.name, "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Payment Request", out["payment_request"], "docstatus"), 1)

	def test_a_typed_staff_address_is_used_but_never_saved_on_the_customer(self):
		si = self._invoice("Pay Link Staff Test Buyer")
		clerk = self._clerk()
		frappe.db.set_value("Sales Invoice", si, {"owner": clerk, "contact_email": None,
			"contact_person": None})
		cust = frappe.db.get_value("Sales Invoice", si, "customer")
		frappe.db.set_value("Customer", cust, "email_id", None)
		with patch("ffl_integrations.payments.pay_link._queue_link_email"):
			out = pay_link.send_payment_link(si, email=clerk)
		self.assertEqual(out["email_to"], clerk)
		self.assertFalse(frappe.db.get_value("Customer", cust, "email_id"))

	def test_the_link_email_is_the_stores_own_with_the_pay_button(self):
		si = self._invoice("Pay Link Mail Buyer", rate=75)
		to = f"e-{frappe.generate_hash(length=6)}@example.com"
		with patch("ffl_integrations.payments.pay_link._queue_link_email") as queued:
			out = pay_link.send_payment_link(si, email=to)
		queued.assert_called_once_with(out["payment_request"])
		pr = frappe.get_doc("Payment Request", out["payment_request"])
		with patch("frappe.sendmail") as mail, patch("frappe.attach_print", return_value={}):
			pay_link.send_link_email(pr.name)
		kw = mail.call_args.kwargs
		mail.return_value.send.assert_called_once()        # sent now, not at the next flush
		self.assertEqual(kw["recipients"], [to])
		self.assertIn(pr.payment_url, kw["message"])
		self.assertIn(si, kw["message"])
		self.assertNotIn("Requesting payment against", kw["message"])
		self.assertEqual((kw["reference_doctype"], kw["reference_name"]), ("Payment Request", pr.name))
		frappe.get_doc("Payment Request", pr.name).cancel()
		with patch("frappe.sendmail") as mail:
			pay_link.send_link_email(pr.name)          # cancelled before the job ran: nothing sent
		mail.assert_not_called()

	def test_cancelling_the_order_cancels_its_payment_link(self):
		si = self._invoice()
		with patch("ffl_integrations.payments.pay_link._queue_link_email"):
			out = pay_link.send_payment_link(si, email=f"f-{frappe.generate_hash(length=6)}@example.com")
		doc = frappe.get_doc("Sales Invoice", si)
		doc.flags.ignore_permissions = True
		doc.cancel()
		self.assertEqual(frappe.db.get_value("Payment Request", out["payment_request"], "docstatus"), 2)
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "docstatus"), 2)

	def test_a_voided_link_charge_puts_the_request_back_at_once(self):
		from ffl_integrations.payments import si_reversal

		pr = self._request(self._invoice())
		pay_link.start(self._token(pr))
		Gateway.paid[self._row(pr, "instruction_id")] = flt(pr.grand_total)
		pay_link.load(self._token(pr))
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Paid")
		with patch.object(api, "_check_refund_perm"):
			si_reversal.void_sales_invoice_charge(self._row(pr, "name"), "test void")
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "status"), "Requested")

	def test_an_order_is_not_cancelled_while_its_link_page_may_take_a_card(self):
		si = self._invoice()
		pr = self._request(si)
		pay_link.start(self._token(pr))
		doc = frappe.get_doc("Sales Invoice", si)
		doc.flags.ignore_permissions = True
		with self.assertRaises(frappe.ValidationError):
			doc.cancel()
		self.assertEqual(frappe.db.get_value("Payment Request", pr.name, "docstatus"), 1)
