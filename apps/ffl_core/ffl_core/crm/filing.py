"""Notes and tasks on a lead or deal the user has open through a share.

From CRM 16.10 a note or task goes only under a record its writer owns, is assigned, or manages
(``crm.permissions.reference_records``). A share does not count there, though Frappe lets the user open and
change the record itself: an employee a conversation was taken over from keeps such a share. For them alone
these hooks let the row be filed, by any door (the Notes card, CRM's Notes and Tasks tabs, the REST API the
store's AI clients use), and share it with them, so they read and correct what they wrote. That share goes when
the record's own does, or when someone moves the row to another record.

Frappe's own permission check on the note or task has passed before the first hook runs. CRM's check reads
``flags.ignore_permissions``, so the flag is on from ``before_validate`` to ``before_save`` and no longer.
``before_save``, not ``validate``: apps' hooks run in the order the site installed them, CRM's after ours on
a site older than CRM.
"""
from __future__ import annotations

import frappe

from ffl_core.crm.deals import DEAL
from ffl_core.crm.mail import LEAD

_FLAG = "ffl_shared_record"     # filed under a record its writer has only through a share
_ASSIGNEE = "ffl_assignee"      # a new task's assignee, until the writer may read the task


def _only_through_share(doctype: str | None, name: str | None) -> bool:
	"""The session user may change this lead or deal, and only because it is shared with them."""
	if doctype not in (LEAD, DEAL) or not name or not frappe.db.exists(doctype, name):
		return False
	return bool(frappe.has_permission(doctype, "write", doc=name)
		and not frappe.has_permission(doctype, "read", doc=name, ignore_share_permissions=True))


def before_validate(doc, method=None) -> None:
	if doc.flags.pop(_FLAG, None):   # a save that failed half way left it on
		doc.flags.ignore_permissions = False
	if doc.flags.ignore_permissions or doc.flags.ignore_validate:
		return
	moved = doc.is_new() or doc.has_value_changed("reference_doctype") or doc.has_value_changed("reference_docname")
	if not moved or not _only_through_share(doc.reference_doctype, doc.reference_docname):
		return
	doc.flags[_FLAG] = True
	doc.flags.ignore_permissions = True
	if doc.is_new() and doc.get("assigned_to"):
		# CRM assigns the task the moment it is written, as a user who may not read it yet: on_update does it.
		doc.flags[_ASSIGNEE] = doc.assigned_to
		doc.assigned_to = None


def before_save(doc, method=None) -> None:
	if doc.flags.get(_FLAG):
		doc.flags.ignore_permissions = False


def on_update(doc, method=None) -> None:
	if not doc.flags.pop(_FLAG, None):
		if doc.has_value_changed("reference_doctype") or doc.has_value_changed("reference_docname"):
			_unshare(doc.doctype, [doc.name])
		return
	_unshare(doc.doctype, [doc.name])   # whoever filed it where it was before
	frappe.share.add_docshare(doc.doctype, doc.name, frappe.session.user, read=1, write=1,
		flags={"ignore_share_permission": 1})
	assignee = doc.flags.pop(_ASSIGNEE, None)
	if assignee:
		doc.db_set("assigned_to", assignee, update_modified=False)
		doc.assign_to()


def record_unshared(doc, method=None) -> None:
	"""DocShare on_trash: a lead or deal is no longer shared with someone (or with everyone), nor are the notes
	and tasks on it. Whoever CRM's own rule lets read one (owner of the record, assignee, manager) needs no share."""
	if doc.share_doctype not in (LEAD, DEAL):
		return
	users = {"user": doc.user}
	if doc.everyone:
		still = frappe.get_all("DocShare", filters={"share_doctype": doc.share_doctype, "share_name": doc.share_name,
			"everyone": 0, "write": 1}, pluck="user")
		users = {"user": ("not in", still or [""])}
	for doctype in ("FCRM Note", "CRM Task"):
		_unshare(doctype, frappe.get_all(doctype, filters={"reference_doctype": doc.share_doctype,
			"reference_docname": doc.share_name}, pluck="name"), **users)


def _unshare(doctype: str, names: list, **users) -> None:
	"""Drop the shares on these rows. An assignee keeps theirs: Frappe gave it with the assignment, and it may be all they have."""
	if not names:
		return
	names = [str(n) for n in names]
	assigned = set(frappe.get_all("ToDo", filters={"reference_type": doctype, "reference_name": ("in", names),
		"status": "Open"}, fields=["reference_name", "allocated_to"], as_list=True))
	for share in frappe.get_all("DocShare", filters={"share_doctype": doctype, "share_name": ("in", names), **users},
			fields=["name", "share_name", "user"]):
		if (share.share_name, share.user) not in assigned:
			frappe.db.delete("DocShare", {"name": share.name})
