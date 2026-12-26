"""CRM mail: which pulled mail is kept, where it goes, and who owns a lead once someone answers it.

Two kinds of Email Account are in scope (``crm.team``): a *collector*, which brings in the mail of a
team address (sales@, info@), and a *staff* mailbox (``Email Account.ffl_auto_lead`` on), which brings
in only business mail. Every other Email Account (a store's noreply, a jobs inbox) is left alone.
CRM's own "Create Lead from Incoming Emails" would make a lead for anyone, a known customer
included; :func:`take_over_lead_flag` moves that switch to ours so CRM's never runs.

For each received mail of an in-scope account, in order (:func:`decide`):

1. the same Message-ID is already in from another in-scope account, or is one we sent: skipped;
2. it is *team mail* when To / Cc / Bcc hold a team address (all of a collector's mail is);
   otherwise *direct* mail. The Delivered-To header is not kept by Frappe (Communication stores
   To / Cc / Bcc only), so a group's mail is recognised by its To / Cc;
3. team mail whose address another (enabled) Email Account collects: skipped, the collector keeps it;
4. a reply in a thread Frappe already linked: kept as linked;
   one of our own notices (a new-order mail from the store's website) that Frappe filed under the
   customer in its Reply-To: skipped (:func:`_store_notice`);
   from a Customer's contact: on that contact's open deal (``crm.deals``; owned by the mailbox's user
   for direct mail, no owner for team mail);
   team mail from a domain in the category rules, a blocked domain, one of our own domains, or an
   automated sender (noreply and the like): *other mail* (below); the same as direct mail: skipped;
   from an existing CRM Lead: on that lead; when the deal it became is Won or Lost, on a deal as a
   customer's is (:func:`_past_deal_contact`);
   team mail from someone new: a new CRM Lead with no owner (a round robin address leaves the owner to
   CRM's Assignment Rule);
   team mail on a lead or deal (new or existing, a thread reply included) shares it with every staff
   user, silently (:func:`share_with_team`), and so does a deal converted from a shared lead
   (:func:`share_converted_deal`): Frappe CRM lets a Sales User read only records they own or hold a
   ToDo on. Direct mail does not: its lead or deal stays with its owner and Sales Managers, until the
   customer answers a staff reply: that answer goes to the staff mailbox's Reply-To, the team address,
   so it is team mail and shares the record (by design: whoever answers next can take it over);
   direct mail from someone new: skipped (a staff member's own mail never enters the POS).

A customer's conversation is a deal (:func:`to_deal`): once a mail is filed, a lead it went on that is not
other mail and still open is converted by CRM's own conversion, so staff find every customer in one list.
Mail on a converted lead shows on its deal, and marks the deal waiting or answered (:func:`status_on_deal`).
A lead lasts only while a stranger's mail waits for screening, and as other mail. A customer's mail on a
deal staff closed as Done opens it again (``crm.deals.reopen``). A returning customer's new deal goes to
the owner of their last one (``crm.deals.previous_owner``).

GunBroker questions: team mail from GunBroker's member-to-member address with a ``MsgId`` in the subject is
one conversation per MsgId (``crm.gunbroker``) when its listing is a gun of this store: a lead named after
the member with source GunBroker and that gun, every later mail of it on that lead (on its deal once
converted). The rule comes before the category rules, so these are not other mail; mail from that address
without a MsgId, or about a listing that is not ours (the store buys there too), is. A member asking again
(a new MsgId) while a conversation of theirs is open goes on that one (:func:`_member_place`).

GunBroker notices (a listing sold, an item won, an FFL transfer: ``gunbroker.notice``) carry the other
party in Reply-To, which Frappe files them under. Team mail of that kind is kept under no one, with an
Info Comment; direct mail of that kind is skipped. That person's own mail is then judged as anyone's;
a seller the store won from (a "won" notice) writing about the order is Vendor other mail. An Other
mail lead that only such notices made, before they were told apart, does not keep its sender's later
mail, a thread reply on it or direct mail included (:func:`_notice_made`): that mail is screened as a
stranger's, and the lead filed again as it is judged. :func:`repair_gunbroker_mail` (by hand)
files the ones already holding such mail, and merges a member's repeat conversation leads.

Other mail: team mail that is not a customer inquiry is kept, not dropped. Each sender has one CRM Lead
with the status ``Other mail`` and a category (``ffl_mail_category``: a category rule's, else what made
it other mail). The Leads list leaves those out (``api.crm.crm_list_data``), the Other mail view shows
them, and changing the status makes it an ordinary lead (:func:`other_mail_on_validate`). It can hold
account mail (a password reset sent to info@), so only Sales Managers see it until then: it is not
shared with the team until its status changes.

Screening: when an extension registers ``gunshop_crm_mail_screen``, team mail from someone new does
not become a lead in the pull. A short background job (:func:`screen_new_sender`) asks the providers
first; "not a customer" makes it other mail, with a Comment on the mail saying why. Any other answer
(customer, no opinion, a failing provider) makes an ordinary lead. The sender is checked again when
the job runs: a mail that was linked or a lead that appeared meanwhile goes by the normal rules and no
provider is asked. A job that fails itself makes the lead anyway. **Make lead** on the Communication
form (:func:`make_lead`) files a mail screened before other mail existed, stored without a lead.

Spam folder: with Lead Mail Settings › Spam folder set and a provider installed, each team mailbox's
spam folder is read every 10 minutes (:func:`check_spam_folders`), read-only, without marking anything.
Frappe cannot pull a second folder here: its "ALL" sync starts from one highest uid per account, and
each folder counts its own uids. So this keeps its own place, stores a kept mail with no uid, and
asks before storing. Spam leaves no record; a customer's mail is filed as usual, and any other mail
becomes other mail. With no answer it stops there and tries that mail again on the next run.

Sent folder: staff often answer from their mail client, not from CRM. Every 10 minutes each in-scope
mailbox's Sent folder (the one the server flags ``\\Sent``, RFC 6154) is read the same read-only way
(:func:`check_sent_folders`), the first time from 30 days back. For each sent mail, in order
(:func:`_sent_place`):

1. its Message-ID is already a Communication (sent from CRM, or filed before), or the POS sent it
   (a receipt, an agreement request): skipped;
2. it answers a mail on a CRM Lead / Deal (In-Reply-To / References): filed there; else the first
   To address outside the store that is a Customer's contact (their open deal) or a CRM Lead (that
   lead, other mail included; its deal Won or Lost: as a customer): filed there;
3. that first address is in a blocked domain or automated: skipped; so is a mail its headers mark
   automated or bulk (Auto-Submitted, Precedence, List-Id / List-Unsubscribe), whatever rule 2 says;
4. anyone else: from a collector, a new lead (the category rules apply, as to a new sender of team
   mail; no owner); from a staff mailbox, skipped, and nothing about it is stored.

A filed mail is a Sent Communication dated as the mail (:func:`_insert_sent`). It sends nothing: a
Communication is only mailed by ``make()``. CRM marks the record answered as for a reply sent from it;
a staff mailbox's mail owns an owner-less record (:func:`claim_on_reply`), a collector's is shared with
the team instead. The same mail coming in later (a reply that copied a team address) is "one we sent".

"Skipped" means never stored: the Communication ``before_insert`` raises Frappe's own
``SentEmailInInboxError``, which ``EmailAccount.receive`` answers with a plain rollback (no Error
Log, no failed count). Frappe's IMAP "ALL" sync starts each pull after the highest uid it has stored
for the account, so a skipped mail would be fetched again on every pull, and 100 skipped in a row
would stall the account; :func:`_remember_skipped_uid` keeps one marker Communication per account
(no sender, subject or body) at the highest skipped uid. "UNSEEN" sync marks a mail read when it
fetches it, and POP3 deletes it, so neither fetches a skipped mail twice. The same rollback would also
undo the place Frappe saves on an account's first pull (its UIDVALIDITY): :func:`_write_marker` puts it
back, so a mailbox whose first mail is skipped does not start over as a first sync on every pull.

lazy: two accounts pulling the same mail in the same second can both keep it (no lock between the
check and the insert); upgrade path: ``GET_LOCK`` on the Message-ID.

Mail inserted outside the pull (no ``flags.in_receive``) is never refused: it is routed by the same
rules after insert, a "skip" leaving it unlinked.

Owner (:func:`claim_on_reply`): the first mail a Sales User or Sales Manager sends on a CRM Lead or
Deal without an owner makes them its owner (on a converted lead, the deal's too), the way CRM's own assignment does (an assignment, which
CRM mirrors onto the owner field), made as the sender so no notice goes out. Everyone's assignment
stays, so anyone can take over later by changing the owner in CRM.

Pulling: Frappe pulls every Email Account every 10 minutes, which staff mailboxes keep; a team mailbox
is also queued for a pull every minute (:func:`pull_team_mailboxes`), so customer mail arrives within about a minute.
Mail sent on a CRM Lead or Deal leaves after Desk's 10 seconds for Undo, not at Frappe's next flush (:func:`send_crm_mail_now`).
A new lead's display name also goes to the sender's Contact when Frappe made that Contact from the mail (:func:`_name_auto_contact`), so converting the lead to a deal keeps the name.
"""
from __future__ import annotations

import hashlib
import re
import time
from functools import partial
from html import escape

import frappe
from frappe import _
from frappe.email.doctype.email_account.email_account import pull_from_email_account
from frappe.email.receive import InboundMail, SentEmailInInboxError
from frappe.integrations.doctype.connected_app.connected_app import has_token
from frappe.utils import add_days, cint, get_datetime, getdate, now, now_datetime, nowdate, parse_addr, split_emails, time_diff_in_seconds
from frappe.utils.background_jobs import enqueue, get_jobs
from frappe.utils.html_utils import sanitize_html
from frappe.utils.synchronization import filelock

from ffl_core.crm import TITLE, gunbroker, installed, team
from ffl_core.crm.deal import add_product_row
from ffl_core.crm.deals import DEAL, _split_name, is_closed, open_deal_for, previous_owner, reopen
from ffl_core.utils import acting_as, commit, html_to_plain_text

