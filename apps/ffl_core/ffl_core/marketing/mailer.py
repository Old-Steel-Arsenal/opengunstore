"""The one way mail goes to a Marketing Contact: :func:`send`.

Nothing else may call ``frappe.sendmail`` with ``reference_doctype="Marketing Contact"`` (a test scans
the code for it). :func:`send`, in order:

1. reads the contact's status and refuses what its *category* may not reach: ``marketing`` mail
   (digests, campaigns, welcome series) only ``Subscribed``; ``service`` mail (what the customer asked
   for: a back-in-stock notice, a review invitation) anyone not suppressed. A refusal is a ``Skipped``
   event with the reason;
2. claims the send: a ``Sent`` event keyed ``sent:<campaign>:<email>``, before anything is queued. A
   second call for the same campaign and address finds the key and sends nothing, so a retry or a
   concurrent run never mails anyone twice;
3. renders the mail inside the store's shell (``base.html``: name, logo, address, phone, unsubscribe
   link), autoescaped. Its body is a file, ``templates/marketing/<template>.html``, or a stored
   template (a Marketing Template or a campaign's copy of one), rendered in a sandbox
   (``ffl_core.marketing.templating``);
4. adds tracking when Marketing Settings asks for it (``ffl_core.marketing.track``);
5. queues it through ``frappe.sendmail`` from the marketing Email Account, with ``List-Unsubscribe``
   headers (see :func:`restore_list_unsubscribe`), the campaign as an Amazon SES message tag
   (:data:`SES_TAGS`) and a text part that ends with the store's name, address and
   ``Unsubscribe: <link>`` (:func:`text_part`).

The contact's row is locked from the status read (1) until the caller's transaction ends, so an
unsubscribe of the same contact either lands first and is seen here, or waits and then finds the queued
mail to take back.

The claim and the Email Queue row are written in the same transaction: if queueing fails, the claim
is rolled back with it (and the error raised), so "Sent" on the log always means a queued mail, and a
mail that was not queued can be sent again.

Frappe's queue is the second gate: it drops a recipient with an ``Email Unsubscribe`` for the same
reference, which :func:`ffl_core.marketing.contacts.set_status` files for every suppressed contact.
It reads that only when a mail is queued, so ``set_status`` also takes back a newly suppressed
contact's mail that is queued and not sent, and replaces its ``Sent`` event with a ``Skipped`` one.

``marketing`` mail is queued at a lower priority than Frappe's default (:data:`PRIORITY`): a campaign of
thousands goes out behind the receipts and agreement links queued after it.
"""
from __future__ import annotations

import re
from email.utils import formataddr
from pathlib import Path

import frappe
from bs4 import BeautifulSoup
from frappe import _
from frappe.core.utils import html_to_plain_text
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ffl_core.marketing import CONTACT, EVENT, SETTINGS, enabled, has_site_url, templating
from ffl_core.marketing.contacts import (
	NOT_SUBSCRIBED, SENT, SKIPPED, SUBSCRIBED, event_detail, log_event, normalize_email, plain_text,
)
from ffl_core.marketing.providers.ses import ses_tag
from ffl_core.marketing.track import CAMPAIGN_CAP, open_url, switches, tracker
from ffl_core.marketing.unsubscribe import ONE_CLICK, store_name
from ffl_core.marketing.unsubscribe import url as unsubscribe_url
from ffl_core.store_identity import company_brand
from ffl_core.utils import default_company, single_raw

MARKETING = "marketing"
SERVICE = "service"
# Who each category of mail may reach.
REACHES = {MARKETING: (SUBSCRIBED,), SERVICE: (SUBSCRIBED, NOT_SUBSCRIBED)}
# Email Queue priority: a flush takes the higher number first, and 1 is Frappe's default (what every
# other mail of the store has).
PRIORITY = {MARKETING: 0, SERVICE: 1}

TEMPLATES = Path(__file__).parent / "templates" / "marketing"
# Frappe wraps a queued mail's HTML in a template of its own; this one adds nothing to ours.
WRAPPER = "ffl_core/marketing/templates/marketing/passthrough.html"
# ``frappe.sendmail`` takes a mail's text part from ``templates/emails/<template>.txt`` (its ``template``
# argument) and nowhere else: this pair carries our HTML and our text through unchanged.
CARRIER = "marketing"
STORED = "stored"   # the file that puts a stored template's rendered parts in the shell
# Amazon SES reads this header, takes it off the mail, and hands the tags back with the mail's bounce and
# complaint events (``providers.ses``). Another mail service passes it through as any ``X-`` header.
SES_TAGS = "X-SES-MESSAGE-TAGS"
FOOTER_ID = "mkt-footer"   # the shell's footer; the text part builds its own (links do not survive HTML-to-text)
_TEMPLATE_NAME = re.compile(r"^[a-z0-9_]{1,60}$")
_env: Environment | None = None

