"""Membership Plan — what a membership costs and how it bills. Rules: ``ffl_core.membership``."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, flt


def _make_item(name: str) -> str:
	"""A non-stock service item named *name* (a free code: "name", then "name 2", ...); saving the
	plan then points it at the membership accounts and sets its price (membership.sync_plan_item).
	Its tax follows the store's default, like any other service item."""
	from ffl_core.setup.tax import SERVICE_GROUP

	if not frappe.db.exists("Item Group", SERVICE_GROUP):
		from ffl_core.setup.item_groups import ensure as ensure_item_groups
		ensure_item_groups()
	code, n = name.strip()[:130], 1
	while frappe.db.exists("Item", code):
		n += 1
		code = f"{name.strip()[:126]} {n}"
	# The Item's own name, not *code*: a store naming items by series gets a series name.
	return frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": code, "item_group": SERVICE_GROUP,
		"stock_uom": "Nos", "is_stock_item": 0, "has_serial_no": 0, "is_sales_item": 1, "is_purchase_item": 0,
		"include_item_in_manufacturing": 0, "description": code}).insert(ignore_permissions=True).name


class MembershipPlan(Document):
	def validate(self):
		if flt(self.price) <= 0:
			frappe.throw(_("Set the price per period."))
		self._check_term()
		# A store does not make the billed items by hand: an empty one is made here.
		if not self.item:
			self.item = _make_item(self.plan_name)
		self._check_item(self.item)
		self._validate_fees()
		self._check_not_another_plans_item()
		if cint(self.grace_enabled) and cint(self.grace_days) <= 0:
			frappe.throw(_("Set how many grace days a failed renewal gets (more than 0), or switch the grace "
				"period off."))
		if not cint(self.grace_enabled):
			self.grace_days = 0
		self.max_members = cint(self.max_members) or 1
		if self.max_members < 1:
			frappe.throw(_("People per Membership is at least 1 (the holder)."))
		self._check_members_fit()
		if self.terms_template:
			tpl = frappe.db.get_value("Agreement Template", self.terms_template, ["scope", "active"], as_dict=True)
			if not tpl or tpl.scope != "Per document":
				frappe.throw(_("{0} must be a Per document agreement: it is signed for each membership.").format(
					escape_html(self.terms_template)))
		self._check_eligibility()
		from ffl_core.membership_benefits import validate_plan_benefits

		validate_plan_benefits(self)
		before = self.get_doc_before_save()
		if before and (before.item != self.item or before.billing_period != self.billing_period
				or cint(before.term_months) != cint(self.term_months)) \
				and frappe.db.exists("Membership", {"plan": self.name}):
			frappe.throw(_("This plan already has members: its billed item, billing period and term stay. Make a "
				"new plan instead."))

	def _check_term(self) -> None:
		from ffl_core.membership import check_term

		self.term_months = check_term(self.billing_period, self.term_months)

	def _check_eligibility(self) -> None:
		"""The renewal fallback is an ordinary plan: one that asks for no verification itself, so a
		renewal that falls back never needs another fallback."""
		if not self.get("eligibility"):
			self.fallback_plan = None
			return
		if not self.fallback_plan:
			return
		if self.fallback_plan == self.name:
			frappe.throw(_("A plan cannot fall back to itself."))
		from ffl_core.verification import plan_categories

		if plan_categories(self.fallback_plan):
			frappe.throw(_("{0} asks for a verification too: renewals without one fall back to a plan that "
				"does not.").format(escape_html(self.fallback_plan)))

	def _check_members_fit(self) -> None:
		"""Fewer people per membership than a live membership already shares is refused: remove members
		first (a company holder takes no place)."""
		before = self.get_doc_before_save()
		if not before or cint(self.max_members) >= cint(before.max_members or 1):
			return
		from ffl_core.membership import LIVE, member_places, people_on

		for m in frappe.db.sql("""select m.name, m.customer, m.plan, count(r.name) as n from `tabMembership` m
				join `tabMembership Member` r on r.parent = m.name and r.parenttype = 'Membership'
				where m.plan = %s and m.status in %s group by m.name, m.customer, m.plan""",
				(self.name, LIVE), as_dict=True):
			if m.n > member_places(m, self.max_members):
				people = people_on(m, m.n)
				frappe.throw(_("Membership {0} has {1} people. Remove members before setting fewer than {1}.").format(
					m.name, people), title=_("People per Membership"))

	def _check_item(self, code: str) -> None:
		row = frappe.db.get_value("Item", code, ["is_stock_item", "has_serial_no", "is_firearm", "disabled"],
			as_dict=True)
		if not row:
			frappe.throw(_("Item {0} not found.").format(escape_html(code)))
		if cint(row.is_stock_item) or cint(row.has_serial_no) or cint(row.is_firearm):
			frappe.throw(_("{0} must be a non-stock service item.").format(escape_html(code)))
		if cint(row.disabled):
			frappe.throw(_("{0} is disabled.").format(escape_html(code)))

	def _validate_fees(self) -> None:
		"""Each fee row: an amount, a label (from when it is charged, left empty) and its own
		service item (made, left empty), never the plan's billed item nor another row's."""
		from ffl_core.membership import FEE_CHARGES, fee_default_label

		seen = set()
		for fee in self.get("fees") or []:
			where = _("Fee row {0}").format(fee.idx)
			if fee.charge not in FEE_CHARGES:
				frappe.throw(_("{0}: pick when it is charged.").format(where))
			if flt(fee.amount) <= 0:
				frappe.throw(_("{0}: set the amount (more than 0).").format(where))
			fee.label = (fee.label or "").strip() or fee_default_label(fee.charge)
			if not fee.item:
				fee.item = _make_item(_("{0} {1}").format(self.plan_name, fee.label))
			if fee.item == self.item:
				frappe.throw(_("{0}: a fee needs its own item, not the plan's billed item.").format(where))
			if fee.item in seen:
				frappe.throw(_("{0}: {1} is already another fee of this plan.").format(where, escape_html(fee.item)))
			seen.add(fee.item)
			self._check_item(fee.item)

	def _check_not_another_plans_item(self) -> None:
		fee_items = {f.item for f in self.get("fees") or [] if f.item}
		others = frappe.get_all("Membership Plan", filters={"name": ("!=", self.name or "")}, fields=["name", "item"])
		for other in others:
			if other.item in fee_items:
				frappe.throw(_("{0} is plan {1}'s billed item and cannot be a fee.").format(
					escape_html(other.item), escape_html(other.name)))
		taken = {other.item: other.name for other in others}
		for row in frappe.get_all("Membership Plan Fee", filters={"parenttype": "Membership Plan",
				"parent": ("!=", self.name or "")}, fields=["parent", "item"]):
			taken.setdefault(row.item, row.parent)
		if self.item in taken:
			frappe.throw(_("{0} is already billed by plan {1}: each plan needs its own item.").format(
				escape_html(self.item), escape_html(taken[self.item])))

	def on_update(self):
		from ffl_core.membership import sync_plan_item

		sync_plan_item(self)
		before = self.get_doc_before_save()
		turned_on = cint(self.active) and not (before and cint(before.active))
		if turned_on and not frappe.db.exists("Membership Plan", {"active": 1, "name": ("!=", self.name)}):
			from ffl_core.setup.membership import apply_deferred_settings

			changed = apply_deferred_settings()
			if changed:
				frappe.msgprint("<br>".join([_("Memberships defer their revenue day by day, so Accounts Settings "
					"were changed:")] + [escape_html(c) for c in changed]), title=_("Accounts Settings"),
					indicator="blue")