SETTINGS = team.SETTINGS
LEAD = "CRM Lead"
AUTO_LEAD = team.AUTO_LEAD
SKIP = "skip"
OWNER_FIELD = {"CRM Lead": "lead_owner", "CRM Deal": "deal_owner"}
# The one Communication per Email Account that records the highest skipped uid (see module doc).
MARKER_ID = "ffl-crm-skipped-mail-marker"
# The description of the Closed ToDo that shares a record with the team (share_with_team).
SHARED_NOTE = "Team mail: shared with the team (CRM mail rules)"
MARKER_SUBJECT = "Skipped mail marker (CRM mail rules): the highest mail uid this account left out"
_SAVEPOINT = "ffl_crm_mail"
SCREEN_HOOK = "gunshop_crm_mail_screen"
SCREEN_BODY_LIMIT = 4000
NOT_A_CUSTOMER = "Not a customer inquiry"   # the Info Comment on a mail the screening judged
OTHER_MAIL = "Other mail"                     # the CRM Lead Status of a sender who is not a customer
GB_NOTICE = "GunBroker notice"                # the Info Comment on a GunBroker notice kept under no one
GB_MEMBER = "GunBroker member"                # a GunBroker conversation's lead when the member has no name
REFILED = "Filed again: its earlier mail was only GunBroker notices with this address in Reply-To."
CATEGORY = "CRM Mail Category"
CATEGORY_FIELD = "ffl_mail_category"
SPAM = "spam"                                 # the provider's category: such mail from the spam folder is dropped
SPAM_JOB = "ffl_crm_spam_folder"
SPAM_PLACE = "ffl_crm_spam_place:"            # site global per Email Account: "<uidvalidity>:<last uid read>"
SPAM_BATCH = 25                               # mails per account per run
SPAM_FIRST_LOOK = 200                         # a new folder: only its latest mails are read
SPAM_ANSWER_FLAG = "ffl_crm_spam_answer"
SENT_JOB = "ffl_crm_sent_folder"
SENT_PLACE = "ffl_crm_sent_place:"            # as SPAM_PLACE; "none" once an account was found without one
SENT_BATCH = 100                              # mails per account per run: no provider to wait on
SENT_FIRST_DAYS = 30                          # a new Sent folder: only its mail of the last 30 days is read
SENT_BY_FLAG = "ffl_crm_sent_by"              # Communication flag: a mail read from a Sent folder, and its user
NO_SENT_FOLDER = "none"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Machine mail. Communication keeps no headers (Auto-Submitted, List-Unsubscribe), so the
# address's local part is the signal there is.
_AUTOMATED_LOCAL_PARTS = frozenset({
	"noreply", "no-reply", "no_reply", "donotreply", "do-not-reply", "do_not_reply",
	"mailer-daemon", "mailer_daemon", "postmaster", "bounce", "bounces",
})
_AUTOMATED_SUFFIXES = ("-noreply", "_noreply", "-no-reply", "_no-reply", ".noreply")


def domain_lines(value: str | None) -> list[str]:
	"""A settings field's domains: one per line, lowercase, without "@", no blanks or repeats."""
	out = []
	for line in (value or "").splitlines():
		d = line.strip().lower().lstrip("@").strip()
		if d and d not in out:
			out.append(d)
	return out


def _in(domain: str, domains: list[str]) -> bool:
	return any(domain == d or domain.endswith("." + d) for d in domains)


def is_automated(address: str) -> bool:
	local = address.split("@", 1)[0].strip().lower()
	local = re.sub(r"\+.*$", "", local)
	return local in _AUTOMATED_LOCAL_PARTS or local.endswith(_AUTOMATED_SUFFIXES)


# Autoreplies and bounces in a customer's thread, by subject (Communication keeps no Auto-Submitted header).
_AUTO_REPLY_SUBJECT = re.compile(r"^\s*(automatic reply|auto(matic)?[- ]?reply|auto:|out of (the )?office|undeliverable"
	r"|delivery status notification|returned mail|mail delivery (failed|failure))", re.I)


def _auto_reply(doc) -> bool:
	"""A received mail a machine wrote: an automated sender, or an autoreply's or bounce's subject.
	lazy: by subject only, as Communication keeps no headers; upgrade path: keep Auto-Submitted on pull."""
	return is_automated(parse_addr(doc.get("sender") or "")[1] or "") \
		or bool(_AUTO_REPLY_SUBJECT.match(doc.get("subject") or ""))


def take_over_lead_flag(doc, method=None):
	"""Email Account validate: CRM's own lead switch becomes ours."""
	if doc.get("create_lead_from_incoming_email") and doc.meta.has_field(AUTO_LEAD):
		doc.set(AUTO_LEAD, 1)
		doc.create_lead_from_incoming_email = 0


def contacts_with_email(email: str) -> set[str]:
	"""The Contacts that hold this address, in the Email IDs table or as the Contact's own email_id."""
	contacts = set(frappe.get_all("Contact Email", filters={"email_id": email, "parenttype": "Contact"}, pluck="parent"))
	return contacts | set(frappe.get_all("Contact", filters={"email_id": email}, pluck="name"))


def _customer_contact(email: str) -> str | None:
	"""The (oldest) Contact with this email address that is linked to a Customer."""
	contacts = contacts_with_email(email)
	if not contacts:
		return None
	found = frappe.get_all("Dynamic Link", filters={"parenttype": "Contact", "parent": ["in", list(contacts)],
		"link_doctype": "Customer"}, pluck="parent", order_by="creation asc", limit=1)
	return found[0] if found else None


def _mailbox_user(email_account: str) -> str | None:
	address = frappe.db.get_value("Email Account", email_account, "email_id")
	return address and frappe.db.get_value("User", {"email": address, "enabled": 1}, "name")


def _sender_category(email: str) -> str | None:
	"""The category that makes this sender's mail other mail, whatever it says; None for anyone else."""
	return _rule_category(email.rsplit("@", 1)[-1].lower()) or _unwanted_category(email)


def _unwanted_category(email: str) -> str | None:
	"""Why no mailbox wants this sender's mail: a blocked or own domain, or a machine."""
	domain = email.rsplit("@", 1)[-1].lower()
	settings = frappe.get_cached_doc(SETTINGS)
	return ("Blocked" if _in(domain, domain_lines(settings.blocked_sender_domains)) else None) \
		or ("Our store" if _in(domain, domain_lines(settings.own_domains)) else None) \
		or ("Automated" if is_automated(email) else None)


def _rule_category(domain: str) -> str | None:
	for rule in frappe.get_cached_doc(SETTINGS).get("category_rules") or []:
		if _in(domain, [rule.domain]):
			return rule.category
	return None


def _ensure_category(name: str) -> str:
	"""A category a provider named gets a record the first time it is seen."""
	if not frappe.db.exists(CATEGORY, name):
		frappe.get_doc({"doctype": CATEGORY, "category_name": name}).insert(ignore_permissions=True)
	return name


def other_mail_on_validate(doc, method=None):
	"""CRM Lead validate: a category belongs to other mail. Moving a lead off that status makes it an
	ordinary lead, which brings it back to the Leads list and shares it with the team."""
	if doc.get("status") == OTHER_MAIL:
		if not doc.get(CATEGORY_FIELD):
			doc.set(CATEGORY_FIELD, _ensure_category("Other"))
	elif doc.get(CATEGORY_FIELD):
		doc.set(CATEGORY_FIELD, None)
		if not doc.is_new():
			share_with_team(LEAD, doc.name)


def _addresses(doc) -> set[str]:
	out = set()
	for field in ("recipients", "cc", "bcc"):
		for part in split_emails(doc.get(field) or ""):
			address = parse_addr(part)[1]
			if address and "@" in address:
				out.add(address.strip().lower())
	return out


def _duplicate(doc) -> bool:
	"""The same mail is already in: one we sent, or received by another in-scope account. (The same
	account's own repeat is Frappe's: ``InboundMail.is_exist_in_system``.)"""
	message_id = doc.get("message_id")
	if not message_id:
		return False
	mine = {"name": ["!=", doc.name]} if doc.name else {}
	if frappe.db.exists("Communication", {"message_id": message_id, "sent_or_received": "Sent", **mine}):
		return True
	others = [a for a in team.in_scope_accounts() if a != doc.email_account]
	return bool(others) and bool(frappe.db.exists("Communication", {"message_id": message_id,
		"sent_or_received": "Received", "email_account": ["in", others], **mine}))


def _system_copy(doc) -> bool:
	"""Frappe's notice of a received mail to the record's owner and assignees (``EmailAccount.receive``:
	"New Email on …", the mail's subject and its In-Reply-To), back through that person's mailbox: we queued it
	to this mailbox for a received mail of that subject. The mail service gives it a Message-ID of its own, so
	:func:`_duplicate` misses it, and its In-Reply-To would put it in the conversation. It comes from the
	address we queued it from; an older Frappe sent it with no To and the mail's own sender."""
	originals = frappe.get_all("Communication", filters={"subject": doc.get("subject"), "sent_or_received": "Received",
		"email_account": ["!=", doc.email_account]}, pluck="name")
	if not originals:
		return False
	mailbox = frappe.db.get_value("Email Account", doc.email_account, "email_id")
	queued = frappe.get_all("Email Queue", filters={"communication": ["in", originals]}, fields=["name", "sender"])
	queued = [q for q in queued if frappe.db.exists("Email Queue Recipient", {"parent": q.name, "recipient": mailbox})]
	if not queued:
		return False
	sender = (parse_addr(doc.get("sender") or "")[1] or "").strip().lower()
	if any(sender == (parse_addr(q.sender or "")[1] or "").strip().lower() for q in queued):
		return True
	return not doc.get("recipients") and bool(frappe.db.exists("Communication",
		{"name": ["in", originals], "sender": doc.get("sender")}))


def _collected_elsewhere(row, account: str) -> bool:
	"""Another Email Account brings in this address's mail. A collector that no longer pulls mail does
	not count: its address's mail would then be lost everywhere."""
	return bool(row.collector) and row.collector != account \
		and bool(frappe.db.get_value("Email Account", row.collector, "enable_incoming"))


def _team_row(doc, account: str):
	"""(row, skip): the team address this mail counts for (None: direct mail), and whether another
	account collects it."""
	rows = team.rows()
	hit = [r for r in rows if r.address in _addresses(doc)]
	if hit:
		ours = [r for r in hit if r.collector == account]
		if ours:
			return ours[0], False
		open_rows = [r for r in hit if not _collected_elsewhere(r, account)]
		return (open_rows[0], False) if open_rows else (None, True)
	mine = [r for r in rows if r.collector == account]
	if mine:   # a collector: all its mail is team mail (a Bcc, a group that hides its address)
		own = (frappe.db.get_value("Email Account", account, "email_id") or "").lower()
		return next((r for r in mine if r.address == own), mine[0]), False
	return None, False


def _store_notice(doc, email: str) -> bool:
	"""A notice our own website sent with the customer in Reply-To (a new-order or cancelled-order
	mail). Frappe files received mail under the Reply-To address (``InboundMail.set_from``), so it
	reads as the customer writing, and Communication keeps no From header. What is left of the real
	sender is the display name: a company's name of ours over an address outside our domains.
	Kept as other mail it would make a lead under the customer's address that hides their real mail.
	lazy: matches the Company name only, so it misses a store whose website mails under another name;
	upgrade path: a "website sender names" list in Lead Mail Settings."""
	name = (doc.get("sender_full_name") or "").strip().lower()
	if not name or _in(email.rsplit("@", 1)[-1], domain_lines(frappe.get_cached_doc(SETTINGS).own_domains)):
		return False
	return name in {(c or "").strip().lower() for c in frappe.get_all("Company", pluck="company_name")}


