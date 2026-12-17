"""Customer verifications and the plans that ask for one (ffl_core/verification.py, the gates in
ffl_core/membership.py): validity days, revoke, sign-up refused without one, and a renewal whose
verification ran out — moved to the fallback plan, or not billed.

Site tests against the real doctypes; only the clock (``nowdate`` in both modules) is stubbed.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

import frappe
from frappe.utils import getdate

from ffl_core import membership as ms
from ffl_core import verification as vf
from ffl_core.tests.test_customer_profile import _uniq, _user
from ffl_core.tests.test_membership import _Base, _pay, _plan, _sell


@contextmanager
def _on(day):
	with patch("ffl_core.membership.nowdate", return_value=day), \
			patch("ffl_core.verification.nowdate", return_value=day):
		yield


def _category(days=365) -> str:
	return frappe.get_doc({"doctype": vf.CATEGORY, "category_name": _uniq("Military"),
		"valid_days": days}).insert(ignore_permissions=True).name


class _VBase(_Base):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.category = _category()
		cls.regular = _plan(price=60, fee=0)
		cls.military = _plan(price=50, fee=0, grace_enabled=1, grace_days=3,
			eligibility=[{"category": cls.category}])
		cls.military_fb = _plan(price=50, fee=0, eligibility=[{"category": cls.category}],
			fallback_plan=cls.regular.name)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("verification_test")
		self.addCleanup(frappe.db.rollback, save_point="verification_test")

	def _verify(self, day, category=None, customer=None):
		with _on(day):
			vf.verify_customer(customer or self.customer, category or self.category, "In person")
		return frappe.get_all(vf.DOCTYPE, filters={"customer": customer or self.customer},
			pluck="name", order_by="creation desc", limit=1)[0]


class Records(_VBase):
	def test_valid_from_the_day_through_valid_until(self):
		self._verify("2026-01-10")
		row = frappe.get_all(vf.DOCTYPE, filters={"customer": self.customer},
			fields=["verified_on", "valid_until", "verified_by"])[0]
		self.assertEqual((getdate(row.verified_on), getdate(row.valid_until), row.verified_by),
			(date(2026, 1, 10), date(2027, 1, 10), "Administrator"))
		self.assertTrue(vf.missing(self.customer, self.military.name, "2026-01-09"))
		self.assertFalse(vf.missing(self.customer, self.military.name, "2026-01-10"))
		self.assertFalse(vf.missing(self.customer, self.military.name, "2027-01-10"))   # last day
		self.assertTrue(vf.missing(self.customer, self.military.name, "2027-01-11"))    # the day after
		self.assertFalse(vf.missing(self.customer, self.regular.name, "2030-01-01"))     # asks for none

	def test_reverifying_counts_from_the_new_day(self):
		self._verify("2026-01-10")
		self._verify("2026-12-01")
		self.assertFalse(vf.missing(self.customer, self.military.name, "2027-12-01"))
		self.assertEqual(vf.valid_until(self.customer, self.military.name, "2027-01-05"), date(2027, 12, 1))

	def test_kept_as_made_and_only_through_the_api(self):
		name = self._verify("2026-01-10")
		doc = frappe.get_doc(vf.DOCTYPE, name)
		doc.valid_until = "2030-01-01"
		with self.assertRaises(frappe.ValidationError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": vf.DOCTYPE, "customer": self.customer, "category": self.category,
				"method": "Other", "verified_on": "2020-01-01", "valid_until": "2099-01-01"}).insert(ignore_permissions=True)

	def test_revoke_is_for_managers_and_ends_it(self):
		name = self._verify("2026-01-10")
		clerk = _user("verify-clerk@example.com", "Sales User")
		frappe.set_user(clerk)
		with _on("2026-02-01"):
			row = vf.get_verifications(self.customer)["rows"][0]
			self.assertEqual((row.verified_by_name, row.attachment), ("Administrator", None))
			self.assertFalse(vf.get_verifications(self.customer)["can_revoke"])
			with self.assertRaises(frappe.PermissionError):
				vf.revoke_verification(name, "fake card")
		frappe.set_user("Administrator")
		with _on("2026-02-01"):
			with self.assertRaises(frappe.ValidationError):
				vf.revoke_verification(name, " ")
			vf.revoke_verification(name, "fake card")
		self.assertTrue(vf.missing(self.customer, self.military.name, "2026-02-01"))


class SignUp(_VBase):
	def test_refused_without_a_current_verification(self):
		with _on("2026-11-15"), self.assertRaises(frappe.ValidationError) as ctx:
			ms.start_membership(self.customer, self.military.name)
		self.assertIn(self.category, str(ctx.exception))
		self._verify("2026-11-15")
		_m, si = _sell(self.customer, self.military.name, start="2026-11-15")
		self.assertEqual(frappe.db.get_value("Sales Invoice", si, "grand_total"), 50)

	def test_revoked_between_start_and_invoice_refuses_the_invoice(self):
		name = self._verify("2026-11-15")
		with _on("2026-11-15"):
			m = ms.start_membership(self.customer, self.military.name)["name"]
			vf.revoke_verification(name, "wrong person")
			with self.assertRaises(frappe.ValidationError):
				ms.invoice_membership(m)
			self.assertEqual(ms._row(frappe.get_doc(ms.DOCTYPE, m))["needs_verification"], [self.category])

	def test_plan_fallback_must_ask_for_no_verification(self):
		with self.assertRaises(frappe.ValidationError):
			_plan(price=40, fee=0, eligibility=[{"category": self.category}], fallback_plan=self.military.name)
		p = _plan(price=40, fee=0, fallback_plan=self.regular.name)
		self.assertIsNone(p.fallback_plan)                   # no eligibility, no fallback


class Renewal(_VBase):
	def _active(self, plan, start="2026-11-15"):
		m, si = _sell(self.customer, plan, start=start)
		_pay(si)
		frappe.db.set_value(ms.DOCTYPE, m, "auto_renew", 1)
		return m

	def test_expired_without_fallback_is_not_billed_and_goes_past_due(self):
		self._verify("2025-12-14")                           # valid until 2026-12-14
		m = self._active(self.military.name)
		with _on("2026-12-15"):
			self.assertEqual(ms.renew_memberships().get(ms.NOT_VERIFIED), 1)
			with self.assertRaises(frappe.ValidationError) as ctx:
				ms.invoice_renewal(m)                        # the counter cannot take the old price either
			self.assertIn("verification", str(ctx.exception))
		doc = frappe.get_doc(ms.DOCTYPE, m)
		self.assertEqual((doc.status, doc.plan, len(doc.invoices)), (ms.PAST_DUE, self.military.name, 1))
		self.assertIn("verification", doc.last_charge_status)
		# Verified again: the next run gets past the check (no card here, so it stops there).
		self._verify("2026-12-16")
		with _on("2026-12-16"):
			self.assertEqual(ms.renew_memberships().get(ms.NO_CARD), 1)
			inv = ms.invoice_renewal(m)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv["sales_invoice"], "grand_total"), 50)

	def test_expired_with_fallback_renews_on_the_fallback_plan(self):
		self._verify("2025-12-14")
		m = self._active(self.military_fb.name)
		with _on("2026-12-15"):
			inv = ms.invoice_renewal(m)
		si = frappe.get_doc("Sales Invoice", inv["sales_invoice"])
		self.assertEqual((si.items[0].item_code, si.grand_total), (self.regular.item, 60))
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "plan"), self.regular.name)
		self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": ms.DOCTYPE, "reference_name": m,
			"content": ("like", f"%{self.regular.name}%")}))

	def test_no_fallback_to_a_plan_with_fewer_places_than_members(self):
		from ffl_core.tests.test_customer_profile import _customer

		family = _plan(price=90, fee=0, max_members=3, eligibility=[{"category": self.category}],
			fallback_plan=self.regular.name)                 # regular: 1 person
		self._verify("2025-12-14")
		m = self._active(family.name)
		with _on("2026-11-20"):
			ms.add_member(m, _customer().name)
		with _on("2026-12-15"), self.assertRaises(frappe.ValidationError):
			ms.invoice_renewal(m)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "plan"), family.name)

	def test_valid_on_the_renewal_day_renews_as_is(self):
		self._verify("2025-12-15")                           # valid until 2026-12-15, the renewal day
		m = self._active(self.military_fb.name)
		with _on("2026-12-15"):
			inv = ms.invoice_renewal(m)
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv["sales_invoice"], "grand_total"), 50)
		self.assertEqual(frappe.db.get_value(ms.DOCTYPE, m, "plan"), self.military_fb.name)

	def test_needs_attention_and_the_reminder_warn_ahead(self):
		frappe.db.set_value("Customer", self.customer, "email_id", "verify-reminder@example.com")
		yearly = _plan(period=ms.YEARLY, price=550, fee=0, eligibility=[{"category": self.category}])
		self._verify("2026-11-15")                           # valid until 2027-11-15, renewal 2027-11-15
		m = self._active(yearly.name)
		with _on("2027-11-01"):
			self.assertNotIn(m, [r["membership"] for r in ms.needs_attention()["rows"]])
		frappe.db.set_value(vf.DOCTYPE, {"customer": self.customer}, "valid_until", "2027-11-14")
		with _on("2027-11-01"):
			row = next(r for r in ms.needs_attention()["rows"] if r["membership"] == m)
		self.assertIn("Verification runs out", row["reason"])
		self.assertFalse(row["can_retry"] or row["can_cancel"] or row["can_drop"])
		with patch("ffl_core.membership.frappe.sendmail") as sendmail, _on("2027-11-08"):
			ms.send_renewal_reminders()
		self.assertIn("verify again", sendmail.call_args.kwargs["message"])

	def test_customer_form_has_its_own_section(self):
		from ffl_core.setup import agreements

		agreements.ensure()
		meta = frappe.get_meta("Customer")
		self.assertEqual(meta.get_field("section_customer_verifications").fieldtype, "Section Break")
		self.assertEqual(meta.get_field("customer_verifications_html").fieldtype, "HTML")
