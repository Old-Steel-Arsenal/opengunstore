"""Marketing on the Desk and the connector: the Marketing Contact form's Unsubscribe and Resubscribe
buttons, the Marketing line on the Customer form, and the marketing reads and writes the POS connector's
tools call (find contacts, one contact, tags, a recorded consent, reminder requests, importing a batch
of contacts, the list at a glance). Templates and campaigns are in ``api/marketing_campaigns.py``.

Every status change goes through ``marketing.contacts.set_status``, the one function that changes a
contact's status; the form's status field is read-only. Tags go through ``marketing.tags``, requests
through ``marketing.requests``. A contact that is not on file is refused, never made. Nothing here sends
email.
"""
from __future__ import annotations

from collections import Counter

import frappe
from frappe import _
from frappe.query_builder.functions import Count
from frappe.utils import escape_html

from ffl_core.marketing import CONTACT, EVENT, REQUEST, enabled
from ffl_core.marketing import campaigns, contacts, custom_emails, customers, lists, requests, tags
from ffl_core.roles import MARKETING_MANAGER_ROLES, MARKETING_ROLES

CONTACT_FIELDS = ("email", "first_name", "last_name", "status", "source", "consent_at", "consent_channel",
	"status_changed_at", "status_reason", "customer", "creation")
EVENT_FIELDS = ("kind", "occurred_at", "mail", "campaign", "detail")
MAX_LIMIT = 200
MAX_BULK = 500   # contacts per call of the list's bulk actions: one page of the Desk list at most
# lazy: the tag filter sends the list the tagged addresses; upgrade path past this: filter on the server.
MAX_TAGGED = 20000


def _existing(contact) -> str:
	name = contacts.normalize_email(contact)
	if not name or not frappe.db.exists(CONTACT, name):
		frappe.throw(_("No marketing contact {0}.").format(escape_html(contacts.clip(contact))), frappe.DoesNotExistError)
	return name


@frappe.whitelist(methods=["POST"])
def unsubscribe(contact: str, reason: str | None = None) -> dict:
	"""Stop marketing email to a contact.

	Its status becomes Unsubscribed, with who did it and the reason on the log. A contact already
	Unsubscribed, Bounced or Complained is left as it is.

	Args:
	    contact: The Marketing Contact (its email address).
	    reason: Why, in a few words. Optional.

	Returns:
	    {"contact": the address, "status": the status now, "changed": False when it was already
	    suppressed}.
	"""
	frappe.only_for(MARKETING_ROLES)
	name = _existing(contact)
	changed = contacts.retried(contacts.set_status, name, contacts.UNSUBSCRIBED, reason=reason,
		detail=contacts.event_detail(reason=reason, by=frappe.session.user, via="desk"))
	return {"contact": name, "status": frappe.db.get_value(CONTACT, name, "status"), "changed": changed}