def decide(doc) -> tuple | None:
	"""What to do with a received mail: None (not ours to touch), ("skip", reason), ("keep", row) as
	Frappe linked it, ("deal", contact, owner, row), ("lead", existing lead or None, row), ("other",
	category, row) or ("gunbroker", facts, row); *row* is the team address it counts for, None for direct mail."""
	if doc.get("communication_type") != "Communication" or doc.get("sent_or_received") != "Received":
		return None
	account = doc.get("email_account")
	if not account or not team.in_scope(account):
		return None
	if _duplicate(doc):
		return (SKIP, "already in")
	if _system_copy(doc):
		return (SKIP, "our own copy")
	row, collected = _team_row(doc, account)
	if collected:
		return (SKIP, "collected by another account")
	# A reply in a thread on a lead GunBroker notices made is judged as its sender's mail, below.
	if doc.get("reference_doctype") and not (doc.reference_doctype == LEAD
			and _notice_made(doc.reference_name, but=doc.get("name"))):
		return ("keep", row)
	name, email = parse_addr(doc.get("sender") or "")
	email = (email or "").strip().lower()
	if "@" not in email:
		return (SKIP, "no sender address")
	if _store_notice(doc, email):
		return (SKIP, "our own notice")
	gb = row and gunbroker.conversation(email, doc.get("subject"), _body_of(doc))
	# Ours when the conversation has its lead, or the listing is a gun of this store: the store also
	# buys on GunBroker, and a seller's answer to its own question is other mail.
	if gb:
		gb["place"] = _gunbroker_place(gb["msgid"])   # filed there by route, not looked up again
		if gb["place"] or (gunbroker.gun(gb) or (None,))[0]:
			return ("gunbroker", gb, row)
	notice = gunbroker.notice(email, doc.get("sender_full_name"), doc.get("subject"))
	if notice:
		return ("notice", notice, row) if row else (SKIP, "GunBroker notice")
	contact = _customer_contact(email)
	if contact:
		return ("deal", contact, None if row else _mailbox_user(account), row)
	if row:
		category = _sender_category(email)
		if category:
			return ("other", category, row)
	elif _unwanted_category(email):
		return (SKIP, "blocked sender")
	lead = frappe.db.get_value(LEAD, {"email": email}, "name")
	noticed = bool(lead) and _notice_made(lead, but=doc.get("name"))
	if noticed:
		lead = None   # judged as someone new; :func:`route` files that lead again
	if not lead and (row or noticed) and _order_mail(doc) and _gunbroker_seller(email):
		return ("other", gunbroker.SELLER_CATEGORY, row)
	past = lead and _past_deal_contact(lead)
	if past:
		return ("deal", past, None if row else _mailbox_user(account), row)
	if lead or row or noticed:
		# Direct mail from a sender only notices filed is kept, as when it went on that lead.
		return ("lead", lead, row)
	return (SKIP, "direct mail from someone new")


def _sender_lead(email: str, but: str | None = None) -> str | None:
	"""The sender's CRM Lead, unless GunBroker notices made it (:func:`_notice_made`): its sender is then
	judged as someone new."""
	lead = frappe.db.get_value(LEAD, {"email": email}, "name")
	return None if lead and _notice_made(lead, but) else lead


_PAGE = 20


def _notice_made(lead: str, but: str | None = None) -> bool:
	"""An Other mail lead all of whose received mail (the mail *but* left out) is GunBroker notices:
	made before notices were told apart (:func:`gunbroker.notice`), when the notice filed its Reply-To
	address as other mail and every later mail of that person went there, unseen. Read newest first, a
	page at a time, up to the first mail that is not a notice."""
	if frappe.db.get_value(LEAD, lead, "status") != OTHER_MAIL:
		return False
	seen = 0
	while True:
		mails = frappe.get_all("Communication", filters={"reference_doctype": LEAD, "reference_name": lead,
			"sent_or_received": "Received", "communication_type": "Communication", "name": ["!=", but or ""]},
			fields=["sender", "sender_full_name", "subject"], order_by="creation desc", start=seen, limit=_PAGE)
		if not all(gunbroker.notice(_address(m.sender), m.sender_full_name, m.subject) for m in mails):
			return False
		seen += len(mails)
		if len(mails) < _PAGE:
			return bool(seen)


def _order_mail(doc) -> bool:
	"""Mail about a GunBroker order (:func:`gunbroker.order_mail`), or an answer to such a mail of ours."""
	parent = doc.get("in_reply_to")
	return gunbroker.order_mail(doc.get("subject")) \
		or bool(parent) and gunbroker.order_mail(frappe.db.get_value("Communication", parent, "subject"))


def _address(sender: str | None) -> str:
	return (parse_addr(sender or "")[1] or "").strip().lower()


def _gunbroker_seller(email: str) -> bool:
	"""A seller the store won an item from on GunBroker: a "won" notice came with them in Reply-To."""
	# lazy: Communication.sender has no index, so this scans; only mail about a GunBroker order from someone
	# new asks; upgrade path: an index on sender.
	return any(gunbroker.notice(email, m.sender_full_name, m.subject) == "won" for m in frappe.get_all(
		"Communication", filters={"sender": email, "sent_or_received": "Received", "subject": ["like", gunbroker.WON_LIKE]},
		fields=["sender_full_name", "subject"], limit=20))


def _open_lead_status() -> str:
	"""The status CRM gives a new lead (its own ``validate_status``)."""
	lead = frappe.new_doc(LEAD)
	lead.validate_status()
	return lead.status


def _refile(lead: str, category: str | None, why: str) -> str:
	"""A lead GunBroker notices made, filed as its sender's own mail says: other mail of *category*, or
	(None) an ordinary lead, which shares it with the team (:func:`other_mail_on_validate`)."""
	doc = frappe.get_doc(LEAD, lead)
	if category:
		doc.status = OTHER_MAIL
		doc.set(CATEGORY_FIELD, _ensure_category(category))
	else:
		doc.status = _open_lead_status()
	doc.save(ignore_permissions=True)   # the mail rules file the system's own record, as on insert
	doc.add_comment("Info", why)
	return lead


def _new_lead(email: str, full_name: str | None, category: str | None = None, source: str = "Email",
		**fields) -> str:
	"""A new CRM Lead named *full_name* (the local part of *email* when blank); *fields* are set as given."""
	lead = frappe.new_doc(LEAD)
	lead.email = email
	lead.update(fields)
	if category:
		lead.status = OTHER_MAIL
		lead.set(CATEGORY_FIELD, _ensure_category(category))
	first, last = _split_name(full_name)
	named = bool(first) and (full_name or "").strip().lower() != email
	lead.first_name = first or email.split("@", 1)[0]
	lead.last_name = last
	if frappe.db.exists("CRM Lead Source", source):
		lead.source = source
	# No owner: a pool lead waits for its first reply, a round robin one for CRM's Assignment Rule.
	# The mail pull runs as the system, not as a CRM user; CRM's own lead creation inserts the same way.
	lead.insert(ignore_permissions=True)
	if named and email:
		_name_auto_contact(email, first, last)
	return lead.name


def _name_auto_contact(email: str, first: str, last: str) -> None:
	"""The sender's Contact that Frappe made from the mail (``get_contacts``, named after the address
	as "Jsmith42") takes the display name the lead has, so converting the lead to a deal (CRM copies
	the Contact's name onto the lead) keeps it. Only a Contact still as Frappe made it: its first name
	is the address's local part, no last name, linked to nothing (no Customer, no deal). Only the name
	fields change, never the document's name. Never stops the lead: a failure is logged."""
	frappe.db.savepoint("ffl_crm_contact")
	try:
		auto = frappe.unscrub(email.split("@", 1)[0])
		for name in sorted(contacts_with_email(email)):
			contact = frappe.db.get_value("Contact", name, ["first_name", "last_name"], as_dict=True)
			if not contact or contact.first_name != auto or contact.last_name \
					or frappe.db.exists("Dynamic Link", {"parenttype": "Contact", "parent": name}):
				continue
			frappe.db.set_value("Contact", name, {"first_name": first, "last_name": last,
				"full_name": f"{first} {last}".strip()}, update_modified=False)
			frappe.clear_document_cache("Contact", name)
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_contact")
		frappe.log_error(title=f"[{TITLE}] Contact not named from the mail: {email}", message=frappe.get_traceback())


def _link(doc, doctype: str, name: str) -> None:
	doc.reference_doctype = doctype
	doc.reference_name = name
	doc.save(ignore_permissions=True)   # the system's own mail record, as CRM's handler saves it


def route(doc, decision=None, screened: bool = False) -> tuple[str, str] | None:
	"""Where an incoming mail goes: (doctype, name) it was linked to, or None. Team mail from someone new
	waits for :func:`screen_new_sender` when a screening provider is installed, unless *screened*."""
	if decision is None:
		decision = decide(doc)
	if not decision or decision[0] not in ("keep", "deal", "lead", "other", "gunbroker", "notice"):
		return None
	if decision[0] == "notice":
		# Kept where the mail log shows it, under no one: its Reply-To is the other party, not its writer.
		if not frappe.db.exists("Comment", {"reference_doctype": "Communication", "reference_name": doc.name,
				"comment_type": "Info", "content": ["like", GB_NOTICE + "%"]}):
			doc.add_comment("Info", f"{GB_NOTICE} ({decision[1]}): not filed under {_sender(doc)}, the other party in its Reply-To.")
		return None
	if decision[0] == "keep":
		target = (doc.reference_doctype, doc.reference_name)
		row = decision[1]
	elif decision[0] == "deal":
		# A returning customer's new deal goes to whoever had them last.
		owner = decision[2] or previous_owner(decision[1])
		target = ("CRM Deal", open_deal_for(decision[1], owner=owner))
		row = decision[3]
		_link(doc, *target)
	elif decision[0] == "gunbroker":
		row = decision[2]
		target = _gunbroker_target(doc, decision[1])
		_link(doc, *target)
	elif decision[0] == "other":
		name, email = parse_addr(doc.get("sender") or "")
		email = email.strip().lower()
		row = decision[2]
		# A sender who already has a lead keeps it, and its status: staff may have made it a real one.
		# One GunBroker notices made takes the category this mail has.
		lead = frappe.db.get_value(LEAD, {"email": email}, "name")
		if lead and _notice_made(lead, but=doc.name):
			_refile(lead, decision[1], REFILED)
		target = (LEAD, lead or _new_lead(email, doc.get("sender_full_name") or name, decision[1]))
		_link(doc, *target)
	else:
		lead, row = decision[1], decision[2]
		if not lead:
			# Team mail from someone new, or mail from a sender only GunBroker notices filed (decide).
			if not screened and _queue_screening(doc):
				if doc.get("reference_doctype"):   # Frappe's thread link to a lead notices made: off until judged
					doc.db_set({"reference_doctype": None, "reference_name": None}, update_modified=False)
				return None
			name, email = parse_addr(doc.get("sender") or "")
			email = email.strip().lower()
			lead = frappe.db.get_value(LEAD, {"email": email}, "name")   # one GunBroker notices made
			if lead and _notice_made(lead, but=doc.name):
				_refile(lead, None, REFILED)
			lead = lead or _new_lead(email, doc.get("sender_full_name") or name)
		target = (LEAD, lead)
		_link(doc, *target)
	if row:
		_share_team_mail(*target)
	target = to_deal(*target)
	if target[0] == DEAL and not _auto_reply(doc):
		reopen(target[1])
	from ffl_core.crm import arrival_draft, memory, routing

	routing.mail_routed(doc, target)   # nobody owns it: assigned as Who handles what says, after the commit; never raises
	memory.mail_routed(doc, target)   # the customer memory reads it a few minutes from now; never raises
	arrival_draft.mail_routed(doc, target)   # a reply is drafted after the memory has read it; never raises
	return target if decision[0] != "keep" else None


