"""Which conversations hold a customer's message their reader has not opened, for the store's CRM pages.

Each person's own: a conversation is unread for them until they open it or answer it themselves; a colleague's
reading or answer changes nothing. How far someone has read is a CRM Conversation Read, the creation of the
newest message they were shown. Without one, everything before :data:`SINCE` (this shipped to the site) or
before their account was made counts as read. Reading in Frappe CRM's own pages is not seen here.
"""
from __future__ import annotations

import frappe
from frappe.utils import get_datetime, now

from ffl_core.crm import digest, reply_draft
from ffl_core.crm.deals import DEAL
from ffl_core.crm.inquiries import EVENT_FIELD
from ffl_core.crm.mail import LEAD

READ = "CRM Conversation Read"
SINCE = "ffl_crm_unread_since"   # site default: messages before it are nobody's unread


def start() -> None:
	"""Count from now on, once per site (``crm.setup.ensure``): the mail already there is not all unread."""
	if not frappe.db.get_default(SINCE):
		frappe.db.set_default(SINCE, now())


def newest(rows: list) -> dict[str, str]:
	"""{deal: the creation of its newest message the session user has not read}, only the unread ones. *rows*:
	deals with ``name`` and ``lead``, whose messages from before the deal stay on the lead."""
	since, user = frappe.db.get_default(SINCE), frappe.session.user
	if not since or not rows:
		return {}
	floor = max(get_datetime(since), get_datetime(frappe.db.get_value("User", user, "creation")))
	of = {(DEAL, r.name): r.name for r in rows} | {(LEAD, r.lead): r.name for r in rows if r.lead}
	names = [name for _doctype, name in of]
	read = dict(frappe.get_all(READ, filters={"user": user, "deal": ["in", [r.name for r in rows]]},
		fields=["deal", "read_to"], as_list=True))
	came: dict[str, list] = {}
	for m in frappe.get_all("Communication", filters={"reference_doctype": ["in", [DEAL, LEAD]], "reference_name": ["in", names],
			"communication_type": "Communication", "communication_medium": "Email", "creation": [">", floor]},
			fields=["reference_doctype", "reference_name", "creation", "sender", "sent_or_received", "owner"]):
		deal = of.get((m.reference_doctype, m.reference_name))
		if not deal:
			continue
		if not digest._ours(m):
			came.setdefault(deal, []).append(m.creation)
		elif m.owner == user:   # answered, in either CRM
			read[deal] = max(read.get(deal) or floor, m.creation)
	# A website inquiry that left no email is a note.
	for n in frappe.get_all(reply_draft.NOTE, filters={"reference_doctype": ["in", [DEAL, LEAD]], "reference_docname": ["in", names],
			EVENT_FIELD: ["is", "set"], "creation": [">", floor]}, fields=["reference_doctype", "reference_docname", "creation"]):
		if deal := of.get((n.reference_doctype, n.reference_docname)):
			came.setdefault(deal, []).append(n.creation)
	return {deal: str(max(at)) for deal, at in came.items() if max(at) > (read.get(deal) or floor)}


def mark(deal: str, read_to: str) -> None:
	"""The session user has read *deal* up to *read_to*, as :func:`newest` gave it. Never moves back."""
	read_to, user = min(get_datetime(read_to), get_datetime(now())), frappe.session.user
	row = frappe.db.get_value(READ, {"user": user, "deal": deal}, ["name", "read_to"], as_dict=True)
	if not row:
		# Named by the pair: of two tabs opened at once, the second insert is dropped.
		frappe.get_doc({"doctype": READ, "user": user, "deal": deal, "read_to": read_to}).insert(
			ignore_permissions=True, ignore_if_duplicate=True)   # the caller's own
	elif read_to > row.read_to:
		frappe.db.set_value(READ, row.name, "read_to", read_to)