# lazy: no send-rate limit of our own; Frappe's queue sends in batches, enough for a few thousand
# contacts. Add a per-minute cap here when a list reaches tens of thousands.


class MarketingMailError(frappe.ValidationError):
	"""Marketing mail cannot be sent as configured (switched off, no sending account, no store address, no
	site address for its links)."""


def send(contact, mail: str, subject: str | None, template, context: dict | None = None, *,
		category: str, campaign: str, utm: dict[str, str] | None = None, direct_links: bool = False) -> bool:
	"""Queue one marketing mail to *contact*; True when it was queued.

	Args:
	    contact: A Marketing Contact or its email.
	    mail: Which mail this is (a stable key, e.g. ``new_arrivals``); kept on the events.
	    subject: The subject line (plain text). Not read for a stored template, which has its own.
	    template: The body: a file template's name (``templates/marketing/<template>.html``), or a
	        ``templating.Stored`` (a Marketing Template, or a campaign's copy of one).
	    context: Values for the template; every one is HTML-escaped where it is printed. For a stored
	        template these are the send's variables, and the only values it gets besides the
	        recipient, the store and ``track``.
	    category: ``marketing`` or ``service`` (who it may reach, see the module docstring).
	    campaign: This send's key; one mail per campaign and address, ever.
	    utm: ``utm_*`` parameters for the links the template passes through ``track``.
	    direct_links: True for a mail whose links go straight to their address (with *utm*) whatever
	        Marketing Settings › Track clicks says; opens are still tracked as the settings say.

	Returns:
	    True when queued; False when the contact's status does not allow it (a ``Skipped`` event),
	    when this campaign was already sent to them, or when Frappe's queue dropped the recipient.

	Raises ``MarketingMailError`` while marketing is off, no sending account is set up or the store has
	no address (:func:`sending_address`).

	The contact's row is locked as its status is read, and stays locked until the caller's transaction
	ends: an unsubscribe of the same contact waits for it, and then finds the queued mail and takes it
	back (``contacts.withdraw_queued_mail``). A contact that changed after the caller's transaction
	began makes the lock fail instead (``frappe.QueryDeadlockError``; MariaDB has then rolled the
	transaction back): the caller starts again and reads the status as it is now.
	"""
	if category not in REACHES:
		frappe.throw(_("Unknown mail category: {0}").format(frappe.utils.escape_html(str(category))))
	stored = isinstance(template, templating.Stored)
	if not stored and (not isinstance(template, str) or not _TEMPLATE_NAME.match(template)
			or not (TEMPLATES / f"{template}.html").is_file()):
		frappe.throw(_("No marketing mail template named {0}").format(frappe.utils.escape_html(str(template))))
	if not campaign or plain_text(campaign, CAMPAIGN_CAP) != campaign:
		frappe.throw(_("A campaign key is one line of at most {0} characters.").format(CAMPAIGN_CAP))
	sender = sending_address()
	email = normalize_email(contact if isinstance(contact, str) else contact.name)
	status = frappe.db.get_value(CONTACT, email, "status", for_update=True) if email else None
	if status is None:
		frappe.throw(_("No marketing contact {0}").format(frappe.utils.escape_html(str(contact))), frappe.DoesNotExistError)

	if status not in REACHES[category]:
		log_event(email, SKIPPED, mail=mail, campaign=campaign, dedupe_key=f"skipped:{campaign}:{email}",
			detail=event_detail(reason="status", status=status, category=category))
		return False

	frappe.db.savepoint("mkt_send")
	claim = log_event(email, SENT, mail=mail, campaign=campaign, dedupe_key=f"sent:{campaign}:{email}")
	if not claim:   # already sent in this campaign
		return False
	try:
		if stored:
			subject, html = render_stored(template, context, email=email, campaign=campaign, utm=utm,
				direct_links=direct_links)
		else:
			html = render(template, context, email=email, campaign=campaign, subject=subject, utm=utm,
				direct_links=direct_links)
		link = unsubscribe_url(email, campaign)
		queued = frappe.sendmail(
			recipients=[email], sender=sender, subject=subject,
			template=CARRIER, args={"html": html, "text": text_part(html, email, campaign)},
			reference_doctype=CONTACT, reference_name=email,
			add_unsubscribe_link=0, delayed=True, wrapper=WRAPPER, add_css=False, send_priority=PRIORITY[category],
			reply_to=single_raw(SETTINGS, "reply_to") or None,
			email_headers={"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": f"List-Unsubscribe={ONE_CLICK}",
				SES_TAGS: f"campaign={ses_tag(campaign)}"},
		)
	except Exception:
		frappe.db.rollback(save_point="mkt_send")   # the claim goes with the mail that was not queued
		raise
	if not queued:   # Frappe's queue dropped the recipient (an Email Unsubscribe for this contact)
		frappe.db.rollback(save_point="mkt_send")
		log_event(email, SKIPPED, mail=mail, campaign=campaign, dedupe_key=f"skipped:{campaign}:{email}",
			detail=event_detail(reason="dropped_by_queue", category=category))
		return False
	frappe.db.set_value(EVENT, claim, "detail", event_detail(queue=queued.name, category=category),
		update_modified=False)
	return True


