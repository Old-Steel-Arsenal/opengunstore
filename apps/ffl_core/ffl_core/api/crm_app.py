"""Endpoints of the store's CRM pages (``/conversations``): the lists, a conversation, who has it, the people,
search, each person's own choices and the store's CRM settings (``ffl_core.crm.conversations``,
``ffl_core.crm.version``). The pages also call ``ffl_core.api.crm``, which Frappe CRM's pages share."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from ffl_core.crm import conversations, version
from ffl_core.roles import CRM_ROLES

NAMES_LIMIT = 200


def _dict(value, what: str) -> dict:
	value = frappe.parse_json(value) if isinstance(value, str) else value
	if not isinstance(value, dict):
		frappe.throw(_("{0} must be an object.").format(what))
	return value


@frappe.whitelist()
def counts() -> dict:
	"""The numbers beside the lists in the sidebar.

	Returns:
	    dict: {"inbox": waiting with nobody on them, "mine": yours not finished, "sell": open sell requests,
	    "other": mail not sorted yet}. Only records you may read.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.counts()


@frappe.whitelist()
def conversation_list(view: str = "inbox", status: str = "open", assigned: str = "", start: int = 0,
		count: int = 50) -> dict:
	"""A page of conversations (CRM Deals).

	Args:
	    view: "inbox" (a customer waits and nobody has it), "mine", "sell" (sell requests) or "all".
	    status: For "all": "open", "closed" or "any".
	    assigned: For "all": a user, or "nobody".
	    start: How many to skip.
	    count: How many to return.

	Returns:
	    dict: {"rows": [{"name", "title", "subject", "text": the summary or the start of the newest mail, "status",
	    "finished", "sell", "waiting_since", "modified", "assignees": [{"user", "name"}], "my_note": your own note on it,
	    "unread": a customer's message you have not opened}], "more": there are more}. The longest waiting first; "all" the last changed first.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.listed(view, status, assigned, cint(start), cint(count))


@frappe.whitelist()
def other_mail(category: str = "", start: int = 0) -> dict:
	"""A page of mail that is no conversation (CRM Leads not converted), newest first, 50 at a time.

	Args:
	    category: A CRM Mail Category, "unsorted" for mail not filed yet, or empty for all filed mail.
	    start: How many to skip.

	Returns:
	    dict: {"rows": [{"name", "title", "email", "subject", "text", "category": None when not filed,
	    "modified"}], "more"}.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.other_mail(category, cint(start))


@frappe.whitelist()
def conversation(doctype: str, name: str) -> dict:
	"""One conversation, or one piece of other mail: its emails, notes, open tasks and files.

	Args:
	    doctype: "CRM Deal" or "CRM Lead".
	    name: The record's name.

	Returns:
	    dict: {"moved_to": the CRM Deal} for a lead that became one, else {"doctype", "name", "title", "first_name",
	    "email", "phone", "contact", "status", "finished", "done": closed by hand, "waiting_since", "subject",
	    "category", "assignees", "can_write", "sell": a sell request's {"gun", "stage", "offer", "currency",
	    "details", "photos"} or None, "mails": oldest first [{"name", "ours", "sender", "sender_name", "to", "cc",
	    "bcc", "subject", "html": as stored, not cleaned, "at", "status", "scheduled", "can_change", "attachments"}],
	    "notes": [{"name", "text", "by", "at", "pinned"}], "tasks": [{"name", "title", "due", "assigned_to"}],
	    "my_note", "files", "unread_to": for ``mark_read`` when a customer's message is new to you, else None}.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.conversation(doctype, name)


@frappe.whitelist(methods=["POST"])
def mark_read(name: str, read_to: str) -> None:
	"""You have read a conversation: it is no longer unread in your lists. Nobody else's change.

	Args:
	    name: The CRM Deal's name.
	    read_to: The "unread_to" ``conversation`` gave. A message that came after it stays unread.

	Returns:
	    None: Nothing.
	"""
	frappe.only_for(CRM_ROLES)
	conversations.mark_read(name, read_to)


@frappe.whitelist(methods=["POST"])
def assign(names: list | str, user: str) -> dict:
	"""Give conversations to someone: they become the owner, and are told as on any assignment. People already on
	a conversation stay on it.

	Args:
	    names: The CRM Deals' names (a list, or that list as JSON), 200 at most.
	    user: A Sales User or Sales Manager.

	Returns:
	    dict: {"assigned": how many}. Refused, with nothing changed, when you may not change one of them.
	"""
	frappe.only_for(CRM_ROLES)
	names = frappe.parse_json(names) if isinstance(names, str) else names
	if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
		frappe.throw(_("Pick the conversations to assign."))
	if len(names) > NAMES_LIMIT:
		frappe.throw(_("Assign at most {0} conversations at a time.").format(NAMES_LIMIT))
	return conversations.assign(list(dict.fromkeys(names)), user)


@frappe.whitelist(methods=["POST"])
def unassign(name: str, user: str | None = None) -> list[dict]:
	"""Take someone off a conversation. With nobody left on it a waiting customer is back in the Inbox.

	Args:
	    name: The CRM Deal's name.
	    user: Who. Everyone when left out.

	Returns:
	    list: Who is on it now: [{"user", "name"}].
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.unassign(name, user)


