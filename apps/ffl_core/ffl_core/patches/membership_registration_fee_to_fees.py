"""A Membership Plan's registration fee (``registration_item`` / ``registration_fee``, gone from the
doctype) becomes a Sign-up only row of its Fees table. The two columns stay in the table, unread."""
import frappe
from frappe.utils import flt

from ffl_core.membership import SIGN_UP

PLAN, FEE = "Membership Plan", "Membership Plan Fee"


def execute():
	if not (frappe.db.has_column(PLAN, "registration_item") and frappe.db.has_column(PLAN, "registration_fee")):
		return
	move(frappe.db.sql(f"""select name, registration_item, registration_fee from `tab{PLAN}`
		where ifnull(registration_item, '') != '' and registration_fee > 0""", as_dict=True))


def move(plans) -> int:
	"""Add a Sign-up only fee row for each of *plans* ({name, registration_item, registration_fee})
	that has no row for that item yet. Returns how many rows were added."""
	added = 0
	for plan in plans:
		if not plan.registration_item or flt(plan.registration_fee) <= 0 \
				or frappe.db.exists(FEE, {"parenttype": PLAN, "parent": plan.name, "item": plan.registration_item}):
			continue
		idx = frappe.db.sql(f"select ifnull(max(idx), 0) from `tab{FEE}` where parenttype = %s and parent = %s",
			(PLAN, plan.name))[0][0]
		# Written directly: the plan's validate also checks things this move does not touch.
		frappe.get_doc({"doctype": FEE, "parenttype": PLAN, "parentfield": "fees", "parent": plan.name,
			"idx": int(idx) + 1, "label": "Registration fee", "charge": SIGN_UP, "item": plan.registration_item,
			"amount": flt(plan.registration_fee)}).db_insert()
		added += 1
	return added