@frappe.whitelist(methods=["POST"])
def resubscribe(contact: str, reason: str) -> dict:
	"""Put a suppressed contact back to Subscribed.

	For a contact that unsubscribed, bounced or complained. The reason is required and goes on the log
	with who did it.

	Args:
	    contact: The Marketing Contact (its email address).
	    reason: Why this contact may be emailed again.

	Returns:
	    {"contact": the address, "status": "Subscribed"}. Refused for a contact that is not suppressed.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	name = _existing(contact)
	if not contacts.is_suppressed(frappe.db.get_value(CONTACT, name, "status")):
		frappe.throw(_("Only a contact that unsubscribed, bounced or complained can be resubscribed."))
	contacts.set_status(name, contacts.SUBSCRIBED, reason=reason, manual=True, channel="manual")
	return {"contact": name, "status": frappe.db.get_value(CONTACT, name, "status")}


@frappe.whitelist()
def customer_card(customer: str) -> dict | None:
	"""The line the Customer form shows about a customer's marketing email.

	Nothing (None) when marketing is off, the user may not read Marketing Contacts or the customer,
	or no marketing contact is linked to the customer.

	Args:
	    customer: The Customer's name.

	Returns:
	    {"status": the contact's status, "tags": its tags, "text": the line to show, "contact": the
	    Marketing Contact (its email address) to open}, or None.
	"""
	if not frappe.db.exists("Customer", customer) or not frappe.has_permission(CONTACT, "read") \
			or not frappe.has_permission("Customer", "read", doc=customer):
		return None
	card = customers.card(customer, with_contact=True)
	return {**card, "text": customers.card_text(card)} if card else None


def _require_enabled() -> None:
	if not enabled():
		frappe.throw(_("Marketing is switched off on this store (Marketing Settings › Enabled)."),
			title=_("Marketing is off"))


def _limit(value, default: int) -> int:
	return min(max(frappe.utils.cint(value) or default, 1), MAX_LIMIT)


def _tag_list(value) -> list[str]:
	"""A list of tags from a list or a JSON / comma-separated string; refused when one is not a slug."""
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.strip().startswith("[") else value.split(",")
	values = [str(v).strip() for v in (value or []) if str(v).strip()]
	bad = [v for v in values if not tags.is_slug(v)]
	if bad:
		frappe.throw(_("Not a tag: {0}. A tag is lowercase letters, digits and dashes, up to 60.").format(
			escape_html(", ".join(contacts.clip(v, 60) for v in bad))))
	return list(dict.fromkeys(values))


@frappe.whitelist(methods=["GET"])
def find_contacts(email: str | None = None, name: str | None = None, tag: str | None = None,
		status: str | None = None, source: str | None = None, limit: int = 20, start: int = 0) -> dict:
	"""Find marketing contacts, newest first.

	Any of the filters, together. Refused while marketing is switched off.

	Args:
	    email: Part of the email address.
	    name: Part of the first or last name.
	    tag: A tag the contact has (exact).
	    status: Not Subscribed, Subscribed, Unsubscribed, Bounced or Complained.
	    source: Where the contact first came from; a prefix ("fluentform" matches "fluentform:3").
	    limit: How many to return (at most 200).
	    start: How many to skip, for the next page.

	Returns:
	    {"total": how many contacts match, "contacts": [{email, first_name, last_name, status, source,
	    consent_at, consent_channel, status_changed_at, status_reason, customer, creation, tags}]}.
	"""
	frappe.has_permission("Marketing Contact", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	if status and status not in contacts.STATUSES:
		frappe.throw(_("Unknown marketing status: {0}").format(escape_html(contacts.clip(status))))
	c = frappe.qb.DocType(CONTACT)
	where = []
	if email and email.strip():
		where.append(c.name.like(f"%{contacts.clip(email).lower()}%"))
	if name and name.strip():
		like = f"%{contacts.clip(name)}%"
		where.append(c.first_name.like(like) | c.last_name.like(like))
	if status:
		where.append(c.status == status)
	if source and source.strip():
		where.append(c.source.like(f"{contacts.clip(source)}%"))
	if tag and tag.strip():
		link = frappe.qb.DocType("Tag Link")
		where.append(c.name.isin(frappe.qb.from_(link).select(link.document_name)
			.where((link.document_type == CONTACT) & (link.tag == tag.strip()))))
	count = frappe.qb.from_(c).select(Count("*"))
	rows = frappe.qb.from_(c).select(*(c[f] for f in CONTACT_FIELDS))
	for condition in where:
		count, rows = count.where(condition), rows.where(condition)
	rows = rows.orderby(c.creation, order=frappe.qb.desc).orderby(c.name) \
		.limit(_limit(limit, 20)).offset(max(frappe.utils.cint(start), 0)).run(as_dict=True)
	for row in rows:
		row["tags"] = tags.of(row["email"])
	return {"total": count.run()[0][0], "contacts": rows}


@frappe.whitelist(methods=["GET"])
def contact_card(contact: str, events: int = 20) -> dict:
	"""One marketing contact: its record, tags, latest events and the reminders still waiting.

	Refused while marketing is switched off.

	Args:
	    contact: The Marketing Contact (its email address).
	    events: How many of the latest events to return (at most 200).

	Returns:
	    {"contact": {email, first_name, last_name, status, source, consent_at, consent_channel,
	    status_changed_at, status_reason, customer, creation, tags, suppressed}, "events": [{kind,
	    occurred_at, mail, campaign, detail}] newest first, "open_requests": the Open reminder requests}.
	"""
	frappe.has_permission("Marketing Contact", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	name = _existing(contact)
	record = frappe.db.get_value(CONTACT, name, list(CONTACT_FIELDS), as_dict=True)
	record.update(tags=tags.of(name), suppressed=contacts.is_suppressed(record.status))
	log = frappe.get_list(EVENT, filters={"contact": name}, fields=list(EVENT_FIELDS),
		order_by="occurred_at desc, creation desc", limit_page_length=_limit(events, 20))
	return {"contact": record, "events": log, "open_requests": requests.find(contact=name, limit=MAX_LIMIT)}


@frappe.whitelist(methods=["POST"])
def tag_contact(contact: str, add: list | str | None = None, remove: list | str | None = None) -> dict:
	"""Add tags to a marketing contact and take tags off it.

	A tag is a slug (lowercase letters, digits and dashes); anything else is refused, nothing changed.
	Tags never send anything. Refused while marketing is switched off.

	Args:
	    contact: The Marketing Contact (its email address).
	    add: Tags to add (a list, or a comma-separated string).
	    remove: Tags to take off.

	Returns:
	    {"contact": the address, "added": tags that were new to it, "removed": tags it had,
	    "tags": its tags now}.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	name = _existing(contact)
	add, remove = _tag_list(add), _tag_list(remove)
	if not add and not remove:
		frappe.throw(_("Name a tag to add or to remove."))
	if set(add) & set(remove):
		frappe.throw(_("A tag cannot be added and removed at once."))
	removed = tags.remove(name, *remove) if remove else []
	added = tags.add(name, *add) if add else []
	return {"contact": name, "added": added, "removed": removed, "tags": tags.of(name)}