def to_deal(doctype: str, name: str) -> tuple[str, str]:
	"""Where a customer's conversation lives: a deal. A lead that is not other mail, not converted and still
	open becomes one by CRM's own conversion (its mail shows on the deal); a converted lead is its deal.
	Anything else, or a conversion that fails (logged), stays as it is."""
	if doctype != LEAD:
		return doctype, name
	lead = frappe.db.get_value(LEAD, name, ["status", "converted"], as_dict=True)
	if not lead or lead.status == OTHER_MAIL:
		return doctype, name
	if lead.converted:
		return _lead_or_its_deal(name)
	if frappe.db.get_value("CRM Lead Status", lead.status, "type") not in ("Open", "Ongoing"):
		return doctype, name   # staff closed it (Unqualified, Junk): their call stands
	from ffl_core.crm.web_orders import _convert

	frappe.db.savepoint("ffl_crm_to_deal")
	try:
		return DEAL, _convert(name)
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_to_deal")
		frappe.log_error(title=f"[{TITLE}] Lead not converted to a deal: {name}", message=frappe.get_traceback())
		return doctype, name


def convert_open_leads(dry_run=1) -> dict:
	"""By hand, once after the upgrade: every lead that is still a customer's open conversation (not other
	mail, not converted, its status of type Open or Ongoing) becomes a deal, as new mail now does
	(:func:`to_deal`). Dry run by default: lists them and changes nothing; only an explicit 0 / false
	converts. Safe to run again: a converted lead is skipped."""
	dry = str(dry_run).strip().lower() not in ("0", "false", "no")
	statuses = frappe.get_all("CRM Lead Status", filters={"type": ["in", ["Open", "Ongoing"]],
		"name": ["!=", OTHER_MAIL]}, pluck="name")
	leads = frappe.get_all(LEAD, filters={"converted": 0, "status": ["in", statuses or [""]]},
		fields=["name", "email", "lead_name", "lead_owner", "status"], order_by="creation asc")
	report = {"dry_run": dry, "leads": len(leads), "converted": [], "failed": []}
	for lead in leads:
		if dry:
			report["converted"].append({"lead": lead.name, "name": lead.lead_name, "owner": lead.lead_owner})
			continue
		doctype, name = to_deal(LEAD, lead.name)
		bucket = "converted" if doctype == DEAL else "failed"
		report[bucket].append({"lead": lead.name, "deal": name if doctype == DEAL else None})
		commit()   # one lead at a time: a failure later keeps the ones done
	return report


def _share_team_mail(doctype: str, name: str) -> None:
	"""Team mail's lead or deal is shared with the team, other mail is not. Never fails the mail."""
	if doctype not in OWNER_FIELD or _is_other_mail(doctype, name):
		return
	frappe.db.savepoint("ffl_crm_share")
	try:
		share_with_team(doctype, name)
	except Exception:   # the mail stays where it went; the next team mail tries again
		frappe.db.rollback(save_point="ffl_crm_share")
		frappe.log_error(title=f"[{TITLE}] Team mail not shared: {doctype} {name}", message=frappe.get_traceback())


def _body_of(doc) -> str:
	"""A received mail's text. Frappe stores ``content`` on the mail after it is inserted, so while the
	rules run on the insert it is ``text_content`` (plain text mail) that holds the body."""
	return doc.get("content") or doc.get("text_content") or ""


def _gunbroker_target(doc, facts: dict) -> tuple[str, str]:
	"""Where a GunBroker member's mail goes: the lead of its conversation (the deal that lead became,
	once converted); a new conversation gets a lead named after the member, with the gun they asked
	about. The lead has no email address: the member's real one is hidden, and the sender is
	GunBroker's relay, which must not be where a lead's own mail or the lookups by email land.
	A member who asks again (a new MsgId) while their conversation is open (:func:`_member_place`) goes
	there, with the gun of the new question, and the lead keeps that MsgId too.
	lazy: two mails of one new conversation pulled in the same second make two leads; upgrade path:
	``GET_LOCK`` on the MsgId."""
	found = facts["place"] if "place" in facts else _gunbroker_place(facts["msgid"])   # decide found it
	if found:
		return found
	name = " ".join((doc.get("sender_full_name") or parse_addr(doc.get("sender") or "")[0] or "").split())
	name = name if name and "@" not in name else GB_MEMBER
	target = _member_place(name)
	if target:
		_keep_msgid(target, facts["msgid"])
	else:
		target = (LEAD, _new_lead("", name, source="GunBroker", **{gunbroker.MSGID_FIELD: facts["msgid"]}))
	found = gunbroker.gun(facts)
	if found and found[0]:
		add_product_row(*target, *found)
	return target


def _lead_or_its_deal(lead: str) -> tuple[str, str]:
	deal = frappe.db.get_value(LEAD, lead, "converted") and frappe.db.get_value(DEAL, {"lead": lead}, "name")
	return (DEAL, deal) if deal else (LEAD, lead)


def _past_deal_contact(lead: str) -> str | None:
	"""Who a converted lead's Won or Lost deal was for: their next conversation is a deal of its own, as a
	customer's is (``crm.deals.open_deal_for``). None while the lead or its deal is open."""
	doctype, name = _lead_or_its_deal(lead)
	if doctype != DEAL or not is_closed(frappe.db.get_value(DEAL, name, "status")):
		return None
	return frappe.db.get_value("CRM Contacts", {"parenttype": DEAL, "parent": name}, "contact",
		order_by="is_primary desc, idx asc")


# CRM's switches for communication_status, by the direction of the mail: (FCRM Settings field, status).
_FOLLOW_UP = {"Received": ("auto_reopen_on_new_communication", "Open"),
	"Sent": ("auto_mark_replied_on_response", "Replied")}


def status_on_deal(doc, method=None):
	"""Communication on_update: the newest mail of a converted lead marks its deal Open or Replied, as CRM
	marks the lead (``crm.utils.on_communication_update``; it brings only the waiting time to the deal). The
	Inbox lists a deal by this status. Never fails the mail: a failure is rolled back and logged."""
	if doc.get("reference_doctype") != LEAD or doc.get("sent_or_received") not in _FOLLOW_UP or not installed():
		return
	frappe.db.savepoint("ffl_crm_deal_status")
	try:
		doctype, deal = _lead_or_its_deal(doc.reference_name)
		switch, status = _FOLLOW_UP[doc.sent_or_received]
		if doctype != DEAL or not cint(frappe.db.get_single_value("FCRM Settings", switch)):
			return
		newest = frappe.get_all("Communication", filters={"reference_doctype": ["in", [LEAD, DEAL]],
			"reference_name": ["in", [doc.reference_name, deal]]}, pluck="name", order_by="creation desc", limit=1)
		if newest == [doc.name]:
			frappe.db.set_value(DEAL, deal, "communication_status", status, update_modified=False)
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_deal_status")
		frappe.log_error(title=f"[{TITLE}] Deal of a lead's mail not marked: {doc.name}", message=frappe.get_traceback())


def _gunbroker_place(msgid: str) -> tuple[str, str] | None:
	"""Where a GunBroker conversation is: the lead that has its MsgId, as its own or as one a member's
	later question joined to it (:data:`gunbroker.MORE_MSGIDS_FIELD`); the deal that lead became, once
	converted."""
	lead = frappe.db.get_value(LEAD, {gunbroker.MSGID_FIELD: msgid}, "name")
	if not lead:
		# lazy: a LIKE over the leads that joined a MsgId (no index); upgrade path: a child table of MsgIds.
		more = gunbroker.MORE_MSGIDS_FIELD
		lead = next((r.name for r in frappe.get_all(LEAD, filters={more: ["like", f"%,{msgid},%"]}, fields=["name", more])
			if f",{msgid}," in (r.get(more) or "")), None)
	return _lead_or_its_deal(lead) if lead else None


def _keep_msgid(target: tuple[str, str], msgid: str) -> None:
	"""The conversation's lead (a deal's lead) keeps a MsgId a member's later question joined to it."""
	lead = target[1] if target[0] == LEAD else frappe.db.get_value(DEAL, target[1], "lead")
	if lead:
		more = gunbroker.MORE_MSGIDS_FIELD
		frappe.db.set_value(LEAD, lead, more, gunbroker.joined(frappe.db.get_value(LEAD, lead, more), msgid),
			update_modified=False)


def _member_place(member: str) -> tuple[str, str] | None:
	"""The member's newest open GunBroker conversation: a lead it made that is not closed, or the deal
	that lead became while the deal is open, with a mail of the member under that same name on it. Only a
	GunBroker user name (:func:`gunbroker.user_name`) is one member: not a person's name, nor GunBroker's
	own services that write for many members, nor the stand-in name."""
	if not gunbroker.user_name(member):
		return None
	closed = frappe.get_all("CRM Lead Status", filters={"type": ["in", ["Won", "Lost"]]}, pluck="name")
	for lead in frappe.get_all(LEAD, filters={"lead_name": member, gunbroker.MSGID_FIELD: ["is", "set"]},
			fields=["name", "status", "converted"], order_by="creation desc"):
		place = None
		if lead.converted:
			deal = frappe.db.get_value(DEAL, {"lead": lead.name}, ["name", "status"], as_dict=True)
			place = (DEAL, deal.name) if deal and not is_closed(deal.status) else None
		elif lead.status not in (*closed, OTHER_MAIL):
			place = (LEAD, lead.name)
		if place and frappe.db.exists("Communication", {"reference_doctype": ["in", [LEAD, DEAL]],
				"reference_name": ["in", list({lead.name, place[1]})], "sent_or_received": "Received",
				"sender": gunbroker.SENDER, "sender_full_name": member}):
			return place
	return None


