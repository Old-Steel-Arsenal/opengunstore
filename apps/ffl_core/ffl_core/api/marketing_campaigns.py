"""Marketing templates and campaigns, for the Desk and the POS connector.

A template is what a marketing email says (``marketing.templating``); a campaign is one send of a
template to an audience (``marketing.campaigns``). Marketing staff write, preview and test both. Sending
a campaign is two calls: ``campaign_preview`` answers who would get it, what the first of them would
get, and a confirmation code; ``campaign_send`` or ``campaign_schedule`` takes that code, and refuses
it once the campaign or its template has changed. Every endpoint is refused while marketing is switched
off.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import escape_html

from ffl_core.marketing import campaigns, contacts, enabled, mailer, templating
from ffl_core.roles import MARKETING_MANAGER_ROLES, MARKETING_ROLES

TEMPLATE = templating.TEMPLATE
CAMPAIGN = campaigns.CAMPAIGN
MAX_LIMIT = 200
TEMPLATE_FIELDS = ("name", "subject", "preheader", "body", "sample", "modified")
CAMPAIGN_FIELDS = ("title", "status", "template", "scheduled_at", "all_subscribed", "include_tags", "exclude_tags", "not_opened",
	"variables", "utm_campaign", "sent_subject", "sent_preheader", "sent_body", "confirmed_by", "started_at",
	"finished_at", "last_error", "modified")


def _require_enabled() -> None:
	if not enabled():
		frappe.throw(_("Marketing is switched off on this store (Marketing Settings › Enabled)."),
			title=_("Marketing is off"))


def _limit(value, default: int) -> int:
	return min(max(frappe.utils.cint(value) or default, 1), MAX_LIMIT)


def _json(value) -> dict:
	return frappe.parse_json(value) if value else {}


def _template(name) -> dict:
	row = frappe.db.get_value(TEMPLATE, name, list(TEMPLATE_FIELDS), as_dict=True) if isinstance(name, str) else None
	if not row:
		frappe.throw(_("No marketing template {0}.").format(escape_html(contacts.clip(name))), frappe.DoesNotExistError)
	return {**row, "sample": _json(row.sample)}


def _campaign(doc) -> dict:
	out = {"campaign": doc.name, **{field: doc.get(field) for field in CAMPAIGN_FIELDS}}
	out.update(all_subscribed=bool(doc.all_subscribed), include_tags=campaigns.tag_list(doc.include_tags),
		exclude_tags=campaigns.tag_list(doc.exclude_tags), variables=_json(doc.variables))
	return out


def _tags(value) -> str:
	"""Tags from a list or a comma-separated string, as a campaign stores them."""
	if isinstance(value, str):
		value = frappe.parse_json(value) if value.strip().startswith("[") else value.split(",")
	return ",".join(str(tag).strip() for tag in (value or []) if str(tag).strip())


# ── templates ─────────────────────────────────────────────────────────────────────────────────────────


@frappe.whitelist(methods=["GET"])
def template_list(search: str | None = None, limit: int = 50, start: int = 0) -> list[dict]:
	"""Marketing templates, latest change first.

	Args:
	    search: Part of a template's name or subject.
	    limit: How many to return (at most 200).
	    start: How many to skip, for the next page.

	Returns:
	    [{name, subject, preheader, modified}].
	"""
	frappe.has_permission("Marketing Template", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	like = f"%{contacts.clip(search)}%" if search and search.strip() else None
	return frappe.get_all(TEMPLATE, or_filters={"name": ("like", like), "subject": ("like", like)} if like else None,
		fields=["name", "subject", "preheader", "modified"], order_by="modified desc",
		offset=max(frappe.utils.cint(start), 0), limit=_limit(limit, 50))


@frappe.whitelist(methods=["GET"])
def template_get(template: str) -> dict:
	"""One marketing template.

	Args:
	    template: The template's name.

	Returns:
	    {name, subject, preheader, body, sample, modified}. subject, preheader and body are Jinja source;
	    sample is the object of example values the template is checked and previewed with.
	"""
	frappe.has_permission("Marketing Template", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	return _template(template)


@frappe.whitelist(methods=["POST"])
def template_save(template: str, subject: str | None = None, body: str | None = None, preheader: str | None = None,
		sample: dict | str | None = None) -> dict:
	"""Create a marketing template, or change one.

	A template is only the body of an email: the store's name, address and the unsubscribe link are
	added around it when it is sent. It can print contact.first_name, contact.last_name,
	contact.email, brand.name and the other brand values, and the variables of the send; every link
	must be written href="{{ track(url) }}" with an http(s) address. It is rendered with the sample
	values and checked before it is saved, and refused with the list of what is wrong: a link that
	goes nowhere or is not tracked, an image that is not an http(s) address, flex or grid layout, a
	media query, pseudo-class, @import or @font-face in a style block, a script, form, iframe or link
	tag, a named character reference outside HTML 4, or a name it cannot reach. Saving a template does
	not change a campaign that was already confirmed.

	Args:
	    template: The template's name: lowercase letters, digits and dashes, up to 60. A new name
	        creates the template.
	    subject: The subject line (Jinja). Required for a new template; left as it is when omitted.
	    body: The body (HTML with Jinja). Required for a new template; left as it is when omitted.
	    preheader: The inbox preview line (Jinja, no HTML). Left as it is when omitted; "" clears it.
	    sample: Example values for the template's variables (an object, or its JSON). Left as it is
	        when omitted.

	Returns:
	    {name, subject, preheader, body, sample, modified, created: True for a new template}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	created = not (isinstance(template, str) and frappe.db.exists(TEMPLATE, template))
	doc = frappe.new_doc(TEMPLATE, template_name=template) if created else frappe.get_doc(TEMPLATE, template)
	given = {"subject": subject, "body": body, "preheader": preheader,
		"sample": frappe.as_json(sample) if isinstance(sample, dict) else sample}
	doc.update({field: value for field, value in given.items() if value is not None})
	doc.save()
	return {**_template(doc.name), "created": created}