def sending_address() -> str:
	"""``Name <address>`` of the marketing Email Account. Raises ``MarketingMailError`` while marketing is
	off; when the account is not set, not found or not enabled for outgoing mail (Frappe would quietly
	fall back to the default account, the store's transactional identity); or when the store's Company
	has no address (every marketing mail carries the store's postal address); or when there is neither a
	web request nor a configured ``host_name`` to build the mail's links from (a background send would
	mail an unsubscribe link nobody can open)."""
	if not enabled():
		frappe.throw(_("Marketing is switched off (Marketing Settings › Enabled)."), MarketingMailError)
	name = single_raw(SETTINGS, "email_account")
	account = frappe.db.get_value("Email Account", name, ["email_id", "enable_outgoing"], as_dict=True) if name else None
	if not account or not account.email_id:
		frappe.throw(_("Choose the marketing Email Account in Marketing Settings."), MarketingMailError)
	if not account.enable_outgoing:
		frappe.throw(_("Email Account {0} does not send mail: enable Outgoing on it.").format(
			frappe.utils.escape_html(name)), MarketingMailError)
	if not company_brand(default_company()).get("address_line"):
		frappe.throw(_("Add the store's address to Company {0}: every marketing email carries it.").format(
			frappe.utils.escape_html(default_company())), MarketingMailError)
	if not has_site_url():
		frappe.throw(_("This site's web address is not set, so marketing mail cannot carry working links. "
			"Set host_name in the site configuration."), MarketingMailError)
	return formataddr((store_name(), account.email_id))


def _shell(email: str, campaign: str, utm: dict[str, str] | None, contact: dict | None = None,
		direct_links: bool = False) -> dict:
	"""What every mail's template gets: the recipient, the store, ``track`` and the shell's links.
	*direct_links*: ``track`` never makes a tracked link, whatever the settings say."""
	tracking = switches()
	return {
		"contact": contact or frappe.db.get_value(CONTACT, email, ["email", "first_name", "last_name"], as_dict=True)
			or frappe._dict(email=email, first_name="", last_name=""),
		"brand": mail_brand(),
		"track": tracker(email, campaign, clicks=tracking["track_clicks"] and not direct_links, utm=utm),
		"unsubscribe_url": unsubscribe_url(email, campaign),
		"open_pixel_url": open_url(email, campaign) if tracking["track_opens"] else "",
	}


ACCENT = "#a67c2e"   # the house accent (Marketing Settings › Accent colour when it is not set)
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def mail_brand() -> dict:
	"""The store as every marketing mail prints it: ``store_identity.company_brand`` plus the mail's own
	look from Marketing Settings: ``accent`` (rules and borders), ``accent_text`` (the accent darkened
	until white text on it and it on white read at 4.5:1), ``masthead_logo`` (the logo on the dark
	masthead, "" for the store's name in type) and ``reply_to`` (the address the mails offer: Reply-To,
	else the marketing account's)."""
	accent = (single_raw(SETTINGS, "email_accent") or "").strip()
	accent = accent if _HEX.match(accent) else ACCENT
	logo = (single_raw(SETTINGS, "email_logo") or "").strip()
	logo = logo if logo.startswith(("/files/", "https://")) else ""   # a private file would not load in mail
	account = single_raw(SETTINGS, "email_account")
	reply = (single_raw(SETTINGS, "reply_to") or "").strip() or (
		frappe.db.get_value("Email Account", account, "email_id") if account else "") or ""
	return {**company_brand(default_company()), "accent": accent, "accent_text": readable_on_white(accent),
		"masthead_logo": frappe.utils.get_url(logo) if logo else "", "reply_to": reply}