def repair_gunbroker_mail(dry_run=1) -> dict:
	"""By hand only (``bench --site <site> execute ffl_core.crm.mail.repair_gunbroker_mail``, then again
	with ``--kwargs "{'dry_run': 0}"``): the mail filed before GunBroker notices and repeat questions
	were told apart. Nothing is written unless *dry_run* is 0.

	* ``pinned``: Other mail leads GunBroker notices made that a person's mail went on since. A seller the
	  store won from, writing about the order, becomes Vendor other mail; anyone else is judged as someone new is: the screening
	  providers on their newest mail (not asked in a dry run), an ordinary lead unless they say "not a
	  customer". The notices stay on the lead.
	* ``duplicates``: one member's open GunBroker conversation leads (named after a GunBroker user name),
	  merged into the oldest (mail, guns, comments, assignments, MsgIds; ``rename_doc`` merge).

	A record that fails is rolled back, logged and reported; the rest go on."""
	apply = dry_run in (0, "0")
	report = {"dry_run": not apply, "pinned": [], "duplicates": [], "failed": []}
	for lead in frappe.get_all(LEAD, filters={"status": OTHER_MAIL, "email": ["is", "set"]},
			fields=["name", "email", CATEGORY_FIELD], order_by="creation asc"):
		mails = frappe.get_all("Communication", filters={"reference_doctype": LEAD, "reference_name": lead.name,
			"sent_or_received": "Received", "communication_type": "Communication"},
			fields=["name", "sender", "sender_full_name", "subject", "in_reply_to"], order_by="communication_date desc")
		notices = [m for m in mails if gunbroker.notice(_address(m.sender), m.sender_full_name, m.subject)]
		people = [m for m in mails if m not in notices]
		if not notices or not people or frappe.db.exists("Comment", {"reference_doctype": LEAD,
				"reference_name": lead.name, "comment_type": "Info", "content": REFILED}):
			continue   # nothing pinned, or filed again already (here, or by a mail since)
		seller = any(_order_mail(m) for m in people) and _gunbroker_seller(lead.email)
		entry = {"lead": lead.name, "email": lead.email, "category": lead.get(CATEGORY_FIELD), "notices": len(notices),
			"mails": len(people), "action": gunbroker.SELLER_CATEGORY if seller else "screen"}
		report["pinned"].append(entry)
		if apply:
			_repair(report, entry, partial(_repair_pinned, lead.name, seller, people[0].name, entry))
	closed = frappe.get_all("CRM Lead Status", filters={"type": ["in", ["Won", "Lost"]]}, pluck="name")
	members: dict[str, list] = {}
	for lead in frappe.get_all(LEAD, filters={gunbroker.MSGID_FIELD: ["is", "set"], "converted": 0,
			"status": ["not in", [*closed, OTHER_MAIL]]}, fields=["name", "lead_name"], order_by="creation asc"):
		if gunbroker.user_name(lead.lead_name):
			members.setdefault(lead.lead_name.strip().lower(), []).append(lead.name)
	for names in members.values():
		if len(names) < 2:
			continue
		entry = {"member": frappe.db.get_value(LEAD, names[0], "lead_name"), "keep": names[0], "merge": names[1:]}
		report["duplicates"].append(entry)
		if apply:
			for dup in names[1:]:
				_repair(report, {"lead": dup}, partial(_merge_gunbroker_lead, dup, names[0]))
	return report


def _repair(report: dict, entry: dict, fix) -> None:
	frappe.db.savepoint("ffl_crm_gb_repair")
	try:
		fix()
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_gb_repair")
		frappe.log_error(title=f"[{TITLE}] GunBroker mail repair failed: {entry}", message=frappe.get_traceback())
		report["failed"].append(entry)


def _repair_pinned(lead: str, seller: bool, newest: str, entry: dict) -> None:
	if seller:
		_refile(lead, gunbroker.SELLER_CATEGORY, REFILED)
		entry["result"] = gunbroker.SELLER_CATEGORY
		return
	doc = frappe.get_doc("Communication", newest)
	row = _team_row(doc, doc.email_account)[0] if doc.email_account else None
	answer = _ask_providers(_mail_for_providers(doc, row.address if row else "")) if frappe.get_hooks(SCREEN_HOOK) else None
	if answer and not answer["customer"]:
		doc.add_comment("Info", _judged(answer))
		entry["result"] = _answer_category(answer)
	else:
		entry["result"] = "lead"
	_refile(lead, None if entry["result"] == "lead" else entry["result"], REFILED)


def _merge_gunbroker_lead(dup: str, keep: str) -> None:
	"""*dup*'s guns onto *keep*, then *dup* merged into it; *keep* takes *dup*'s owner when it has none."""
	from frappe.model.rename_doc import rename_doc

	from ffl_core.crm.deal import SERIAL_FIELD
	from ffl_core.crm.item import PRODUCT

	for row in frappe.get_doc(LEAD, dup).get("products") or []:
		item = frappe.db.get_value(PRODUCT, row.product_code, "erpnext_item_code")
		if item:
			add_product_row(LEAD, keep, item, row.get(SERIAL_FIELD))
	for msgid in [frappe.db.get_value(LEAD, dup, gunbroker.MSGID_FIELD),
			*(frappe.db.get_value(LEAD, dup, gunbroker.MORE_MSGIDS_FIELD) or "").split(",")]:
		if msgid:
			_keep_msgid((LEAD, keep), msgid)
	owner = frappe.db.get_value(LEAD, dup, "lead_owner")
	if owner and not frappe.db.get_value(LEAD, keep, "lead_owner"):
		frappe.db.set_value(LEAD, keep, "lead_owner", owner)
	# One shared ToDo per user is enough (share_with_team).
	have = set(frappe.get_all("ToDo", filters={"reference_type": LEAD, "reference_name": keep}, pluck="allocated_to"))
	frappe.db.delete("ToDo", {"reference_type": LEAD, "reference_name": dup, "description": SHARED_NOTE,
		"allocated_to": ["in", list(have) or [""]]})
	rename_doc(doctype=LEAD, old=dup, new=keep, merge=True, ignore_permissions=True, show_alert=False, rebuild_search=False)


def _is_other_mail(doctype: str, name: str) -> bool:
	return doctype == LEAD and frappe.db.get_value(LEAD, name, "status") == OTHER_MAIL


_LINK_HERE = re.compile(r"<a\b(?![^>]*\btarget\s*=)", re.I)
_MARKUP = re.compile(r"<\s*(?:br|p|div|span|a|table|html|body|img|blockquote|pre|ul|ol|h[1-6])\b", re.I)


def mail_body_html(body: str | None) -> str | None:
	"""A received mail's body as CRM can show it. CRM puts the stored body into a frame as HTML:

	* a plain text mail (Frappe stores its text, every line break doubled) would run together into
	  one paragraph, so its text is escaped and each line break becomes a ``<br>``;
	* a link followed inside the frame loads the other site there, and most sites refuse a frame, so
	  every link that names no target opens in a new tab.

	Running it on its own result changes nothing."""
	if not body:
		return body
	if not _MARKUP.search(body):
		body = escape(body.replace("\r\n", "\n").replace("\n\n", "\n").strip(), quote=False).replace("\n", "<br>")
	return _LINK_HERE.sub('<a target="_blank"', body)


def one_line(subject: str | None) -> str | None:
	return " ".join(subject.split()) if subject else subject


def tidy_received_mail(doc, method=None):
	"""Communication validate: a received mail's body (:func:`mail_body_html`) and subject. On validate, not on
	the insert: a mail pull writes the body again right after the insert, and saves."""
	if doc.sent_or_received == "Received" and doc.communication_medium == "Email":
		doc.content = mail_body_html(doc.content)
		# A long subject arrives folded over two lines; the copy Frappe sends the owner has it on one,
		# so :func:`_system_copy` would not know the two as the same mail.
		doc.subject = one_line(doc.subject)


def skip_unwanted(doc, method=None):
	"""Communication before_insert, during a mail pull only: refuse the mail :func:`decide` skips.
	A failure of the rules themselves keeps the mail (as before them): never lose a mail on our bug.
	A mail read from a Sent folder (:func:`_insert_sent`) is dated as the mail, so CRM's timeline and its
	"last mail" (``communication_status``) put it where it was sent, and owned by its mailbox's user."""
	if doc.flags.get(SENT_BY_FLAG) is not None:
		doc.creation = doc.communication_date
		if doc.flags.get(SENT_BY_FLAG):
			doc.owner = doc.flags.get(SENT_BY_FLAG)
		return
	if not doc.flags.get("in_receive") or not installed():
		return
	try:
		decision = decide(doc)
	except frappe.QueryDeadlockError:
		raise   # the database dropped the save too
	except Exception:
		frappe.log_error(title=f"[{TITLE}] Incoming mail rules failed", message=frappe.get_traceback())
		return
	doc.flags.ffl_crm_decision = decision
	if decision and decision[0] == SKIP:
		_remember_skipped_uid(doc)
		raise SentEmailInInboxError(decision[1])


def fill_recipients(doc, method=None):
	"""Communication before_insert, after :func:`skip_unwanted` decided on the mail as it came: a received
	mail with no To the POS keeps (GunBroker's member mail) gets its Email Account's address, the address
	it reached. Frappe CRM's Reply splits ``recipients`` first and opens an empty composer on a mail
	without; with it, Reply goes to the sender, from that mailbox.
	Patch ``fill_received_mail_recipients`` does the same for the mail already in."""
	if doc.get("sent_or_received") != "Received" or doc.get("communication_medium") != "Email" \
			or (doc.get("recipients") or "").strip() or not doc.get("email_account"):
		return
	address = frappe.db.get_value("Email Account", doc.email_account, "email_id")
	if address:
		doc.recipients = address


def drop_own_copies(doc, method=None):
	"""Communication before_insert: a mail sent from CRM is not copied to the mailbox it leaves from, nor to
	a team address: CRM has the mail, and Frappe sends one mail per recipient, so each such copy shows the
	mail once more in the store's mailbox. CRM's Reply All copies the store address the customer wrote to.
	A colleague's own address stays, and so does a mail with no other recipient."""
	if doc.get("sent_or_received") != "Sent" or doc.get("communication_medium") != "Email" \
			or doc.get("reference_doctype") not in OWNER_FIELD or not (doc.get("cc") or doc.get("bcc")) \
			or doc.flags.get("in_receive") or doc.flags.get(SENT_BY_FLAG) is not None:
		return
	own = {(r.address or "").strip().lower() for r in team.rows()} | {_address(doc.get("sender"))}
	kept = {field: [part for part in split_emails(doc.get(field) or "") if _address(part) not in own]
		for field in ("cc", "bcc")}
	if not (doc.get("recipients") or "").strip() and not (kept["cc"] or kept["bcc"]):
		return
	for field, parts in kept.items():
		doc.set(field, ", ".join(parts) or None)


def _remember_skipped_uid(doc) -> None:
	"""IMAP "ALL" sync: after the pull's rollback, raise the account's marker to this mail's uid, and put
	back the folder place the rollback took with it (:func:`_write_marker`)."""
	uid = cint(doc.get("uid"))
	if uid <= 0:
		return
	account = frappe.db.get_value("Email Account", doc.email_account, ["use_imap", "email_sync_option"], as_dict=True)
	if account and account.use_imap and account.email_sync_option == "ALL":
		frappe.db.after_rollback.add(partial(_write_marker, doc.email_account, uid, _folder_places(doc.email_account)))