@frappe.whitelist(methods=["POST"])
def template_preview(template: str | None = None, subject: str | None = None, preheader: str | None = None,
		body: str | None = None, sample: dict | str | None = None, contact: str | None = None) -> dict:
	"""Render a marketing template as an email, without saving or sending anything.

	Either a saved template, or text that is not saved yet, or a saved template with some of its parts
	replaced by the text given. What is wrong with it comes back as a list instead of a refusal, so a
	draft can be previewed while it is being written. It works with marketing switched off, so a store can
	get its templates ready before it switches marketing on; it sends nothing.

	Args:
	    template: A saved template's name. Optional when subject and body are given.
	    subject: Subject source to preview in place of the saved one.
	    preheader: Preheader source to preview in place of the saved one.
	    body: Body source to preview in place of the saved one.
	    sample: Values for the template's variables, in place of the saved sample.
	    contact: A Marketing Contact (its email) to render it for. A sample contact when omitted.

	Returns:
	    {subject, html, text, problems}. html is the whole email with the store's shell, text its
	    plain-text part; both are None when the template does not render. problems is the list of
	    reasons it would be refused on save (empty when it would be saved).
	"""
	frappe.has_permission("Marketing Template", "read", throw=True)   # a literal: the API docs read the gate
	saved = _template(template) if template else {"subject": "", "preheader": "", "body": "", "sample": {}}
	content = templating.Stored(*(saved[part] or "" if given is None else given
		for part, given in (("subject", subject), ("preheader", preheader), ("body", body))))
	values = templating.variables(saved["sample"] if sample is None else sample)
	person = frappe._dict(templating.SAMPLE_CONTACT)
	if contact:
		email = contacts.normalize_email(contact)
		person = frappe.db.get_value(contacts.CONTACT, email, ["email", "first_name", "last_name"], as_dict=True) if email else None
		if not person:
			frappe.throw(_("No marketing contact {0}.").format(escape_html(contacts.clip(contact))), frappe.DoesNotExistError)
	problems = templating.problems(content, values, contact=person)
	try:
		line, html = mailer.render_stored(content, values, email=person.email, campaign="preview", contact=person)
	except templating.TemplateError:
		frappe.clear_last_message()
		return {"subject": None, "html": None, "text": None, "problems": problems}
	return {"subject": line, "html": html, "text": mailer.text_part(html, person.email), "problems": problems}


