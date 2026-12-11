"""The marketing list as a whole: adding a batch of contacts (:func:`import_contacts`) and the numbers
at a glance (:func:`overview`).

An import only ever adds: a new contact, a blank name, a tag, a consent. It goes through the same
functions as every other path (``contacts.get_or_create``, ``contacts.set_status``, ``tags.add``), so a
contact that unsubscribed, bounced or complained is left exactly as it is, tags included. The one-off
move from the previous email plugin, with its statuses, requests and campaign history, is
``marketing.migrate``.
"""
from __future__ import annotations

from collections import Counter

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Sum
from pypika.terms import Case

from ffl_core.marketing import CONTACT, campaigns, contacts, tags
from ffl_core.utils import commit

# lazy: one call, one transaction, one document write per contact; upgrade path: chunked commits and
# a background job when a list of tens of thousands has to come in at once.
MAX_ROWS = 5000
IMPORT = "import"
LISTED = 50   # addresses listed per category in the report


def import_contacts(rows, *, tag_names=(), consent_channel: str | None = None, source: str | None = None,
		write: bool = False) -> dict:
	"""Add *rows* (``[{email, first_name, last_name}]``) to the marketing list; the report.

	Each address not on file becomes a ``Not Subscribed`` contact whose source is ``import`` or
	``import:<source>``; a blank first or last name is filled, never overwritten. Every contact gets
	*tag_names*. With *consent_channel* (where these people agreed to marketing email, in a word or
	two) a ``Not Subscribed`` contact becomes ``Subscribed`` with that channel on its consent; one
	already ``Subscribed`` keeps the consent it has. A contact that is ``Unsubscribed``, ``Bounced`` or
	``Complained`` is not touched at all. Every contact the import changed gets one ``Imported`` event.

	With *write* False nothing is written and the report is exactly what the real run then reports:
	``rows``, ``created`` / ``existing`` (contacts not suppressed), ``subscribed`` (moved to
	Subscribed), ``already_subscribed``, ``left_not_subscribed`` (no consent channel given),
	``kept_suppressed`` with ``suppressed`` (their addresses), ``invalid`` / ``duplicates`` (rows
	skipped, the text as given), ``tagged`` (per tag, how many contacts it is new to), ``unchanged``."""
	if not isinstance(rows, list) or len(rows) > MAX_ROWS:
		frappe.throw(_("Send a list of at most {0} contacts.").format(MAX_ROWS), title=_("Import refused"))
	channel = contacts.plain_text(consent_channel, 60)
	label = contacts.plain_text(source, 60)
	origin = f"{IMPORT}:{label}" if label else IMPORT
	report = {"dry_run": not write, "rows": len(rows), "created": 0, "existing": 0, "subscribed": 0,
		"already_subscribed": 0, "left_not_subscribed": 0, "kept_suppressed": 0, "unchanged": 0, "suppressed": [],
		"invalid": [], "duplicates": [], "tagged": Counter()}
	seen: set[str] = set()
	if write:
		frappe.db.savepoint("mkt_list_import")
	try:
		for row in rows:
			_row(row if isinstance(row, dict) else {"email": row}, report, seen, list(tag_names), channel, origin, write)
	except Exception:
		if write:
			frappe.db.rollback(save_point="mkt_list_import")
		raise
	if write:
		commit()
	for key in ("suppressed", "invalid", "duplicates"):
		report[key] = report[key][:LISTED]
	report["tagged"] = dict(sorted(report["tagged"].items()))
	return report


def _row(row: dict, report: dict, seen: set[str], wanted: list[str], channel: str, origin: str, write: bool) -> None:
	email = contacts.normalize_email(row.get("email") if isinstance(row.get("email"), str) else "")
	if not email:
		report["invalid"].append(contacts.clip(row.get("email")))
		return
	if email in seen:
		report["duplicates"].append(email)
		return
	seen.add(email)
	current = frappe.db.get_value(CONTACT, email, ["status", "first_name", "last_name"], as_dict=True)
	status = current.status if current else contacts.NOT_SUBSCRIBED
	if contacts.is_suppressed(status):
		report["kept_suppressed"] += 1
		report["suppressed"].append(email)
		return
	report["existing" if current else "created"] += 1
	names = {key: contacts.plain_text(row.get(key) if isinstance(row.get(key), str) else "") for key in ("first_name", "last_name")}
	fills = [key for key, value in names.items() if value and not (current or {}).get(key)]
	have = tags.of(email) if current else []
	new_tags = [tag for tag in wanted if tag not in have]
	for tag in new_tags:
		report["tagged"][tag] += 1
	subscribe = bool(channel) and status != contacts.SUBSCRIBED
	if status == contacts.SUBSCRIBED:
		report["already_subscribed"] += 1
	else:
		report["subscribed" if subscribe else "left_not_subscribed"] += 1
	if current and not (fills or new_tags or subscribe):
		report["unchanged"] += 1
		return
	if not write:
		return
	contact = contacts.get_or_create(email, **names, source=origin)
	if subscribe:
		contacts.set_status(contact, contacts.SUBSCRIBED, channel=channel,
			detail=contacts.event_detail(channel=channel, source=origin, by=frappe.session.user))
	tags.add(email, *new_tags)
	contacts.log_event(email, contacts.IMPORTED, detail=contacts.event_detail(source=origin, tags=new_tags,
		consent_channel=channel if subscribe else None, by=frappe.session.user))


def overview(campaign_limit: int = 5) -> dict:
	"""The list at a glance: ``contacts`` (how many in each status, and ``total``), ``tags`` (per tag:
	``contacts`` and how many of them are ``subscribed``, largest first), ``campaigns`` (the latest
	Marketing Campaigns with their status, times and ``campaigns.stats``), and ``cannot_send`` (why a
	campaign would not go out right now, or None)."""
	contact, link = frappe.qb.DocType(CONTACT), frappe.qb.DocType("Tag Link")
	counts = dict(frappe.qb.from_(contact).select(contact.status, Count("*")).groupby(contact.status).run())
	by_status = {status: counts.get(status, 0) for status in contacts.STATUSES}
	subscribed = Sum(Case().when(contact.status == contacts.SUBSCRIBED, 1).else_(0))
	tag_rows = (frappe.qb.from_(link).join(contact).on(contact.name == link.document_name)
		.select(link.tag, Count("*"), subscribed).where(link.document_type == CONTACT)
		.groupby(link.tag).orderby(subscribed, order=frappe.qb.desc).orderby(link.tag)).run()
	latest = frappe.get_all(campaigns.CAMPAIGN, fields=["name", "title", "status", "template", "scheduled_at", "started_at",
		"finished_at", "last_error"], order_by="modified desc", limit=campaign_limit)
	return {
		"contacts": {**by_status, "total": sum(by_status.values())},
		"tags": [{"tag": tag, "contacts": total, "subscribed": int(active or 0)} for tag, total, active in tag_rows],
		"campaigns": [{"campaign": row.name, **{k: v for k, v in row.items() if k != "name"},
			"stats": campaigns.stats(row.name)} for row in latest],
		"cannot_send": campaigns.cannot_send(),
	}