def _folder_places(email_account: str) -> dict[str, tuple]:
	"""The account's IMAP Folder rows as this transaction sees them: {row name: (uidvalidity, uidnext)}."""
	return {r.name: (r.uidvalidity, r.uidnext) for r in frappe.get_all("IMAP Folder",
		filters={"parenttype": "Email Account", "parent": email_account}, fields=["name", "uidvalidity", "uidnext"])}


def _write_marker(email_account: str, uid: int, places: dict | None = None) -> None:
	"""Runs right after ``EmailAccount.receive`` rolled the skipped mail back, in a transaction of its
	own: written and committed here (the next mail's commit may never come).

	The first mail of a pull shares its transaction with Frappe's check of the folder's UIDVALIDITY
	(``EmailServer.check_imap_uidvalidity``). When that check found no saved UIDVALIDITY (the account's
	first pull) or a changed one, it set every stored mail of the account to uid -1 and saved the new
	UIDVALIDITY on the IMAP Folder row, uncommitted; the rollback of a skipped first mail undid both. A
	staff mailbox, whose mail is mostly skipped, then never saved its place: every pull started over as
	a first sync, re-reading its newest mails and setting uid -1 on every stored mail again. *places*
	is the folder rows as the rolled-back transaction saw them; a row the rollback changed is written
	again here, with Frappe's uid -1, before the marker, in one commit (a marker without the place, or
	the place without a marker, would start the next pull from the mailbox's oldest mail)."""
	frappe.db.savepoint("ffl_crm_marker")
	try:
		lost = {name: place for name, place in (places or {}).items()
			if place[0] and tuple(frappe.db.get_value("IMAP Folder", name, ["uidvalidity", "uidnext"]) or ()) != place}
		if lost:
			# Frappe's own statement (check_imap_uidvalidity): the uids of the old numbering mean nothing now.
			frappe.db.set_value("Communication", {"communication_medium": "Email", "email_account": email_account},
				"uid", -1, update_modified=False)
			for name, (validity, uidnext) in lost.items():
				frappe.db.set_value("IMAP Folder", name, {"uidvalidity": validity, "uidnext": uidnext},
					update_modified=False)
		found = frappe.db.get_value("Communication", {"email_account": email_account, "message_id": MARKER_ID},
			["name", "uid"], as_dict=True)
		if found:
			if cint(found.uid) < uid:
				frappe.db.set_value("Communication", found.name, "uid", uid, update_modified=False)
		else:
			# Row only: no hooks, no notification, nothing for CRM to show (no sender, no reference).
			frappe.get_doc({"doctype": "Communication", "communication_type": "Automated Message",
				"communication_medium": "Email", "sent_or_received": "Received", "email_account": email_account,
				"message_id": MARKER_ID, "uid": uid, "subject": MARKER_SUBJECT, "status": "Closed", "seen": 1,
				"communication_date": now()}).db_insert()
		commit()
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_marker")
		frappe.log_error(title=f"[{TITLE}] Skipped mail marker not written: {email_account}",
			message=frappe.get_traceback())


def on_incoming(doc, method=None):
	"""Communication after_insert. Never fails the mail pull: a failure is rolled back and logged."""
	if not installed():
		return
	decision = doc.flags.get("ffl_crm_decision")
	answer = frappe.flags.get(SPAM_ANSWER_FLAG)
	if answer is None or doc.get("communication_type") != "Communication":
		_route_logged(doc, decision)
		return
	doc.add_comment("Info", _("Found in the spam folder."))
	if decision and decision[0] in ("lead", "other") and not answer.get("known"):
		row = decision[-1]
		if answer.get("customer"):
			decision = ("lead", _sender_lead(_sender(doc), but=doc.name), row)
		else:
			doc.add_comment("Info", _judged(answer))
			decision = ("other", _sender_category(_sender(doc)) or _answer_category(answer), row)
	_route_logged(doc, decision, screened=True)


def _route_logged(doc, decision, screened: bool = False) -> None:
	frappe.db.savepoint(_SAVEPOINT)
	try:
		route(doc, decision, screened)
	except frappe.QueryDeadlockError:
		# The database dropped the whole transaction, the savepoint with it: the caller may try again.
		frappe.db.rollback()
		raise
	except Exception:
		frappe.db.rollback(save_point=_SAVEPOINT)
		doc.reference_doctype = doc.reference_name = None   # as stored again
		frappe.log_error(title=f"[{TITLE}] Incoming mail not routed: {doc.name}", message=frappe.get_traceback())


def _queue_screening(doc) -> bool:
	"""Whether the lead for this mail is left to :func:`screen_new_sender` (queued once the mail commits)."""
	if not frappe.get_hooks(SCREEN_HOOK):
		return False
	try:
		frappe.enqueue("ffl_core.crm.mail.screen_new_sender", queue="short", enqueue_after_commit=True,
			job_id=f"ffl_crm_mail_screen:{doc.name}", deduplicate=True, communication=doc.name)
	except Exception:   # no queue to wait on: no screening, the lead is made now
		frappe.log_error(title=f"[{TITLE}] Mail screening not queued: {doc.name}", message=frappe.get_traceback())
		return False
	return True


def screen_new_sender(communication: str) -> None:
	"""Background job: the lead for team mail from someone new, after the ``gunshop_crm_mail_screen``
	providers have judged it. Jobs for one sender run one at a time, so two mails from the same new
	sender make one lead, and the second is not screened. A failure of the job itself (the lock, the
	database) is logged and the lead is made anyway: the mail ends as a lead or as a "not a customer"
	note, never as nothing."""
	try:
		sender = frappe.db.get_value("Communication", communication, "sender")
		if not sender:
			return
		email = parse_addr(sender)[1].strip().lower()
		with filelock("ffl_crm_mail_screen_" + hashlib.md5(email.encode()).hexdigest(), timeout=120):
			for attempt in range(2):
				commit()   # a fresh snapshot: what the job that held the lock before us wrote is visible
				try:
					_screen(communication)
					break
				except frappe.QueryDeadlockError:
					# Another sender's job took the same row (the lead number) first; once more, so
					# the verdict is not lost to the fallback below.
					if attempt:
						raise
	except Exception:
		frappe.log_error(title=f"[{TITLE}] Mail screening failed: {communication}", message=frappe.get_traceback())
		try:
			doc = frappe.get_doc("Communication", communication)
			_route_logged(doc, decide(doc), screened=True)
		except Exception:
			frappe.log_error(title=f"[{TITLE}] Screened mail not routed: {communication}", message=frappe.get_traceback())


def _screen(communication: str) -> None:
	doc = frappe.get_doc("Communication", communication)
	decision = decide(doc)
	if decision and decision[0] == "lead" and not decision[1]:
		answer = _ask_providers(_mail_for_providers(doc, decision[2].address if decision[2] else ""))
		# A provider can take seconds. Rows another job wrote meanwhile (the lead number) must not be
		# locked from the snapshot taken before: MariaDB refuses that (1020) and drops the transaction.
		# Only reads came before, so nothing of ours is committed early.
		commit()
		if answer and not answer["customer"]:
			doc.add_comment("Info", _judged(answer))
			_route_logged(doc, ("other", _answer_category(answer), decision[2]), screened=True)
			return
	# A lead or customer that appeared meanwhile, or a mail linked since: the normal rules, no provider.
	_route_logged(doc, decision, screened=True)


def screened_out(doc) -> bool:
	"""A received mail the screening judged "not a customer": unlinked, with that note on it."""
	return bool(doc.get("communication_type") == "Communication" and doc.get("sent_or_received") == "Received"
		and not doc.get("reference_doctype") and frappe.db.exists("Comment", {"reference_doctype": "Communication",
		"reference_name": doc.name, "comment_type": "Info", "content": ["like", NOT_A_CUSTOMER + "%"]}))


def mark_screened_out(doc, method=None):
	"""Communication onload: tells the form to show **Make lead**."""
	if installed() and screened_out(doc):
		doc.set_onload("ffl_screened_out", 1)


def make_lead(communication: str) -> tuple[str, str]:
	"""A mail the screening left without a lead gets one, by the normal rules (a customer's mail goes on
	their deal): (doctype, name) it was linked to. Refused for any other mail."""
	doc = frappe.get_doc("Communication", communication)
	# No Communication permission check: Sales Users have none (CRM reads mail through its own API), and
	# a screened-out mail is team mail by construction. The caller's CRM role is the endpoint's gate.
	if not screened_out(doc):
		frappe.throw(_("Only a mail that was checked and judged not to be from a customer, and has no lead yet, can be turned into a lead."),
			title=_("Not a screened mail"))
	target = route(doc, decide(doc), screened=True)
	if not target:
		frappe.throw(_("The mail rules would not file this mail anywhere now (a blocked or automated sender)."),
			title=_("No lead made"))
	return target


def _sender(doc) -> str:
	return parse_addr(doc.get("sender") or "")[1].strip().lower()


def _mail_for_providers(doc, team_address: str) -> dict:
	name = parse_addr(doc.get("sender") or "")[0]
	return {"communication": doc.name, "sender": _sender(doc), "sender_name": doc.get("sender_full_name") or name,
		"to": sorted(_addresses(doc)), "subject": doc.get("subject") or "",
		"body": html_to_plain_text(doc.get("content") or "")[:SCREEN_BODY_LIMIT], "team_address": team_address}


def _ask_providers(mail: dict) -> dict | None:
	"""A provider's verdict: "not a customer" from any of them wins, else "customer" if one said so; None
	when none has an opinion."""
	verdict = None
	for hook in frappe.get_hooks(SCREEN_HOOK):
		try:
			answer = frappe.get_attr(hook)(dict(mail))
		except Exception:
			frappe.log_error(title=f"{SCREEN_HOOK} provider failed: {hook}")
			continue
		if isinstance(answer, dict) and answer.get("customer") is False:
			verdict = answer
			break
		if isinstance(answer, dict) and answer.get("customer") is True:
			verdict = answer
	return verdict


def _judged(answer: dict) -> str:
	return f"{NOT_A_CUSTOMER} ({answer.get('category') or 'other'}): {answer.get('reason') or 'no reason given'}"


def _answer_category(answer: dict) -> str:
	"""The provider's category as the store spells it: "ffl" files under an existing "FFL"."""
	category = answer.get("category") or "other"
	return frappe.db.get_value(CATEGORY, category) or category.capitalize()


def check_spam_folders():
	"""Cron, every 10 minutes: one job per team mailbox, when a folder is set and someone can judge."""
	if not installed() or not frappe.get_hooks(SCREEN_HOOK):
		return
	if not frappe.get_cached_doc(SETTINGS).get("spam_folder"):
		return
	accounts = frappe.get_all("Email Account", filters={"name": ["in", sorted(team.collectors()) or [""]],
		"enable_incoming": 1, "awaiting_password": 0, "use_imap": 1}, pluck="name")
	for account in accounts:
		enqueue("ffl_core.crm.mail.check_spam_folder", "long", job_id=f"{SPAM_JOB}:{account}", deduplicate=True,
			account=account)


