"""Install / migrate plumbing for ffl_core.marketing."""
from __future__ import annotations

import frappe

from ffl_core.marketing import CONTACT


def ensure() -> None:
	"""after_install / after_migrate: the marketing staff role, the automatic emails' templates, and Marketing Contact's tags column as ``text``.

	The role (``roles.MARKETING_ROLE``) has Desk access; its permissions are the marketing DocTypes' own
	DocPerms, so every store gets the same role with the same reach.

	Frappe adds ``_user_tags`` to a table on its first tag, as a 140-character column; a contact with a
	dozen tags outgrows it, and adding the column mid-request is DDL (an implicit commit). Made here
	instead, once, wide, and widened if Frappe already added the narrow one."""
	ensure_role()
	ensure_templates()
	if not frappe.db.table_exists(CONTACT):
		return
	table = f"tab{CONTACT}"
	column = frappe.db.sql("""select data_type from information_schema.columns
		where table_schema = database() and table_name = %s and column_name = '_user_tags'""", table)
	if column and column[0][0].lower() == "text":
		return
	frappe.db.sql_ddl(f"alter table `{table}` {'modify' if column else 'add'} column `_user_tags` text")


def ensure_templates() -> None:
	"""Each automatic email's Marketing Template, from its factory content, when the store has none of that
	name or has never saved the one it has (``automations.seed_templates``); one the store saved is never
	touched. A failure is logged and
	does not stop the migration: the automation stays Off until someone turns it on anyway."""
	from ffl_core.marketing import automations

	frappe.db.savepoint("mkt_seed_templates")
	try:
		automations.seed_templates()
	except Exception:
		frappe.db.rollback(save_point="mkt_seed_templates")
		frappe.log_error(title="Marketing templates not seeded", message=frappe.get_traceback())


def ensure_role() -> None:
	"""The marketing staff role exists, with Desk access (a role sync from the DocTypes makes it too)."""
	from ffl_core.roles import MARKETING_ROLE

	if not frappe.db.exists("Role", MARKETING_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": MARKETING_ROLE, "desk_access": 1}).insert(
			ignore_permissions=True)