@frappe.whitelist(methods=["POST"])
def record_consent(contact: str, channel: str, note: str | None = None) -> dict:
	"""Record that a contact agreed to marketing email: Not Subscribed becomes Subscribed.

	For a consent given outside the website (at the counter, on the phone, on a paper form). A contact
	that unsubscribed, bounced or complained is refused: this never puts one back (a manager can, on
	the contact's form, with a reason). Who recorded it, the channel and the note go on the log.
	Refused while marketing is switched off.

	Args:
	    contact: The Marketing Contact (its email address).
	    channel: Where the consent was given, in a word or two ("in store", "phone").
	    note: Anything worth keeping with it. Optional.

	Returns:
	    {"contact": the address, "status": the status now, "changed": False when it was already
	    Subscribed}.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	name = _existing(contact)
	channel = contacts.plain_text(channel, 60)
	if not channel:
		frappe.throw(_("Say where the consent was given."), frappe.MandatoryError)
	status = frappe.db.get_value(CONTACT, name, "status", for_update=True)
	if contacts.is_suppressed(status):
		frappe.throw(_("{0} is {1}: a recorded consent never puts a contact back on the list.").format(
			escape_html(name), _(status)), title=_("Not subscribed"))
	changed = contacts.set_status(name, contacts.SUBSCRIBED, channel=channel,
		detail=contacts.event_detail(channel=channel, note=note, by=frappe.session.user))
	return {"contact": name, "status": frappe.db.get_value(CONTACT, name, "status"), "changed": changed}


@frappe.whitelist(methods=["GET"])
def list_requests(status: str | None = "Open", kind: str | None = None, contact: str | None = None,
		item: str | None = None, limit: int = 50, start: int = 0) -> list[dict]:
	"""Back-in-stock and model-alert reminder requests, newest first.

	Refused while marketing is switched off.

	Args:
	    status: Open (the default), Notified or Closed; "all" for every status.
	    kind: Back in stock or Model alert.
	    contact: One contact's (its email address).
	    item: The POS Item the request is for.
	    limit: How many to return (at most 200).
	    start: How many to skip, for the next page.

	Returns:
	    [{name, contact, kind, status, label, item, sku, web_product_id, model_key, url, requested_at,
	    notified_at}].
	"""
	frappe.has_permission("Marketing Request", "read", throw=True)
	_require_enabled()
	status = None if (status or "").lower() == "all" else status
	if status and status not in (requests.OPEN, requests.NOTIFIED, requests.CLOSED):
		frappe.throw(_("status must be Open, Notified, Closed or all."))
	if kind and kind not in (requests.BACK_IN_STOCK, requests.MODEL_ALERT):
		frappe.throw(_("kind must be Back in stock or Model alert."))
	return requests.find(status=status, kind=kind, contact=contacts.normalize_email(contact) or contact,
		item=item, limit=_limit(limit, 50), start=max(frappe.utils.cint(start), 0))


@frappe.whitelist(methods=["POST"])
def close_request(request: str) -> dict:
	"""Stop waiting on a reminder request: an Open request becomes Closed and is never notified.

	Refused while marketing is switched off.

	Args:
	    request: The Marketing Request.

	Returns:
	    {"request": its name, "status": the status now, "changed": False when it was already Notified
	    or Closed}.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	if not isinstance(request, str) or not frappe.db.exists(REQUEST, request):
		frappe.throw(_("No reminder request {0}.").format(escape_html(contacts.clip(request))),
			frappe.DoesNotExistError)
	changed = requests.close(request)
	return {"request": request, "status": frappe.db.get_value(REQUEST, request, "status"), "changed": changed}