def check_spam_folder(account: str) -> None:
	"""One mailbox's spam folder, from where the last run stopped (:func:`_read_folder`)."""
	folder = frappe.get_cached_doc(SETTINGS).get("spam_folder")
	email_account = frappe.get_doc("Email Account", account)
	server = _connect(email_account, "Spam")
	if not server:
		return
	try:
		if not _read_folder(server, email_account, folder, SPAM_PLACE, SPAM_BATCH, _judge_spam_mail, "Spam",
				start=lambda server, uidnext: max(uidnext - SPAM_FIRST_LOOK - 1, 0)):
			frappe.log_error(title=f"[{TITLE}] No such folder in {account}: {folder}")
	finally:
		server.logout()


def _connect(email_account, what: str):
	"""The account's IMAP connection, or None (logged)."""
	try:
		# in_receive: without it Frappe logs the connection out before returning it.
		return email_account.get_incoming_server(in_receive=True)
	except Exception:
		frappe.log_error(title=f"[{TITLE}] {what} folder not reached: {email_account.name}", message=frappe.get_traceback())
		return None


def _quoted(folder: str) -> str:
	return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _read_folder(server, email_account, folder: str, place: str, batch: int, handle, what: str, start) -> bool:
	"""Read a folder other than the one Frappe pulls, from where the last run stopped: False when it
	cannot be selected. Selected read-only and fetched with PEEK, so nothing in the mailbox changes.
	*handle* (raw, email_account) answers whether a mail is finished with: False stops the run there,
	to try that mail again next time. Each mail ends in its own commit with the place saved
	(site global *place* + account: "<uidvalidity>:<last uid read>"). A folder seen for the first time,
	or whose uids were renumbered, starts after the uid *start* (server, UIDNEXT) gives."""
	status, _data = server.imap.select(_quoted(folder), readonly=True)
	if status != "OK":
		return False
	key = place + email_account.name
	validity, last = _folder_place(server, folder, key, start)
	_status, found = server.imap.uid("search", None, f"UID {last + 1}:*")
	# "n:*" always answers the newest mail, even when it is older than n.
	uids = [int(uid) for uid in (found[0] or b"").split() if int(uid) > last]
	for uid in sorted(uids)[:batch]:
		_status, fetched = server.imap.uid("fetch", str(uid), "(BODY.PEEK[])")
		raw = next((part[1] for part in fetched or [] if isinstance(part, tuple)), None)
		# Nothing came back: the next run's search says whether the mail is still there.
		if not raw or not _mail_finished(handle, raw, email_account, uid, what):
			break
		frappe.db.set_global(key, f"{validity}:{uid}")
		commit()
	return True


def _folder_place(server, folder: str, key: str, start) -> tuple[str, int]:
	"""(the folder's UIDVALIDITY, the last uid read)."""
	_status, status = server.imap.status(_quoted(folder), "(UIDVALIDITY UIDNEXT)")
	validity = server.parse_imap_response("UIDVALIDITY", status[0]) or ""
	uidnext = cint(server.parse_imap_response("UIDNEXT", status[0]))
	saved, _sep, last = (frappe.db.get_global(key) or "").partition(":")
	return validity, cint(last) if saved == validity else start(server, uidnext)


def _mail_finished(handle, raw: bytes, email_account, uid: int, what: str) -> bool:
	"""A mail that cannot be read or kept is logged and passed over: it must not stop the rest of the folder."""
	try:
		return handle(raw, email_account)
	except Exception:
		frappe.log_error(title=f"[{TITLE}] {what} folder mail left out: {email_account.name} uid {uid}",
			message=frappe.get_traceback())
		return True


def _judge_spam_mail(raw: bytes, email_account) -> bool:
	"""One mail from the spam folder: whether it is finished with. False: no provider had an answer, so
	it is tried again. A sender the store knows needs no opinion."""
	mail = InboundMail(raw, email_account)
	if mail.is_sender_same_as_receiver() or mail.is_exist_in_system():
		return True
	sender = (mail.from_email or "").strip().lower()
	if "@" not in sender:
		return True
	if _customer_contact(sender) or frappe.db.exists(LEAD, {"email": sender}):
		answer = {"known": True}
	else:
		data = mail.as_dict()
		answer = _ask_providers({"communication": "", "sender": sender, "sender_name": mail.from_real_name or "",
			"to": sorted(_addresses(data)), "subject": mail.subject or "",
			"body": html_to_plain_text(mail.content or "")[:SCREEN_BODY_LIMIT], "team_address": email_account.email_id})
		commit()   # a fresh snapshot after the slow call, as in _screen
		if not answer:
			return False
		if not answer["customer"] and answer.get("category") == SPAM:
			return True
	frappe.flags[SPAM_ANSWER_FLAG] = answer
	frappe.db.savepoint("ffl_crm_spam")
	try:
		mail.process()
	except SentEmailInInboxError:
		frappe.db.rollback(save_point="ffl_crm_spam")
	except frappe.QueryDeadlockError:
		# The transaction is gone (the savepoint with it): not finished, the next run tries it again.
		frappe.db.rollback()
		return False
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_spam")
		raise
	finally:
		frappe.flags.pop(SPAM_ANSWER_FLAG, None)
	return True


def check_sent_folders():
	"""Cron, every 10 minutes: one job per in-scope IMAP mailbox, for its Sent folder."""
	if not installed():
		return
	accounts = frappe.get_all("Email Account", filters={"name": ["in", team.in_scope_accounts() or [""]],
		"enable_incoming": 1, "awaiting_password": 0, "use_imap": 1}, pluck="name")
	for account in accounts:
		enqueue("ffl_core.crm.mail.check_sent_folder", "long", job_id=f"{SENT_JOB}:{account}", deduplicate=True,
			account=account)


def check_sent_folder(account: str) -> None:
	"""One mailbox's Sent folder, from where the last run stopped (:func:`_read_folder`); the first time
	from :data:`SENT_FIRST_DAYS` back. A server that flags no folder ``\\Sent`` is logged once."""
	email_account = frappe.get_doc("Email Account", account)
	server = _connect(email_account, "Sent")
	if not server:
		return
	try:
		folder = _sent_folder(server)
		if not folder:
			if frappe.db.get_global(SENT_PLACE + account) != NO_SENT_FOLDER:
				frappe.log_error(title=f"[{TITLE}] No Sent folder found in {account}",
					message="The mail server flags no folder \\Sent (RFC 6154), so mail sent from this mailbox outside CRM is not filed.")
				frappe.db.set_global(SENT_PLACE + account, NO_SENT_FOLDER)
				commit()
			return
		if not _read_folder(server, email_account, folder, SENT_PLACE, SENT_BATCH, _file_sent_mail, "Sent",
				start=_sent_start):
			frappe.log_error(title=f"[{TITLE}] Sent folder not opened in {account}: {folder}")
	finally:
		server.logout()


_LIST_LINE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)$', re.I)


def _sent_folder(server) -> str | None:
	"""The folder the server flags ``\\Sent`` in its LIST answer (RFC 6154 special use).
	lazy: a name sent as an IMAP literal ({n}) is not read, and a server that names special use only
	under LIST (SPECIAL-USE) is not asked that way; upgrade path: a Sent folder setting per account."""
	status, lines = server.imap.list()
	if status != "OK":
		return None
	for line in lines or []:
		if not isinstance(line, bytes):
			continue
		found = _LIST_LINE.match(line.decode("utf-8", "replace").strip())
		if found and "\\sent" in found["flags"].lower().split():
			name = found["name"].strip()
			if name.startswith('"') and name.endswith('"'):
				name = re.sub(r'\\(.)', r"\1", name[1:-1])
			return name
	return None


def _sent_start(server, uidnext: int) -> int:
	"""A Sent folder read for the first time starts at its mail of the last :data:`SENT_FIRST_DAYS` days."""
	day = getdate(add_days(nowdate(), -SENT_FIRST_DAYS))
	since = f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year}"
	_status, found = server.imap.uid("search", None, f"SINCE {since}")
	uids = [int(uid) for uid in (found[0] or b"").split()] if found else []
	return min(uids) - 1 if uids else max(uidnext - 1, 0)


def _file_sent_mail(raw: bytes, email_account) -> bool:
	"""One mail from a Sent folder (module doc, "Sent folder"): whether it is finished with."""
	message = InboundMail(raw, email_account)
	if _machine_written(message.mail):
		return True   # an autoreply or a list mailing: nothing of it is stored, a thread reply included
	if message.mail.get("X-Frappe-Site") is not None:
		return True   # Frappe's mark on every mail it builds: a receipt, a notice, or a reply from CRM, which is in
	# lazy: a mail with no Message-ID cannot be told from one already in, so it is left out; upgrade
	# path: match on sender, recipients and date.
	if not message.message_id or frappe.db.exists("Communication", {"message_id": message.message_id}):
		return True
	frappe.db.savepoint("ffl_crm_sent")
	try:
		place = _sent_place(message, email_account)
		if place:
			_insert_sent(message, email_account, place)
	except frappe.QueryDeadlockError:
		frappe.db.rollback()   # the transaction is gone: not finished, the next run tries it again
		return False
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_sent")
		raise
	return True


_BULK_PRECEDENCE = frozenset({"bulk", "list", "junk", "auto_reply"})


def _machine_written(headers) -> bool:
	"""A mail its headers mark automated (Auto-Submitted other than "no", RFC 3834; also as X-Auto-Submitted,
	which is how Frappe writes the header of the mail it queues) or bulk (Precedence
	bulk / list / junk / auto_reply, or a mailing list's List-Id / List-Unsubscribe)."""
	for name in ("Auto-Submitted", "X-Auto-Submitted"):
		auto = headers.get(name)
		if auto is not None and auto.strip().lower().split(";", 1)[0].strip() != "no":
			return True
	if (headers.get("Precedence") or "").strip().lower() in _BULK_PRECEDENCE:
		return True
	return headers.get("List-Id") is not None or headers.get("List-Unsubscribe") is not None


def _message_ids(value: str | None) -> list[str]:
	return re.findall(r"<([^<>\s]+)>", value or "")


def _store_address(address: str) -> bool:
	"""One of the store's own addresses: a team address, an Email Account, or a domain of ours."""
	return _in(address.rsplit("@", 1)[-1], domain_lines(frappe.get_cached_doc(SETTINGS).own_domains)) \
		or any(r.address == address for r in team.rows()) \
		or bool(frappe.db.exists("Email Account", {"email_id": address}))


