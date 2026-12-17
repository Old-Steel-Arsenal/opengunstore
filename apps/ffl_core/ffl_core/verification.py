"""Customer verifications: proof a customer belongs to a category (Military, Law Enforcement,
Medical...), checked at the counter, so a plan sold at that category's price goes only to them.

Off until a store makes a **Verification Category**: with none, nothing here shows or runs.

* **Category** — a name and how many days a verification of it stays valid (default 365).
* **Verify** (Customer form → Verifications, any counter role): :func:`verify_customer` makes a
  Customer Verification — category, method (In person / Document / Other) and an optional
  attachment (kept private). Who verified and the day are the system's; ``valid_until`` = the
  day + the category's days. A verification is kept as made: re-verifying makes a new one, valid
  from its own day. No ID number is stored.
* **Revoke** (managers, with a reason): :func:`revoke_verification`. A revoked verification
  counts for nothing from then on.
* **Valid on a day** — made on or before it, valid until it or later, not revoked
  (:func:`valid_categories`).
* **Plans** — a Membership Plan's ``eligibility`` lists categories; any one of them, valid that
  day, lets the customer buy it (:func:`check_eligible`) and renew it. Where that is checked —
  sign-up, the first invoice, every renewal — and what an expired verification does to a renewal
  (the plan's ``fallback_plan``, else unpaid) is ``ffl_core.membership``. The member prices
  themselves never look at verifications: a member keeps the benefits for the period paid.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, escape_html, getdate, nowdate

from ffl_core.roles import COUNTER_ROLES, CUSTOMER_MANAGER_ROLES

DOCTYPE = "Customer Verification"
CATEGORY = "Verification Category"
ELIGIBILITY = "Membership Plan Eligibility"
METHODS = ("In person", "Document", "Other")
READ_ROLES = COUNTER_ROLES + ("Accounts User", "Accounts Manager")
# The error a sign-up or renewal raises for want of a verification: the panel offers Verify on it.
NOT_VERIFIED_TITLE = "Verification needed"


def plan_categories(plan: str) -> list[str]:
	"""The categories *plan* asks for (any one of them), in the plan's order; [] = anyone."""
	if not plan:
		return []
	return frappe.get_all(ELIGIBILITY, filters={"parent": plan, "parenttype": "Membership Plan",
		"parentfield": "eligibility"}, pluck="category", order_by="idx asc")


def valid_categories(customer: str, day=None) -> dict:
	"""{category: the latest valid_until} of *customer*'s verifications valid on *day* (default
	today): made on or before it, valid until it or later, not revoked."""
	day = getdate(day or nowdate())
	out: dict = {}
	for r in frappe.get_all(DOCTYPE, filters={"customer": customer or "", "revoked": 0,
			"verified_on": ("<=", day), "valid_until": (">=", day)}, fields=["category", "valid_until"]):
		if r.category not in out or getdate(r.valid_until) > getdate(out[r.category]):
			out[r.category] = getdate(r.valid_until)
	return out


def missing(customer: str, plan: str, day=None) -> list[str]:
	"""The categories *plan* asks for when *customer* has none of them valid on *day*, else []."""
	wanted = plan_categories(plan)
	if not wanted:
		return []
	have = valid_categories(customer, day)
	return [] if any(c in have for c in wanted) else wanted


def valid_until(customer: str, plan: str, day=None):
	"""The last day *customer*'s verification for *plan* stays valid, counting from *day*
	(the latest of the plan's categories valid that day); None when the plan asks for none or
	none is valid on *day*."""
	wanted = plan_categories(plan)
	have = valid_categories(customer, day)
	days = [have[c] for c in wanted if c in have]
	return max(days) if days else None


def check_eligible(customer: str, plan: str, day=None) -> None:
	"""Refuse when *plan* asks for a verification *customer* does not have on *day*."""
	need = missing(customer, plan, day)
	if need:
		name = frappe.db.get_value("Customer", customer, "customer_name") or customer
		frappe.throw(_("{0} needs a current verification ({1}) for {2}.").format(escape_html(name),
			escape_html(" / ".join(need)), escape_html(plan)), title=_(NOT_VERIFIED_TITLE))


# ------------------------------------------------------------------ counter actions


