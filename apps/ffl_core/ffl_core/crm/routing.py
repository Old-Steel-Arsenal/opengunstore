"""Who gets a customer's mail, as it arrives: Lead Mail Settings › Who handles what.

The table lists each employee and, in the manager's words, the mail they handle. When a customer's mail
lands on a lead or deal nobody owns (``crm.mail.route``), a short background job asks the providers of
``gunshop_crm_mail_route`` (docs/extensions/hooks.md) whom of them it is for, and assigns the record
to that employee (``crm.assignments.give``: they are told as on any assignment). No answer (no provider, a
failure, or an employee not on the table) gives it to Lead Mail Settings › Unclaimed mail goes to, at once.
With the table empty nothing happens here: the two-hour rule (``crm.assignments.assign_unclaimed``) stays
the only one, and it still catches whatever this misses.

A record with an owner is left alone: a returning customer's new deal goes to whoever had them last
(``crm.deals.previous_owner``). So is Other mail and mail from a machine.

The provider is given the mail's subject and its text (2000 characters, through
``crm.sensitive.redact``) and the table; no address, name, phone or record.
"""
from __future__ import annotations

import frappe

from ffl_core.crm import TITLE, installed
from ffl_core.crm.assignments import DEFAULT_ASSIGNEE, SETTINGS, give
from ffl_core.crm.deals import DEAL
from ffl_core.crm.mail import LEAD, OWNER_FIELD, is_automated

HOOK = "gunshop_crm_mail_route"
TABLE = "crm_mail_handlers"
BODY_LIMIT = 2000
SUBJECT_LIMIT = 300
WHY = "New customer mail"


def handlers() -> list[dict]:
	"""``[{"user", "handles"}]``: the table's enabled employees."""
	if not frappe.get_meta(SETTINGS).has_field(TABLE):
		return []
	rows = frappe.get_cached_doc(SETTINGS).get(TABLE) or []
	return [{"user": r.user, "handles": r.handles or ""} for r in rows
		if r.user and frappe.db.get_value("User", r.user, "enabled")]


def mail_routed(doc, target) -> None:
	"""``crm.mail.route``: a received mail just went on *target*. When nobody owns it and the table is filled
	in, the job that assigns it is queued after the commit. Never raises."""
	try:
		if not target or target[0] not in (LEAD, DEAL) or not installed():
			return
		if doc.get("sent_or_received") != "Received" or doc.get("communication_type") != "Communication":
			return
		if frappe.db.get_value(*target, OWNER_FIELD[target[0]]) or not handlers():
			return
		from ffl_core.crm.mail import _is_other_mail
		from ffl_core.crm.reply_draft import _address

		if _is_other_mail(*target) or is_automated(_address(doc.get("sender"))):
			return
		frappe.enqueue("ffl_core.crm.routing.assign_new", queue="short", enqueue_after_commit=True,
			doctype=target[0], name=target[1], communication=doc.name)
	except Exception:
		frappe.log_error(title=f"[{TITLE}] Mail not queued for assignment: {doc.name}", message=frappe.get_traceback())


def _mail(communication: str) -> dict:
	from ffl_core.crm import sensitive
	from ffl_core.utils import html_to_plain_text

	c = frappe.db.get_value("Communication", communication, ["subject", "content"], as_dict=True) or frappe._dict()
	body = html_to_plain_text(c.content or "").strip()[:BODY_LIMIT]
	return {"subject": sensitive.redact((c.subject or "")[:SUBJECT_LIMIT]), "body": sensitive.redact(body)}


def _ask(context: dict) -> str | None:
	"""The first provider's pick that is one of the table's employees, else None."""
	allowed = {h["user"] for h in context["staff"]}
	for hook in frappe.get_hooks(HOOK):
		try:
			answer = frappe.get_attr(hook)(context)
		except Exception:
			frappe.log_error(title=f"{HOOK} provider failed: {hook}")
			continue
		user = answer.get("user") if isinstance(answer, dict) else None
		if user in allowed:
			return user
	return None


def pick(communication: str, staff: list[dict]) -> str | None:
	"""Whom the mail goes to: the providers' pick, else the settings' Unclaimed mail goes to (an enabled user),
	else None."""
	user = _ask({"mail": _mail(communication), "staff": staff})
	if user:
		return user
	fallback = frappe.db.get_single_value(SETTINGS, DEFAULT_ASSIGNEE)
	return fallback if fallback and frappe.db.get_value("User", fallback, "enabled") else None


def assign_new(doctype: str, name: str, communication: str) -> str | None:
	"""Background job: assign a record that still has no owner. Returns whom it went to."""
	if not frappe.db.exists(doctype, name) or frappe.db.get_value(doctype, name, OWNER_FIELD[doctype]):
		return None   # someone took it meanwhile
	staff = handlers()
	if not staff:
		return None
	user = pick(communication, staff)
	if user and give(doctype, name, user, WHY):
		return user
	return None
