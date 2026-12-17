"""Member prices on the Item and Item Group forms: a window onto the plans' benefit rows.

The rules live only in each Membership Plan's benefit table (``membership_benefits``); these forms
show the rows that reach the item or group and add, change or remove the ones that name it, by
saving the plan, so the plan's own checks run (``validate_plan_benefits``: no 0 on a taxed item,
the under-cost warning). Nothing is stored on the Item or the Item Group.

* **Item** — every benefit row that covers the item at the register: rows naming the item
  (``Item``), its group or a parent group (``Item Group``), and price lists that price it
  (``Price List``). A gun priced one by one only takes rows naming its Item (``_covers``). Each
  row carries the member price :func:`membership_benefits.price_line` gives one stock unit today,
  its day rule aside: the regular price, the plan's deal, the item's Max Discount and the no-0-on-a-
  taxed-item rule all applied. Items never member-priced (membership fees, deposit and trade-in
  lines) show nothing.
* **Item Group** — the rows naming the group, and those naming a parent group.
* **Writes** — only rows naming this item or group (``Applies To`` = the form's doctype); a row
  that reaches it another way is changed on its plan. Writing takes a manager role and write
  permission on the Membership Plan; reading, the Memberships panel's roles.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt, nowdate

from ffl_core import membership_benefits as mb
from ffl_core.membership import READ_ROLES

PLAN = "Membership Plan"
# Who may change a member price here: the roles that write a Membership Plan (its DocPerms).
WRITE_ROLES = ("Sales Manager", "System Manager")
FORMS = {"Item": mb.ON_ITEM, "Item Group": mb.ON_GROUP}
# What the forms write; Price-list price needs a price list, so it stays on the plan.
TYPES = (mb.PERCENT, mb.AMOUNT, mb.FIXED)
_FIELDS = """b.name, b.parent as plan, coalesce(p.plan_name, p.name) as plan_name, p.active, b.idx, b.applies_to,
	b.item, b.item_group, b.price_list, b.benefit_type, b.value, b.uses_per_day, b.uses_period, b.for_guests, b.days,
	b.label"""


def _check_form(doctype: str, name: str) -> None:
	if doctype not in FORMS:
		frappe.throw(_("Member prices are set on an Item or an Item Group."))
	if not name or not frappe.db.exists(doctype, name):
		frappe.throw(_("{0} {1} not found.").format(_(doctype), escape_html(name or "")))


def _groups_up(group: str, include_self: bool = True) -> list[str]:
	"""*group* and the groups above it (a group benefit covers its sub-groups)."""
	lft, rgt = frappe.db.get_value("Item Group", group, ["lft", "rgt"]) or (0, 0)
	if not lft:
		return [group] if include_self else []
	op = "<=" if include_self else "<"
	return frappe.db.sql_list(f"""select name from `tabItem Group` where lft {op} %s and rgt {op.replace('<', '>')} %s
		order by lft""", (lft, rgt))


def _rows(where: str, values: dict) -> list:
	return frappe.db.sql(f"""select {_FIELDS} from `tabMembership Plan Benefit` b
		join `tabMembership Plan` p on p.name = b.parent
		where b.parenttype = 'Membership Plan' and ({where})
		order by p.active desc, p.plan_name asc, b.idx asc""", values, as_dict=True)


def _source(b, applies_to: str, name: str) -> tuple[str, str | None]:
	"""(``source``, ``via``): Direct, or the group / price list the row reaches this record through."""
	if b.applies_to == applies_to and (b.item if applies_to == mb.ON_ITEM else b.item_group) == name:
		return "Direct", None
	return b.applies_to, b.item_group if b.applies_to == mb.ON_GROUP else b.price_list


def _item_rows(item_code: str) -> tuple[list, dict]:
	cache: dict = {}
	item = mb._item(item_code, cache)
	if not item or mb._never_priced(item, cache):
		return [], {"never": 1}
	per_gun = bool(cint(item.has_serial_no) and not cint(item.uniform_sell_price))
	groups = [] if per_gun or not item.item_group else _groups_up(item.item_group)
	lists = [] if per_gun else frappe.db.sql_list("""select distinct price_list from `tabItem Price`
		where item_code = %s and selling = 1""", item_code)
	rows = _rows("""(b.applies_to = 'Item' and b.item = %(item)s)
		or (b.applies_to = 'Item Group' and b.item_group in %(groups)s)
		or (b.applies_to = 'Price List' and b.price_list in %(lists)s)""",
		{"item": item_code, "groups": tuple(groups) or ("",), "lists": tuple(lists) or ("",)})
	doc = mb._quote_doc(None, nowdate())
	line = frappe._dict(item_code=item_code, qty=1, uom=item.stock_uom, stock_uom=item.stock_uom,
		conversion_factor=1)
	list_rate = None
	for b in rows:
		# The member price on the benefit's own days: the Days column says which.
		res = mb.price_line(doc, line, None, held=[(frappe._dict(b, days=None),
			frappe._dict(name=None, plan=b.plan, plan_name=b.plan_name))], cache=cache, guest=bool(cint(b.for_guests)))
		list_rate = flt(res.list_rate) if flt(res.list_rate) > 0 else list_rate
		b.member_price = flt(res.rate) if flt(res.list_rate) > 0 else None
	if list_rate is None:
		list_rate = flt(mb.price_line(doc, line, None, held=[], cache=cache).list_rate) or None
	return rows, {"list_rate": list_rate, "per_gun": int(per_gun)}


def _group_rows(group: str) -> list:
	return _rows("b.applies_to = 'Item Group' and b.item_group in %(groups)s",
		{"groups": tuple(_groups_up(group)) or ("",)})


@frappe.whitelist()
def get_member_prices(doctype: str, name: str) -> dict:
	"""The member prices that reach an Item or an Item Group, for the form's Member prices section.

	Args:
	    doctype: "Item" or "Item Group".
	    name: The Item code or the Item Group name.

	Returns:
	    {"rows": [{"name", "plan", "plan_name", "active", "applies_to", "item", "item_group",
	    "price_list", "benefit_type", "value", "uses_per_day", "uses_period", "for_guests", "days", "label",
	    "source" ("Direct",
	    "Item Group" or "Price List"), "via" (that group or price list, else null), "editable",
	    "member_price" (Item only: one stock unit today, its day rule aside; null without a
	    price)}], "plans": active plans [{"name", "plan_name"}] the form can add a row to,
	    "can_edit", "list_rate" (Item: the regular price today), "per_gun" (Item: a gun priced one
	    by one, which only takes rows naming its Item), "never" (Item: never member-priced, nothing
	    to show)}.
	"""
	frappe.only_for(READ_ROLES)
	_check_form(doctype, name)
	frappe.has_permission(doctype, "read", doc=name, throw=True)
	if doctype == "Item":
		rows, extra = _item_rows(name)
	else:
		rows, extra = _group_rows(name), {}
	can_edit = bool(set(WRITE_ROLES) & set(frappe.get_roles())) and bool(frappe.has_permission(PLAN, "write"))
	for b in rows:
		b.source, b.via = _source(b, FORMS[doctype], name)
		b.editable = int(can_edit and b.source == "Direct" and b.benefit_type in TYPES)
		b.value, b.uses_per_day, b.for_guests = flt(b.value), cint(b.uses_per_day), cint(b.for_guests)
		b.uses_period = b.uses_period or mb.DAY
	plans = frappe.get_all(PLAN, filters={"active": 1}, fields=["name", "plan_name"],
		order_by="plan_name asc") if can_edit and not extra.get("never") else []
	return {"rows": rows, "plans": plans, "can_edit": int(can_edit), **extra}


def _benefit_row(plan, benefit: str, applies_to: str, name: str):
	row = next((b for b in plan.get("benefits") or [] if b.name == benefit), None)
	if not row:
		frappe.throw(_("That member price is no longer on plan {0}. Reload the form.").format(
			escape_html(plan.plan_name or plan.name)))
	if _source(row, applies_to, name)[0] != "Direct":
		frappe.throw(_("That member price is set on plan {0}. Change it there.").format(
			escape_html(plan.plan_name or plan.name)))
	return row


@frappe.whitelist(methods=["POST"])
def save_member_price(doctype: str, name: str, plan: str, benefit_type: str, value: float,
		uses_per_day: int = 0, days: str | None = None, label: str | None = None,
		benefit: str | None = None, uses_period: str | None = None, for_guests: int = 0) -> dict:
	"""Add or change a member price for an Item or an Item Group.

	The price is a benefit row naming the record on the plan, saved through the plan, so its checks
	and warnings run.

	Args:
	    doctype: "Item" or "Item Group".
	    name: The Item code or the Item Group name.
	    plan: The Membership Plan.
	    benefit_type: "Percent off", "Amount off" or "Fixed price".
	    value: The percentage, the amount off or the price, per stock unit.
	    uses_per_day: Stock units a member gets it for in each period (0 = no limit).
	    days: Only on these days ("Sat, Sun"); blank = every day.
	    label: The reason shown on the sale; blank = the plan's default ("Member 10% (Basic)").
	    benefit: The row to change; blank = add a row.
	    uses_period: What the limit counts per: "Day" (blank), "Week", "Month" or "Membership period".
	    for_guests: 1 = a guest pass: prices the guests a member brings, counted for the member.

	Returns:
	    get_member_prices' answer for the form.

	Permissions:
	    Sales Manager or System Manager, with write permission on the Membership Plan. Only a row
	    naming this Item / Item Group is changed here.
	"""
	frappe.only_for(WRITE_ROLES)
	_check_form(doctype, name)
	if benefit_type not in TYPES:
		frappe.throw(_("Pick Percent off, Amount off or Fixed price."))
	doc = frappe.get_doc(PLAN, plan)
	doc.check_permission("write")
	if doctype == "Item" and mb._never_priced(mb._item(name, {}), {}):
		frappe.throw(_("{0} never takes a member price.").format(escape_html(name)))
	values = {"benefit_type": benefit_type, "value": flt(value), "uses_per_day": cint(uses_per_day),
		"uses_period": (uses_period or "").strip() or mb.DAY, "for_guests": 1 if cint(for_guests) else 0,
		"days": (days or "").strip() or None, "label": (label or "").strip() or None}
	if benefit:
		_benefit_row(doc, benefit, FORMS[doctype], name).update(values)
	else:
		field = "item" if doctype == "Item" else "item_group"
		doc.append("benefits", {"applies_to": FORMS[doctype], field: name, **values})
	doc.save()
	return get_member_prices(doctype, name)


@frappe.whitelist(methods=["POST"])
def delete_member_price(doctype: str, name: str, plan: str, benefit: str) -> dict:
	"""Remove a member price for an Item or an Item Group (the plan's benefit row that names it).

	Args:
	    doctype: "Item" or "Item Group".
	    name: The Item code or the Item Group name.
	    plan: The Membership Plan.
	    benefit: The benefit row.

	Returns:
	    get_member_prices' answer for the form.

	Permissions:
	    Sales Manager or System Manager, with write permission on the Membership Plan. Only a row
	    naming this Item / Item Group is removed here.
	"""
	frappe.only_for(WRITE_ROLES)
	_check_form(doctype, name)
	doc = frappe.get_doc(PLAN, plan)
	doc.check_permission("write")
	doc.remove(_benefit_row(doc, benefit, FORMS[doctype], name))
	doc.save()
	return get_member_prices(doctype, name)