@frappe.whitelist(methods=["POST"])
def import_contacts(contacts: list | str, tags: list | str | None = None, consent_channel: str | None = None,
		source: str | None = None, dry_run: bool | int | str = 1) -> dict:
	"""Add a batch of contacts to the marketing list. A dry run unless dry_run is 0.

	An address not on file becomes a Not Subscribed contact; a blank first or last name is filled,
	never overwritten; every contact gets the tags. With consent_channel, a Not Subscribed contact
	becomes Subscribed, with that channel recorded as where it agreed; without it nobody's status
	changes. A contact that unsubscribed, bounced or complained is never touched: no status, no tag,
	no name. Nothing is sent. Refused while marketing is switched off.

	Args:
	    contacts: [{email, first_name, last_name}] (a list, or its JSON), at most 5000. A plain list of
	        addresses also works.
	    tags: Tags every contact gets (a list, or a comma-separated string).
	    consent_channel: Where these people agreed to marketing email, in a word or two ("gun show
	        sign-up sheet"). Give it only for people who did agree.
	    source: Where the list came from, in a word; kept on new contacts as import:<source>.
	    dry_run: Anything but 0 / "0" / false only reports what the import would do.

	Returns:
	    {dry_run, rows, created, existing: contacts already on file and not suppressed, subscribed:
	    moved to Subscribed, already_subscribed, left_not_subscribed, kept_suppressed and suppressed
	    (their addresses), unchanged, invalid and duplicates (rows skipped), tagged: per tag, how many
	    contacts it is new to}. The address lists hold at most 50 each. A dry run reports the same
	    numbers the real run then does.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	rows = frappe.parse_json(contacts) if isinstance(contacts, str) else contacts
	return lists.import_contacts(rows, tag_names=_tag_list(tags), consent_channel=consent_channel, source=source,
		write=dry_run in (0, "0", False, "false"))


def _contact_names(value) -> list[str]:
	"""Marketing Contacts (their emails) from a list or its JSON, each once; refused over MAX_BULK or when
	one is not on file."""
	values = frappe.parse_json(value) if isinstance(value, str) else value
	if not isinstance(values, list) or not values:
		frappe.throw(_("Choose one or more contacts."))
	if len(values) > MAX_BULK:
		frappe.throw(_("Choose at most {0} contacts at a time.").format(MAX_BULK))
	return list(dict.fromkeys(_existing(v) for v in values))


@frappe.whitelist(methods=["GET"])
def tag_counts() -> list[dict]:
	"""Every tag on a marketing contact and how many contacts have it, the most used first.

	Counted from the tag links themselves, so a tag is counted on its own and never inside a longer one
	("gun" does not count "gunsmith"). Refused while marketing is switched off.

	Returns:
	    [{tag, contacts}], most contacts first, then by name.
	"""
	frappe.has_permission("Marketing Contact", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	link = frappe.qb.DocType("Tag Link")
	rows = (frappe.qb.from_(link).select(link.tag, Count(link.document_name).distinct().as_("contacts"))
		.where(link.document_type == CONTACT).groupby(link.tag)
		.orderby(Count(link.document_name).distinct(), order=frappe.qb.desc).orderby(link.tag)).run(as_dict=True)
	return [{"tag": row.tag, "contacts": row.contacts} for row in rows]


@frappe.whitelist(methods=["GET"])
def tagged(tag: str) -> dict:
	"""The marketing contacts that have exactly this tag, for the contact list's tag filter.

	Exact: "gun" is not "gunsmith". Refused while marketing is switched off.

	Args:
	    tag: The tag.

	Returns:
	    {"tag": the tag, "contacts": their emails in email order (at most 20000), "truncated": True when
	    there are more}.
	"""
	frappe.has_permission("Marketing Contact", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	tag = _tag_list([tag])[0] if isinstance(tag, str) and tag.strip() else None
	if not tag:
		frappe.throw(_("Name a tag."))
	emails = tags.contacts_with(tag)
	return {"tag": tag, "contacts": emails[:MAX_TAGGED], "truncated": len(emails) > MAX_TAGGED}


@frappe.whitelist(methods=["POST"])
def tag_contacts(contacts: list | str, add: list | str | None = None, remove: list | str | None = None) -> dict:
	"""Add tags to several marketing contacts at once and take tags off them, the contact list's Add tag
	and Remove tag.

	All or nothing: a contact that is not on file, or a tag that is not a slug, refuses the whole call.
	Tags never send anything. Refused while marketing is switched off.

	Args:
	    contacts: The Marketing Contacts (their emails; a list, or its JSON), at most 500.
	    add: Tags to add (a list, or a comma-separated string).
	    remove: Tags to take off.

	Returns:
	    {"contacts": how many were named, "added": {tag: how many contacts it was new to}, "removed":
	    {tag: how many contacts had it}}.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	names = _contact_names(contacts)
	add, remove = _tag_list(add), _tag_list(remove)
	if not add and not remove:
		frappe.throw(_("Name a tag to add or to remove."))
	if set(add) & set(remove):
		frappe.throw(_("A tag cannot be added and removed at once."))
	added, removed = Counter(), Counter()
	for name in names:
		removed.update(tags.remove(name, *remove) if remove else [])
		added.update(tags.add(name, *add) if add else [])
	return {"contacts": len(names), "added": {t: added[t] for t in add}, "removed": {t: removed[t] for t in remove}}