@frappe.whitelist(methods=["POST"])
def reopen(name: str) -> str:
	"""Open a conversation again that was closed by hand.

	Args:
	    name: The CRM Deal's name.

	Returns:
	    str: Its stage now. A deal Won or Lost stays as it is.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.reopen(name)


@frappe.whitelist(methods=["POST"])
def make_conversation(lead: str, user: str | None = None) -> str:
	"""Make a conversation of a piece of other mail, by CRM's own conversion.

	Args:
	    lead: The CRM Lead's name.
	    user: Who gets it. Nobody when left out: it waits in the Inbox.

	Returns:
	    str: The CRM Deal's name.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.make_conversation(lead, user or None)


@frappe.whitelist(methods=["POST"])
def file_mail(lead: str, category: str) -> None:
	"""File a piece of mail as other mail.

	Args:
	    lead: The CRM Lead's name.
	    category: A CRM Mail Category.

	Returns:
	    None. Refused for mail that is a conversation already.
	"""
	frappe.only_for(CRM_ROLES)
	conversations.file_mail(lead, category)


@frappe.whitelist(methods=["POST"])
def finish_task(task: str) -> None:
	"""Mark a CRM Task done.

	Args:
	    task: The CRM Task's name.

	Returns:
	    None. Refused for a task you may not change.
	"""
	frappe.only_for(CRM_ROLES)
	conversations.finish_task(task)


@frappe.whitelist()
def people(q: str = "", start: int = 0) -> dict:
	"""The people who have a conversation, or every contact a search finds, 50 at a time.

	Args:
	    q: Part of a name, email address or phone number.
	    start: How many to skip.

	Returns:
	    dict: {"rows": [{"name": the Contact, "title", "email", "phone", "open": open conversations}], "more"}.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.people(q, cint(start))


@frappe.whitelist()
def person(contact: str) -> dict:
	"""One contact: their conversations, and what the store knows of them as a customer.

	Args:
	    contact: The Contact's name.

	Returns:
	    dict: {"name", "title", "email", "phone", "customer": as deal_customer_summary's customer, without "holds"
	    and "html", or None, "conversations": [{"name", "subject", "text", "status", "finished", "modified",
	    "assignees"}]}. Never an ID number, date of birth, 4473 or NICS.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.person(contact)


@frappe.whitelist()
def search(q: str) -> dict:
	"""People and conversations a text finds: names, email addresses, phone numbers and mail subjects.

	Args:
	    q: Two characters at least.

	Returns:
	    dict: {"people": as people's rows, "conversations": [{"name", "title", "subject", "status"}]}, 8 of each at most.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.search(q)


@frappe.whitelist(methods=["POST"])
def save_prefs(values: dict | str) -> dict:
	"""Change your own choices on the CRM pages.

	Args:
	    values: Any of {"version": "old" or "new", which CRM links open in, "start": "/inbox" or "/mine",
	        "order": "newest" or "oldest" mail first, "theme": "light" or "dark"} (or that as JSON).

	Returns:
	    dict: All your choices.
	"""
	frappe.only_for(CRM_ROLES)
	return version.save_prefs(_dict(values, "values"))


@frappe.whitelist()
def settings() -> dict:
	"""The store's CRM settings (Lead Mail Settings), as the Settings page edits them.

	Returns:
	    dict: {"values": the fields and tables, "locked": the ones only a System Manager may change, "collectors": the Email Accounts that receive mail}. Sales Manager
	    or System Manager.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.settings()


@frappe.whitelist(methods=["POST"])
def save_settings(values: dict | str) -> dict:
	"""Change the store's CRM settings; the ones not named stay.

	Args:
	    values: {field: value} of what settings returns; a table's value is all its rows (or that as JSON).

	Returns:
	    dict: As settings. Refused without write on Lead Mail Settings, or by its own checks.
	"""
	frappe.only_for(CRM_ROLES)
	return conversations.save_settings(_dict(values, "values"))