def _attach(name: str, file_url: str) -> None:
	"""Attach the file the caller just uploaded to the verification, made private. Only a file of
	the caller's that is attached to nothing yet: never someone else's, never another record's."""
	f = frappe.get_all("File", filters={"file_url": file_url, "owner": frappe.session.user,
		"attached_to_name": ("is", "not set")}, pluck="name", order_by="creation desc", limit=1)
	if not f:
		frappe.throw(_("Upload the attachment again."))
	doc = frappe.get_doc("File", f[0])
	doc.update({"attached_to_doctype": DOCTYPE, "attached_to_name": name, "attached_to_field": "attachment",
		"is_private": 1})
	doc.save(ignore_permissions=True)
	frappe.db.set_value(DOCTYPE, name, "attachment", doc.file_url, update_modified=False)


@frappe.whitelist(methods=["POST"])
def verify_customer(customer: str, category: str, method: str = "In person", attachment: str | None = None) -> dict:
	"""Record that the counter checked *customer*'s proof of *category* today.

	Args:
	    customer: Customer name (document id).
	    category: Verification Category name.
	    method: In person / Document / Other.
	    attachment: file_url of a file the caller has just uploaded (optional); kept private.

	Returns:
	    The customer's verifications, as :func:`get_verifications`.
	"""
	frappe.only_for(COUNTER_ROLES)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	if not customer or not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer {0} not found.").format(escape_html(customer or "")))
	days = frappe.db.get_value(CATEGORY, category or "", "valid_days")
	if days is None:
		frappe.throw(_("Verification category {0} not found.").format(escape_html(category or "")))
	if method not in METHODS:
		frappe.throw(_("Pick how it was verified: {0}.").format(", ".join(METHODS)))
	today = getdate(nowdate())
	doc = frappe.get_doc({"doctype": DOCTYPE, "customer": customer, "category": category, "method": method,
		"verified_by": frappe.session.user, "verified_on": today, "valid_until": add_days(today, cint(days))})
	doc.flags.via_verification = True
	doc.insert(ignore_permissions=True)
	if attachment:
		_attach(doc.name, attachment)
	return get_verifications(customer)


@frappe.whitelist(methods=["POST"])
def revoke_verification(verification: str, reason: str) -> dict:
	"""Revoke a verification (managers): it counts for nothing from now on.

	Args:
	    verification: Customer Verification name.
	    reason: Why (required).

	Returns:
	    The customer's verifications, as :func:`get_verifications`.
	"""
	frappe.only_for(CUSTOMER_MANAGER_ROLES)
	if not (reason or "").strip():
		frappe.throw(_("Give the reason."))
	name = frappe.db.get_value(DOCTYPE, verification or "", "name", for_update=True)
	if not name:
		frappe.throw(_("Verification {0} not found.").format(escape_html(verification or "")))
	doc = frappe.get_doc(DOCTYPE, name)
	if cint(doc.revoked):
		frappe.throw(_("{0} is already revoked.").format(doc.name))
	doc.update({"revoked": 1, "revoked_by": frappe.session.user, "revoked_on": getdate(nowdate()),
		"revoke_reason": reason.strip()})
	doc.flags.via_verification = True
	doc.save(ignore_permissions=True)
	return get_verifications(doc.customer)


@frappe.whitelist()
def get_verifications(customer: str) -> dict:
	"""A customer's verifications and the categories a store checks, for the Customer form.

	Args:
	    customer: Customer name (document id).

	Returns:
	    {categories: [{name, valid_days}], rows: [{name, category, method, verified_by,
	    verified_by_name, verified_on, valid_until, valid: counts today, revoked, revoked_by,
	    revoked_by_name, revoked_on, revoke_reason, attachment: the file's url, managers only}],
	    can_revoke}.
	"""
	frappe.only_for(READ_ROLES)
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	manager = bool(set(frappe.get_roles()) & set(CUSTOMER_MANAGER_ROLES))
	today = getdate(nowdate())
	rows = frappe.get_all(DOCTYPE, filters={"customer": customer or ""}, fields=["name", "category", "method",
		"verified_by", "verified_on", "valid_until", "revoked", "revoked_by", "revoked_on", "revoke_reason",
		"attachment"], order_by="verified_on desc, creation desc")
	from frappe.utils import get_fullname

	for r in rows:
		r.valid = not cint(r.revoked) and getdate(r.verified_on) <= today <= getdate(r.valid_until)
		r.verified_by_name = get_fullname(r.verified_by) if r.verified_by else None
		r.revoked_by_name = get_fullname(r.revoked_by) if r.revoked_by else None
		if not manager:
			r.attachment = None
	return {"categories": frappe.get_all(CATEGORY, fields=["name", "valid_days"], order_by="name asc"),
		"rows": rows, "can_revoke": manager}