def readable_on_white(colour: str) -> str:
	"""*colour* (``#rrggbb``), darkened in steps until its contrast with white is at least 4.5:1."""
	rgb = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]

	def luminance(channels) -> float:
		lin = [c / 255 / 12.92 if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in channels]
		return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

	while 1.05 / (luminance(rgb) + 0.05) < 4.5:
		rgb = [int(c * 0.95) for c in rgb]
	return "#" + "".join(f"{c:02x}" for c in rgb)


def render(template: str, context: dict | None, *, email: str, campaign: str, subject: str = "",
		utm: dict[str, str] | None = None, direct_links: bool = False) -> str:
	"""The full HTML of the file template *template* for *email* in *campaign*: the shell, the body, the
	links. Every value is HTML-escaped where the template prints it (Jinja autoescape)."""
	values = {**(context or {}), "subject": subject, **_shell(email, campaign, utm, direct_links=direct_links)}
	return _jenv().get_template(f"{template}.html").render(values)


def render_stored(content: templating.Stored, variables: dict | None, *, email: str, campaign: str,
		utm: dict[str, str] | None = None, contact: dict | None = None, direct_links: bool = False) -> tuple[str, str]:
	"""(subject, full HTML) of a stored template for *email* in *campaign*. The subject, preheader and
	body are rendered in the sandbox with the recipient, the store, ``track`` and *variables* and
	nothing else; the shell around them is this module's. *contact* stands in for a recipient that is
	not on file (a preview). *direct_links* as in :func:`send`. Raises ``templating.TemplateError``."""
	shell = _shell(email, campaign, utm, contact, direct_links)
	parts = templating.render(content, variables, contact=shell["contact"], brand=shell["brand"], track=shell["track"])
	html = _jenv().get_template(f"{STORED}.html").render(
		{**shell, "subject": parts.subject, "preheader": parts.preheader, "body": parts.body})
	return parts.subject, html


def text_part(html: str, email: str, campaign: str | None = None) -> str:
	"""The plain-text version of a rendered mail: its text as Frappe derives it from the HTML (the shell's
	footer left out), then the store's name, address and phone and ``Unsubscribe: <link>``. A reader of
	the text part has no link to press, so the address of the unsubscribe page is written out."""
	soup = BeautifulSoup(html, "html.parser")
	for footer in soup.find_all(id=FOOTER_ID):
		footer.decompose()
	brand = company_brand(default_company())
	store = "\n".join(line for line in (brand.get("name"), brand.get("address_line"), brand.get("phone")) if line)
	return f"{html_to_plain_text(str(soup))}\n\n{store}\n\nUnsubscribe: {unsubscribe_url(email, campaign)}"


def _jenv() -> Environment:
	global _env
	if _env is None:
		_env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True, undefined=StrictUndefined)
	return _env


def restore_list_unsubscribe(doc, method=None) -> None:
	"""Email Queue before_insert: give a marketing mail its ``List-Unsubscribe`` headers back.

	Frappe prefixes every custom header with ``X-`` (``EMail.add_headers``), and mailbox providers only
	read ``List-Unsubscribe`` / ``List-Unsubscribe-Post``. Only rows sent on a Marketing Contact; only
	those two header names, only in the message's own header block (before the first blank line). The
	values and the body are left exactly as they are."""
	if doc.get("reference_doctype") != CONTACT or not doc.get("message"):
		return
	message = doc.message
	end = re.search(r"\r?\n\r?\n", message)
	head, rest = (message[:end.start()], message[end.start():]) if end else (message, "")
	doc.message = _X_LIST_UNSUBSCRIBE.sub(r"\1:", head) + rest


_X_LIST_UNSUBSCRIBE = re.compile(r"^X-(List-Unsubscribe(?:-Post)?):", re.MULTILINE)