def _sent_place(message, email_account) -> dict | None:
	"""Where a sent mail is filed: {doctype, name, in_reply_to, owner, team}, or None (skipped)."""
	account = email_account.name
	collector = account in team.collectors()
	place = {"owner": None if collector else _mailbox_user(account), "team": collector, "in_reply_to": None}
	ids = _message_ids(message.mail.get("In-Reply-To")) + _message_ids(message.mail.get("References"))
	if ids:
		found = frappe.get_all("Communication", filters={"message_id": ["in", ids],
			"reference_doctype": ["in", list(OWNER_FIELD)]}, fields=["name", "reference_doctype", "reference_name"],
			order_by="creation desc", limit=1)
		if found:
			return {**place, "doctype": found[0].reference_doctype, "name": found[0].reference_name,
				"in_reply_to": found[0].name}
	to = []
	for part in split_emails(message.decode_email(message.mail.get("To")) or ""):
		name, address = parse_addr(part)
		address = (address or "").strip().lower()
		if "@" in address and not _store_address(address) and address not in [a for a, _n in to]:
			to.append((address, name))
	for address, _name in to:
		lead = frappe.db.get_value(LEAD, {"email": address}, "name")
		contact = _customer_contact(address) or lead and _past_deal_contact(lead)
		if contact:
			# No owner here: CRM would assign it as the system and notify the user. A staff mailbox's
			# user takes an owner-less deal quietly (claim_on_reply), as for a reply from CRM.
			return {**place, "doctype": DEAL, "name": open_deal_for(contact)}
		if lead:
			return {**place, "doctype": LEAD, "name": lead}
	if not to or not collector or _unwanted_category(to[0][0]):
		return None   # a staff member's mail to someone new is private: nothing of it is stored
	address, name = to[0]
	category = _rule_category(address.rsplit("@", 1)[-1])
	return {**place, "doctype": LEAD, "name": _new_lead(address, name if name != address else None, category)}


def _insert_sent(message, email_account, place: dict) -> str:
	"""The sent mail as a Sent Communication on the place's record: sender, recipients, date, subject,
	body and attachments as the mail has them, the body tidied as a received mail's is. Inserted, never
	sent: Frappe mails a Communication only from ``make()``."""
	data = message.as_dict()
	name, address = parse_addr(message.decode_email(message.mail.get("From")) or email_account.email_id)
	address = (address or email_account.email_id or "").strip().lower()
	data.update({"doctype": "Communication", "communication_type": "Communication", "sent_or_received": "Sent",
		"sender": address, "sender_full_name": name if name and name != address else None, "seen": 1, "uid": -1,
		"delivery_status": "Sent", "subject": one_line(data.get("subject")), "in_reply_to": place["in_reply_to"],
		"reference_doctype": place["doctype"], "reference_name": place["name"],
		"content": mail_body_html(sanitize_html(message.replace_inline_images([]) or ""))})
	doc = frappe.get_doc(data)
	doc.flags[SENT_BY_FLAG] = place["owner"] or ""
	doc.flags.skip_add_signature = True
	doc.insert(ignore_permissions=True)   # the system's own mail record, as a pulled mail is inserted
	files = message.save_attachments_in_doc(doc)
	if files:
		doc.db_set("content", mail_body_html(sanitize_html(message.replace_inline_images(files) or "")),
			update_modified=False)
	if place["team"]:
		_share_team_mail(place["doctype"], place["name"])
	return doc.name


def _assign_quietly(doctype: str, name: str, user: str) -> None:
	"""A CRM assignment of *user* to the record, made as *user*: Frappe's assignment notice and CRM's
	both skip a self-assignment, so nobody is notified or emailed."""
	from frappe.desk.form.assign_to import _add as assign

	with acting_as(user):
		assign({"assign_to": [user], "doctype": doctype, "name": name, "assigned_by": user}, ignore_permissions=True)


def share_with_team(doctype: str, name: str) -> list[str]:
	"""Team mail on a CRM Lead / Deal: every staff user (Sales User / Sales Manager) can read it.

	Frappe CRM lets a Sales User read a lead or deal they own or hold a ToDo on that is not Cancelled
	(``crm.permissions.org_hierarchy``). Each staff user gets one *Closed* ToDo on the record, written
	as a row (no hooks): an Open one would also make Frappe email every later inbound mail on the
	record to them (``Communication.mail_cc`` copies open assignees), list them as assignees, post an
	"assigned" line per person on the timeline, notify them, and make the last one the owner (CRM's
	ToDo hook). The owner and the record's own assignment stay as they were. Returns the users added.

	lazy: re-checked on every team mail, so a user hired later gets an existing team lead on its next
	team mail, not before; upgrade path: a backfill over open team leads on User insert."""
	have = set(frappe.get_all("ToDo", filters={"reference_type": doctype, "reference_name": name,
		"status": ["!=", "Cancelled"]}, pluck="allocated_to"))
	missing = [u for u in team.staff_users() if u not in have]
	for user in missing:
		frappe.get_doc({"doctype": "ToDo", "status": "Closed", "allocated_to": user, "assigned_by": "Administrator",
			"reference_type": doctype, "reference_name": name, "date": nowdate(),
			"description": SHARED_NOTE}).db_insert()
	return missing


def share_converted_deal(doc, method=None):
	"""CRM Deal after_insert: a deal made from a lead the team shares is shared too. CRM's conversion
	copies only the lead's open assignees, and moves the lead's mail onto the deal. Never fails the
	conversion: a failure is rolled back and logged."""
	if not doc.get("lead") or not installed():
		return
	if not frappe.db.exists("ToDo", {"reference_type": LEAD, "reference_name": doc.lead, "status": "Closed",
			"description": SHARED_NOTE}):
		return
	frappe.db.savepoint("ffl_crm_share")
	try:
		share_with_team("CRM Deal", doc.name)
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_share")
		frappe.log_error(title=f"[{TITLE}] Converted deal not shared: {doc.name}", message=frappe.get_traceback())


def _crm_staff(user: str | None) -> bool:
	if not user or user in ("Administrator", "Guest") or not frappe.db.get_value("User", user, "enabled"):
		return False
	return bool(set(frappe.get_roles(user)) & set(team.STAFF_ROLES))


def claim_on_reply(doc, method=None):
	"""Communication after_insert: the first mail sent on an owner-less CRM Lead / Deal makes its sender
	the owner. Never fails the send: a failure is rolled back and logged."""
	if not installed() or doc.get("communication_type") != "Communication" \
			or doc.get("sent_or_received") != "Sent" or doc.get("communication_medium") != "Email":
		return
	doctype, name = doc.get("reference_doctype"), doc.get("reference_name")
	if doctype not in OWNER_FIELD or not name or not _crm_staff(doc.owner):
		return
	_claim(doctype, name, doc.owner)
	if doctype == LEAD:
		_claim(*_lead_or_its_deal(name), doc.owner)   # converted: the conversation is the deal


def _claim(doctype: str, name: str, user: str) -> None:
	field = OWNER_FIELD[doctype]
	if frappe.db.get_value(doctype, name, field):
		return
	frappe.db.savepoint(_SAVEPOINT)
	try:
		if not frappe.db.exists("ToDo", {"reference_type": doctype, "reference_name": name,
				"allocated_to": user, "status": "Open"}):
			# CRM's ToDo after_insert makes the assignee the owner, as when a manager assigns in CRM.
			_assign_quietly(doctype, name, user)
		if not frappe.db.get_value(doctype, name, field):
			frappe.db.set_value(doctype, name, field, user, update_modified=False)
	except Exception:
		frappe.db.rollback(save_point=_SAVEPOINT)
		frappe.log_error(title=f"[{TITLE}] Owner not set from a reply: {doctype} {name}", message=frappe.get_traceback())


def pull_team_mailboxes():
	"""Cron, every minute: queue a pull of each team mailbox (collector), the way Frappe's own
	``pull()`` does for every Email Account every 10 minutes. The same job name keeps a pull still
	queued or running from being queued twice; an account that failed to connect is left to Frappe's pull."""
	if not installed():
		return
	names = team.collectors()
	if not names:
		return
	accounts = frappe.get_all("Email Account", filters={"name": ["in", sorted(names)], "enable_incoming": 1,
		"awaiting_password": 0}, fields=["name", "auth_method", "backend_app_flow", "connected_app", "connected_user"])
	if not accounts:
		return
	queued = get_jobs(site=frappe.local.site, key="job_name")[frappe.local.site]
	for account in accounts:
		if account.auth_method == "OAuth" and not account.backend_app_flow \
				and not has_token(account.connected_app, account.connected_user):
			continue   # nothing to sign in with yet, as in Frappe's pull()
		job_name = f"pull_from_email_account|{account.name}"
		if job_name in queued:
			continue
		# Frappe disables an account after 5 failed connects within 2 hours (cleared by a good connect):
		# every minute that is minutes of outage, so a failing account is left to Frappe's 10-minute pull.
		if frappe.get_doc("Email Account", account.name).get_failed_attempts_count():
			continue
		enqueue(pull_from_email_account, "short", event="all", job_name=job_name, email_account=account.name)


def send_crm_mail_now(doc, method=None):
	"""Email Queue after_insert: mail sent on a CRM Lead or Deal is sent by a short job queued when the
	request commits, once Desk's Undo has passed (:data:`UNDO_SECONDS`), not at Frappe's next flush (every few minutes). Scheduled mail (``send_after``)
	and every other mail keep Frappe's batching. Never fails the send: if the job cannot be queued,
	the row stays Not Sent and the flush sends it."""
	try:
		if not installed() or not doc.get("communication") or doc.get("send_after"):
			return
		comm = frappe.db.get_value("Communication", doc.communication, ["sent_or_received", "reference_doctype"], as_dict=True)
		if not comm or comm.sent_or_received != "Sent" or comm.reference_doctype not in OWNER_FIELD:
			return
		# By name: a function is pickled as its module, which the worker would import before it has a site, and Frappe's
		# connected_app (imported here) reads the site's config as it loads. The job then fails before it starts.
		enqueue("ffl_core.crm.mail.send_queued_crm_mail", "short", enqueue_after_commit=True, job_id=f"send_crm_mail|{doc.name}",
			deduplicate=True, name=doc.name)
	except frappe.QueryDeadlockError:
		raise   # the database dropped the save too
	except Exception:
		frappe.log_error(title=f"[{TITLE}] CRM mail not queued for sending: {doc.get('name')}", message=frappe.get_traceback())


UNDO_SECONDS = 10   # frappe.core.doctype.communication.email.undo_email_send; Frappe's flush leaves a mail as long


def send_queued_crm_mail(name: str) -> None:
	"""The job of :func:`send_crm_mail_now`: sends the Email Queue row as Frappe's flush does (the row
	locked, then ``send()``, which keeps the status and the retries). A row that is gone, already sent,
	being sent by the flush, or scheduled for later is left alone.

	lazy: holds its worker for the undo window, fine for a store's few replies an hour; upgrade path: a delayed
	job, once the stores run an RQ scheduler."""
	created = frappe.db.get_value("Email Queue", name, "creation")
	if not created:
		return
	wait = UNDO_SECONDS - time_diff_in_seconds(now_datetime(), created)
	if wait > 0:
		time.sleep(min(wait, UNDO_SECONDS))
	# A locking read: the job's snapshot is older than an undo made while it waited.
	if not frappe.db.get_value("Email Queue", name, "name", for_update=True):
		return
	queue = frappe.get_doc("Email Queue", name, for_update=True)   # a flush racing this waits, then sees "Sending"
	if queue.send_after and get_datetime(queue.send_after) > now_datetime():
		return
	queue.send()