@frappe.whitelist(methods=["POST"])
def manage_tag(tag: str, to: str | None = None) -> dict:
	"""Rename a tag, merge it into another, or delete it, on every marketing contact at once: the contact
	list's Manage tags.

	With *to*, every contact tagged *tag* is tagged *to* instead (a merge when some contacts have *to*
	already), and the draft campaigns and the custom automatic emails that name *tag* name *to*. Without
	*to*, *tag* is taken off every contact. Refused, with nothing changed, when a campaign that is
	scheduled, sending or paused names *tag*; when a merge would leave a draft campaign or a custom
	automatic email both including and excluding *to*; for a delete while a draft campaign or a custom
	automatic email names *tag*; and for the tags the POS reads or writes by name
	(new-arrivals, back-in-stock, in-store, welcomed), which cannot be renamed or deleted. Another tag
	can be merged into one of them, except welcomed (it means the welcome email went out). Nothing is
	sent. Refused while marketing is switched off.

	Args:
	    tag: The tag to rename, merge or delete.
	    to: The tag it becomes. Leave out to delete it.

	Returns:
	    {"tag": the tag, "to": the tag it became (None when deleted), "contacts": how many contacts had
	    it, "campaigns": the draft campaigns that now name *to*, "custom_emails": the custom automatic
	    emails that now name *to*}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	old = (_tag_list([tag]) or [None])[0]
	new = None
	if to is not None:
		new = (_tag_list([to]) or [None])[0]
		if not new:
			frappe.throw(_("Name the new tag, or leave it out to delete the tag."))
	if not old:
		frappe.throw(_("Name the tag."))
	if old in tags.FIXED:
		frappe.throw(_("{0} is used by the POS itself and cannot be renamed or deleted.").format(escape_html(old)))
	if new == tags.WELCOMED:
		frappe.throw(_("{0} means the welcome email went out: nothing can be merged into it.").format(escape_html(new)))
	if old == new:
		frappe.throw(_("Choose another name."))
	if not frappe.db.exists("Tag Link", {"document_type": CONTACT, "tag": old}):
		frappe.throw(_("No contact has the tag {0}.").format(escape_html(old)), frappe.DoesNotExistError)
	refs = _tag_references(old)
	live = [label for doctype, _name, label, status, _fields in refs if status not in (None, campaigns.DRAFT)]
	if live:
		frappe.throw(_("{0} is in a campaign that is scheduled, sending or paused: {1}. Take it back to a draft or "
			"wait until it is sent.").format(escape_html(old), escape_html(", ".join(live))))
	if not new and refs:
		frappe.throw(_("{0} is used by {1}. Take it off there first.").format(
			escape_html(old), escape_html(", ".join(label for _d, _n, label, _s, _f in refs))))
	rewritten = [(doctype, name, label, {field: list(dict.fromkeys(new if t == old else t for t in values))
		for field, values in fields.items()}) for doctype, name, label, _status, fields in refs]
	both = [label for _d, _n, label, fields in rewritten
		if set(fields.get("include_tags", [])) & set(fields.get("exclude_tags", []))]
	if both:
		frappe.throw(_("{0} would both include and exclude {1}: {2}.").format(
			escape_html(old), escape_html(new), escape_html(", ".join(both))))
	had = tags.move(old, new)
	for doctype, name, _label, fields in rewritten:
		separator = ", " if doctype == custom_emails.DOCTYPE else ","
		frappe.db.set_value(doctype, name, {field: separator.join(values) for field, values in fields.items()},
			update_modified=False)
	return {"tag": old, "to": new, "contacts": len(had),
		"campaigns": [name for doctype, name, _l, _f in rewritten if doctype == campaigns.CAMPAIGN],
		"custom_emails": [name for doctype, name, _l, _f in rewritten if doctype == custom_emails.DOCTYPE]}


def _tag_references(tag: str) -> list[tuple[str, str, str, str | None, dict[str, list[str]]]]:
	"""The campaigns not yet sent and the custom automatic emails whose include or exclude tags name *tag*:
	(doctype, name, label, the campaign's status or None, {field: its tags}), every field of each."""
	out = []
	for doctype, filters, label, status in (
			(campaigns.CAMPAIGN, {"status": ["not in", [campaigns.DONE, campaigns.CANCELLED]]}, "title", "status"),
			(custom_emails.DOCTYPE, {}, "label", None)):
		fields = ["name", label, "include_tags", "exclude_tags"] + ([status] if status else [])
		for row in frappe.get_all(doctype, filters=filters, fields=fields, order_by="creation asc"):
			named = {field: campaigns.tag_list(row[field]) for field in ("include_tags", "exclude_tags")}
			if any(tag in values for values in named.values()):
				out.append((doctype, row.name, row[label] or row.name, row[status] if status else None, named))
	return out


def _unsubscribe_many(names: list[str], reason: str | None) -> int:
	"""Unsubscribe *names* in one transaction, started again whole when the database refuses it over a
	concurrent change (``contacts.retried``); how many changed."""
	detail = contacts.event_detail(reason=reason, by=frappe.session.user, via="desk")

	def run() -> int:
		return sum(1 for name in names if contacts.set_status(name, contacts.UNSUBSCRIBED, reason=reason, detail=detail))

	return contacts.retried(run)


@frappe.whitelist(methods=["POST"])
def unsubscribe_contacts(contacts: list | str, reason: str | None = None) -> dict:
	"""Stop marketing email to several contacts at once, the contact list's Unsubscribe.

	Each becomes Unsubscribed, with who did it and the reason on its log; one already Unsubscribed,
	Bounced or Complained is left as it is. All or nothing: a contact that is not on file refuses the
	whole call.

	Args:
	    contacts: The Marketing Contacts (their emails; a list, or its JSON), at most 500.
	    reason: Why, in a few words. Optional.

	Returns:
	    {"unsubscribed": how many were changed, "unchanged": how many were already suppressed}.
	"""
	frappe.only_for(MARKETING_ROLES)
	names = _contact_names(contacts)
	changed = _unsubscribe_many(names, reason)
	return {"unsubscribed": changed, "unchanged": len(names) - changed}


@frappe.whitelist(methods=["GET"])
def overview(campaigns: int = 5) -> dict:
	"""The marketing list at a glance. Refused while marketing is switched off.

	Args:
	    campaigns: How many of the latest campaigns to include (at most 200).

	Returns:
	    {contacts: {Not Subscribed, Subscribed, Unsubscribed, Bounced, Complained, total}, tags: [{tag,
	    contacts, subscribed}] largest first, campaigns: [{campaign, title, status, template, scheduled_at,
	    started_at, finished_at, last_error, stats}] latest change first, cannot_send: why a campaign
	    would not be sent right now (None when it would)}.
	"""
	frappe.has_permission("Marketing Contact", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	return lists.overview(_limit(campaigns, 5))