@frappe.whitelist(methods=["POST"])
def template_test(template: str) -> dict:
	"""Queue a saved template as a test email to the signed-in staff member's own address.

	It is rendered with the template's sample values and goes the way every marketing email goes
	(queue, headers, tracking, a working unsubscribe link). Each test is a campaign of its own.

	Args:
	    template: The template's name.

	Returns:
	    {"queued": true when it is in the mail queue, "email": the address, "status": that address's
	    marketing status (a test is refused for an unsubscribed, bounced or complained one)}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	saved = _template(template)
	return campaigns.send_test(templating.stored(saved["name"]), templating.variables(saved["sample"]), mail=saved["name"])


# ── campaigns ─────────────────────────────────────────────────────────────────────────────────────────


@frappe.whitelist(methods=["GET"])
def campaign_list(status: str | None = None, limit: int = 20, start: int = 0) -> list[dict]:
	"""Marketing campaigns, latest change first, each with its numbers.

	Args:
	    status: Draft, Scheduled, Sending, Paused, Sent or Cancelled. Every status when omitted.
	    limit: How many to return (at most 200).
	    start: How many to skip, for the next page.

	Returns:
	    [{campaign, title, status, template, scheduled_at, started_at, finished_at, last_error, modified,
	    stats}]. stats is what campaign_stats returns; for a campaign being sent or paused it also has
	    remaining, how many of the audience are still to be queued.
	"""
	frappe.has_permission("Marketing Campaign", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	rows = frappe.get_all(CAMPAIGN, filters={"status": status} if status else None,
		fields=["name", "title", "status", "template", "scheduled_at", "started_at", "finished_at", "last_error", "modified"],
		order_by="modified desc", offset=max(frappe.utils.cint(start), 0), limit=_limit(limit, 20))
	return [{"campaign": row.name, **{k: v for k, v in row.items() if k != "name"}, "stats": _list_stats(row)}
		for row in rows]


def _list_stats(row) -> dict:
	"""A list row's numbers: the campaign's stats, with ``remaining`` while it is on its way."""
	if row.status in (campaigns.SENDING, campaigns.PAUSED):
		return campaigns.progress(frappe.get_doc(CAMPAIGN, row.name))
	return campaigns.stats(row.name)


@frappe.whitelist(methods=["GET"])
def campaign_get(campaign: str) -> dict:
	"""One marketing campaign: what it sends, to whom, where it stands and its numbers.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign: its key, title: its name, status, template, scheduled_at, all_subscribed, include_tags,
	    exclude_tags, not_opened, variables, utm_campaign, sent_subject, sent_preheader, sent_body, confirmed_by,
	    started_at, finished_at, last_error, modified, stats}. The sent_ fields are the template as it
	    was copied when the campaign was confirmed (empty for a draft). stats is what campaign_stats
	    returns, plus remaining: how many of the audience are still to be queued.
	"""
	frappe.has_permission("Marketing Campaign", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	doc = campaigns.get(campaign)
	return {**_campaign(doc), "stats": campaigns.progress(doc)}


@frappe.whitelist(methods=["POST"])
def campaign_save(campaign: str | None = None, title: str | None = None, template: str | None = None, variables: dict | str | None = None,
		all_subscribed: bool | int | str | None = None, include_tags: list | str | None = None,
		exclude_tags: list | str | None = None, not_opened: str | None = None, scheduled_at: str | None = None,
		utm_campaign: str | None = None) -> dict:
	"""Create a marketing campaign as a draft, or change a draft. Sends nothing.

	Only a draft can be changed, and a change makes any earlier confirmation code useless. The
	audience is the subscribed contacts with any of include_tags (or all of them with all_subscribed),
	without any of exclude_tags, and, with not_opened, only those who were sent that campaign and did
	not open it.

	Args:
	    campaign: The key of the draft to change. Omitted, a new campaign is made, keyed from its title
	        and the date (``holiday-sale-20261211``). A key that is not on file makes a new campaign with
	        that key: lowercase letters, digits and dashes, up to 80, never used for a mail before. A key
	        cannot change.
	    title: The campaign's name, as staff see it. Required for a new campaign without a key; a new
	        campaign with a key and no title is named by its key.
	    template: The Marketing Template to send. Required for a new campaign.
	    variables: The values this send gives the template (an object, or its JSON).
	    all_subscribed: True to send to every subscribed contact instead of by tag.
	    include_tags: Contacts with any of these tags (a list, or a comma-separated string).
	    exclude_tags: Contacts with any of these tags are left out.
	    not_opened: A campaign key: only contacts who were sent that campaign and did not open it.
	        Refused when no open of that campaign is on file and opens are not being tracked.
	    scheduled_at: When to send (ISO 8601; without an offset, the store's time). Empty for a
	        campaign that is sent when it is confirmed.
	    utm_campaign: The utm_campaign value on the mail's links. The campaign's key when empty.

	Returns:
	    The campaign as campaign_get returns it, plus created: True for a new campaign. An argument
	    that is omitted leaves the draft's value as it is; "" (or an empty list) clears it.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	campaign = str(campaign or "").strip() or None
	created = not (campaign and frappe.db.exists(CAMPAIGN, campaign))
	if created and not campaign and not (title or "").strip():
		frappe.throw(_("Name the campaign."), frappe.MandatoryError)
	doc = frappe.new_doc(CAMPAIGN, key=campaign) if created else frappe.get_doc(CAMPAIGN, campaign)
	given = {
		"title": title, "template": template,
		"variables": frappe.as_json(variables) if isinstance(variables, dict) else variables,
		"all_subscribed": None if all_subscribed is None else frappe.utils.cint(frappe.utils.sbool(all_subscribed)),
		"include_tags": None if include_tags is None else _tags(include_tags),
		"exclude_tags": None if exclude_tags is None else _tags(exclude_tags),
		"not_opened": not_opened, "utm_campaign": utm_campaign,
	}
	doc.update({field: value for field, value in given.items() if value is not None})
	if scheduled_at is not None:
		when = contacts.to_system_datetime(scheduled_at) if str(scheduled_at).strip() else None
		if str(scheduled_at).strip() and not when:
			frappe.throw(_("scheduled_at is not a date and time."))
		doc.scheduled_at = when
	doc.save()
	return {**_campaign(doc), "stats": campaigns.progress(doc), "created": created}


@frappe.whitelist(methods=["GET"])
def campaign_audience(campaign: str) -> dict:
	"""Who a campaign would be queued for if it were sent now.

	The audience is read again when mail is actually queued, so these are the numbers of this moment.
	Refused for a campaign with neither a tag nor all_subscribed.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {recipients: how many, sample: the first ten addresses, by_source: recipients by where each
	    contact first came from, by_consent_channel: recipients by how their consent was recorded,
	    skipped: contacts that match the tags and get nothing, by reason (not_subscribed,
	    unsubscribed, bounced, complained, excluded_tag, already_done)}.
	"""
	frappe.has_permission("Marketing Campaign", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	return campaigns.audience(campaigns.get(campaign))


@frappe.whitelist(methods=["GET"])
def campaign_preview(campaign: str) -> dict:
	"""Preview a campaign: its audience, the email as its first recipient would get it, and the
	confirmation code that campaign_send and campaign_schedule need. Sends nothing.

	The code stands for the campaign exactly as it is now: its template's subject, preheader and body,
	its variables, its audience definition, its send time and its UTM campaign. Changing any of those,
	on the campaign or on its template, makes the code useless and needs a new preview. Refused when
	the campaign has no audience, or when its template does not pass the checks with this campaign's
	variables.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, status, scheduled_at, recipients, sample, by_source, by_consent_channel, skipped
	    (as campaign_audience returns them), subject, to: the address it is rendered for, html, text,
	    in_flight: [{campaign, status, scheduled_at}], the other campaigns that are Sending or Paused
	    and may reach some of the same people (either one goes to everyone subscribed, or they share
	    an include tag; nobody is counted, and it does not stop a send), cannot_send: why a send would
	    be refused right now (None when it would not), confirm: the confirmation code (None unless the
	    campaign is a draft)}.
	"""
	frappe.has_permission("Marketing Campaign", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	return campaigns.preview(campaigns.get(campaign))


@frappe.whitelist(methods=["POST"])
def campaign_test(campaign: str) -> dict:
	"""Queue a campaign's email as a test to the signed-in staff member's own address.

	The campaign's template and variables, sent under a test key of its own: nothing is taken from the
	campaign, and the campaign can be tested any number of times.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {"queued": true when it is in the mail queue, "email": the address, "status": that address's
	    marketing status (a test is refused for an unsubscribed, bounced or complained one)}.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	doc = campaigns.get(campaign)
	return campaigns.send_test(campaigns.content_of(doc), templating.variables(doc.variables), mail=doc.template,
		utm=campaigns.utm_of(doc), direct_links=campaigns.direct_links(doc))


@frappe.whitelist(methods=["POST"])
def campaign_send(campaign: str, confirm: str) -> dict:
	"""Send a draft campaign now. THIS EMAILS REAL CUSTOMERS.

	The campaign becomes Sending and the mail queue takes it from there: up to 500 recipients every few
	minutes, each of them once. Refused unless confirm is the code of a preview of the campaign as it is
	now; while bounces and complaints are not connected (Marketing Settings: the SNS topic, and a
	verified message from it); while marketing mail is not set up; and for a campaign with a send time
	(use campaign_schedule).

	Args:
	    campaign: The campaign's key.
	    confirm: The confirmation code from campaign_preview.

	Returns:
	    {campaign, status: "Sending", started_at}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.send, campaign, confirm)
	return {"campaign": doc.name, "status": doc.status, "started_at": doc.started_at}


@frappe.whitelist(methods=["POST"])
def campaign_schedule(campaign: str, confirm: str) -> dict:
	"""Schedule a draft campaign for its send time. THIS EMAILS REAL CUSTOMERS at that time.

	The campaign becomes Scheduled; nothing is queued before its send time, and the audience is read
	then, so whoever unsubscribes in between gets nothing. Refused unless confirm is the code of a
	preview of the campaign as it is now (send time included), unless the send time is still ahead,
	and under the same conditions as campaign_send.

	Args:
	    campaign: The campaign's key.
	    confirm: The confirmation code from campaign_preview.

	Returns:
	    {campaign, status: "Scheduled", scheduled_at}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.schedule, campaign, confirm)
	return {"campaign": doc.name, "status": doc.status, "scheduled_at": doc.scheduled_at}


@frappe.whitelist(methods=["POST"])
def campaign_pause(campaign: str) -> dict:
	"""Pause a campaign that is Sending: no more recipients are queued until it is resumed.

	Mail already in the queue (at most the last batch) still goes out.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, status: "Paused"}. Refused for a campaign that is not Sending.
	"""
	frappe.only_for(MARKETING_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.pause, campaign)
	return {"campaign": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def campaign_resume(campaign: str) -> dict:
	"""Resume a paused campaign. THIS EMAILS REAL CUSTOMERS: the recipients not queued yet.

	Nobody who was already queued or skipped gets it again. Refused for a campaign that is not Paused,
	and under the same conditions as campaign_send.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, status: "Sending"}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.resume, campaign)
	return {"campaign": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def campaign_back_to_draft(campaign: str) -> dict:
	"""Take a scheduled campaign back to a draft, so it can be changed before it goes out.

	Nothing is sent and nothing is lost: the send time and everything the draft says stay as they were.
	It needs a new preview and confirmation (campaign_schedule or campaign_send) to go out again.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, status: "Draft"}. Refused for a campaign that is not Scheduled.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.back_to_draft, campaign)
	return {"campaign": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def campaign_cancel(campaign: str) -> dict:
	"""Cancel a campaign. It cannot be brought back.

	A draft or scheduled campaign is cancelled before anything is queued. A paused campaign is
	cancelled for everyone not queued yet: mail already in the queue still goes out, and the numbers of
	what was sent stay. A campaign that is being sent is paused first, then cancelled.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, status: "Cancelled"}. Refused for a campaign that is Sending or Sent.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	_require_enabled()
	doc = contacts.retried(campaigns.cancel, campaign)
	return {"campaign": doc.name, "status": doc.status}


@frappe.whitelist(methods=["GET"])
def campaign_stats(campaign: str) -> dict:
	"""A campaign's numbers, counted from its marketing events.

	For any campaign key that is on events: a Marketing Campaign, an automatic mail's key, or a
	campaign imported from the previous email plugin.

	Args:
	    campaign: The campaign's key.

	Returns:
	    {campaign, sent: mails queued and not taken back, skipped and skip_reasons: recipients it was
	    not queued for and why (status, dropped_by_queue, suppressed_before_send), failed: queued mails
	    the mail queue gave up on, opened and clicked: recipients who opened it or clicked a link,
	    clicks: links clicked, bounced, complained, unsubscribed: recipients whose bounce, complaint or
	    unsubscribe names this campaign, delivered: recipients whose server took it, orders and revenue:
	    purchases credited to it and their amount}.
	"""
	frappe.has_permission("Marketing Event", "read", throw=True)   # a literal: the API docs read the gate
	_require_enabled()
	return campaigns.stats(contacts.plain_text(campaign, 100))
