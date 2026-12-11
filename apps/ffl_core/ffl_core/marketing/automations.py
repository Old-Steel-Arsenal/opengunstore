"""Automatic emails: mail the POS sends by itself when something happens (an order completed a week ago,
a product someone waits for is back), one registered :class:`Automation` per kind of mail.

Adding one is two steps:

1. **register** it, at import time of its own module (:func:`register`): a key, the name staff see, the
   Marketing Template it is written in (with the factory content that template starts from) and its
   category (``mailer.MARKETING`` reaches only ``Subscribed`` contacts; ``mailer.SERVICE`` also
   ``Not Subscribed`` ones). Then add the module to :data:`MODULES`, so the registry, the settings page
   and the template seeding all see it;
2. **trigger** it: find who is due and call :func:`deliver` once per recipient, with a dedupe key that
   names the thing being answered (``review:<order>``, ``bis:<request>``). Everything else is here:

* the mode, per automation, in Marketing Settings › Automatic emails (:func:`mode`): ``Off`` (also when
  the automation has no row, and while marketing is switched off), ``Dry run`` or ``Live``. Every new
  automation is Off until someone turns it on;
* **Off**: :func:`deliver` does nothing at all;
* **Dry run**: nothing is queued. A ``Would send`` event is logged for a recipient the mail would reach
  (same status rules as the mailer), keyed ``dry:sent:<key>:<email>``: the ``dry:`` keys never take a
  live key, so turning the automation Live later still sends, exactly once;
* **Live**: :func:`ffl_core.marketing.mailer.send` with the dedupe key as the campaign: at most one mail
  per key and address, ever, whatever calls it again. Held (nothing written, the trigger asks again
  later) while campaign mail could not go out either (``campaigns.cannot_send``: the sending account,
  the store's address, bounces and complaints not connected).

Each automation row also keeps ``since``: when its mode last changed. A trigger that answers something
that happened in the past (an order completed a week ago) must not answer what came due before the
automation was in its current mode (:func:`since`), so switching on never mails a backlog.

:func:`summary` is what the settings page shows: each automation, its mode and template, and the last
seven days' ``sent`` / ``would_send``.
"""
from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

import frappe
from frappe import _
from frappe.query_builder.functions import Count
from frappe.utils import get_datetime, now_datetime

from ffl_core.marketing import CONTACT, EVENT, SETTINGS, contacts, enabled, mailer, templating
from ffl_core.marketing.contacts import CLICKED, OPENED, SENT, normalize_email
from ffl_core.utils import commit

ROW = "Marketing Automation"
OFF, DRY_RUN, LIVE = "Off", "Dry run", "Live"
MODES = (OFF, DRY_RUN, LIVE)
WOULD_SEND = "Would send"   # the Marketing Event kind a dry run logs
DRY = "dry:"
WINDOW_DAYS = 7   # the settings page's "Last 7 days"
UTM_SOURCE, UTM_MEDIUM = "automation", "email"
MAX_ERRORS = 3   # failures in a row that end a trigger's run (:func:`run`)
_SAVEPOINT = "mkt_automation"
# The modules that register an automation: imported by :func:`registry`, so every caller sees all of them.
MODULES = ("ffl_core.marketing.reviews", "ffl_core.marketing.back_in_stock", "ffl_core.marketing.welcome",
	"ffl_core.marketing.signup_reminder", "ffl_core.marketing.arrivals_campaign")

# What deliver() did.
NOT_ON = "off"            # Off, or marketing switched off
HELD = "held"             # Live, but mail cannot go out right now; nothing written
WOULD = "would_send"      # Dry run: a Would send event
DRY_ALREADY = "dry_already"   # Dry run: already logged for this key and address
UNREACHABLE = "unreachable"   # Dry run: the contact's status keeps this mail from them
QUEUED = "queued"         # Live: queued
NOT_QUEUED = "not_queued"  # Live: the mailer did not queue it (status, sent before, dropped by the queue)


@dataclass(frozen=True)
class Automation:
	"""One automatic email.

	Attributes:
	    key: Stable slug (``review-invite``): the settings row's key, the events' ``mail``, the links' ``utm_campaign``.
	    label: What staff see (``Review invite``).
	    template: The Marketing Template it is sent from; seeded with *default* when missing.
	    category: ``mailer.MARKETING`` or ``mailer.SERVICE``.
	    default: The template's factory subject, preview line and body (None for a custom email, whose
	        template staff picked).
	    sample: The template's sample values: every variable its trigger passes, with an example value.
	    custom: Added by staff (``marketing.custom_emails``), not shipped with the code.
	"""

	key: str
	label: str
	template: str
	category: str
	default: templating.Stored | None = None
	sample: dict = field(default_factory=dict)
	custom: bool = False


_REGISTRY: dict[str, Automation] = {}


def register(automation: Automation) -> Automation:
	"""Add *automation* to the registry (at import time of the module that triggers it); returns it."""
	if automation.category not in mailer.REACHES:
		raise ValueError(f"unknown mail category {automation.category!r}")
	_REGISTRY[automation.key] = automation
	return automation


def registry() -> dict[str, Automation]:
	"""Every registered automation by key, in :data:`MODULES` order, then the custom ones staff added
	(``marketing.custom_emails``), oldest first."""
	from ffl_core.marketing import custom_emails

	for module in MODULES:
		importlib.import_module(module)
	return {**_REGISTRY, **custom_emails.automations_on_file()}


def get(key: str) -> Automation:
	automation = registry().get(key)
	if not automation:
		frappe.throw(_("No automatic email {0}.").format(frappe.utils.escape_html(str(key))))
	return automation


def _row(key: str) -> dict | None:
	rows = frappe.get_all(ROW, filters={"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "automations",
		"key": key}, fields=["mode", "since"], order_by="idx asc", limit=1)
	return rows[0] if rows else None


def mode(key: str) -> str:
	"""*key*'s mode as set in Marketing Settings: ``Off`` when it has no row, an unknown value, or no
	``since`` (a row never set through the settings form's save, which stamps it)."""
	row = _row(key)
	return row.mode if row and row.since and row.mode in MODES else OFF


def since(key: str):
	"""When *key*'s mode last changed (None when it never had a row, or the row predates the stamp)."""
	row = _row(key)
	return get_datetime(row.since) if row and row.since else None


def active_mode(key: str) -> str:
	""":func:`mode`, but ``Off`` while marketing is switched off: what a trigger acts on."""
	return mode(key) if enabled() else OFF


def deliver(key: str, contact, dedupe: str, variables: dict | None = None) -> str:
	"""Send (or, in a dry run, record) automation *key*'s mail to *contact*, once per *dedupe* and address.

	Args:
	    key: A registered automation.
	    contact: A Marketing Contact or its email (it must exist).
	    dedupe: What this mail answers, e.g. ``review:1234``; the live mail's campaign key (at most 80
	        characters, one line), so ``sent:<dedupe>:<email>`` can be claimed once.
	    variables: The template's values (``templating.variables`` rules).

	Returns one of :data:`NOT_ON`, :data:`HELD`, :data:`WOULD`, :data:`DRY_ALREADY`, :data:`UNREACHABLE`,
	:data:`QUEUED`, :data:`NOT_QUEUED`.

	Live may raise what ``mailer.send`` raises (a template that does not render with *variables*, the
	database refusing a locked read with ``frappe.QueryDeadlockError``): the trigger keeps one
	recipient's failure from the others.
	"""
	automation = get(key)
	current = active_mode(key)
	if current == OFF:
		return NOT_ON
	email = normalize_email(contact if isinstance(contact, str) else contact.name)
	values = templating.variables(variables)
	if current == DRY_RUN:
		status = frappe.db.get_value(CONTACT, email, "status") if email else None
		if status is None:
			frappe.throw(_("No marketing contact {0}").format(frappe.utils.escape_html(str(contact))), frappe.DoesNotExistError)
		if status not in mailer.REACHES[automation.category]:
			return UNREACHABLE
		logged = contacts.log_event(email, WOULD_SEND, mail=key, campaign=f"{DRY}{dedupe}",
			dedupe_key=f"{DRY}sent:{dedupe}:{email}", detail=contacts.event_detail(category=automation.category))
		return WOULD if logged else DRY_ALREADY
	from ffl_core.marketing.campaigns import cannot_send

	if cannot_send():
		return HELD
	queued = mailer.send(email, key, None, templating.stored(automation.template), values,
		category=automation.category, campaign=dedupe,
		utm={"utm_source": UTM_SOURCE, "utm_medium": UTM_MEDIUM, "utm_campaign": key})
	return QUEUED if queued else NOT_QUEUED


def run(names: list, fn: Callable[[object], str], *, title: str) -> dict:
	"""A trigger's loop: ``fn(name)`` for each of *names*, each in its own transaction, so one
	recipient's failure never costs the others their mail. Returns ``{outcome: count}`` (``retry``,
	``error`` included).

	* ``frappe.QueryDeadlockError`` (a contact or a row changed under it; MariaDB has rolled the
	  transaction back, ``contacts.retried``): rolled back, left for the next run;
	* any other exception: that one rolled back to its savepoint and logged under *title* with its
	  *name* (never an address); :data:`MAX_ERRORS` of them in a row end the run (one cause, such as a
	  template that no longer renders, would otherwise log once per recipient).
	"""
	counts: dict[str, int] = {}
	errors = 0
	for name in names:
		frappe.db.savepoint(_SAVEPOINT)
		try:
			outcome = fn(name)
		except frappe.QueryDeadlockError:
			frappe.db.rollback()
			outcome = "retry"
		except Exception:
			frappe.db.rollback(save_point=_SAVEPOINT)
			frappe.log_error(title=title, message=f"{name}\n{frappe.get_traceback()}")
			outcome = "error"
		else:
			commit()
		counts[outcome] = counts.get(outcome, 0) + 1
		errors = errors + 1 if outcome == "error" else 0
		if errors >= MAX_ERRORS:
			break
	return counts


def done(dedupe: str, *, dry: bool) -> bool:
	"""True when anything was logged for *dedupe* in that mode (sent, skipped, would send): a trigger
	can leave it out of its next look."""
	return bool(frappe.db.exists(EVENT, {"campaign": f"{DRY}{dedupe}" if dry else dedupe}))


def summary() -> list[dict]:
	"""What the settings page shows, one entry per registered automation:
	``{key, label, template, mode, custom, sent, would_send, opened, clicked, orders, revenue}``; the counts
	are of what happened in the last :data:`WINDOW_DAYS` days (``sent``: mails queued and not taken back;
	``opened`` / ``clicked``: mails opened / with a link clicked; ``orders`` / ``revenue``: purchases
	credited to it, ``marketing.attribution``)."""
	from ffl_core.marketing.campaigns import purchases

	start = now_datetime() - timedelta(days=WINDOW_DAYS)
	event = frappe.qb.DocType(EVENT)
	out = []
	for key, automation in registry().items():
		counts = dict((frappe.qb.from_(event).select(event.kind, Count("*"))
			.where((event.mail == key) & event.kind.isin((SENT, WOULD_SEND, OPENED)) & (event.occurred_at >= start))
			.groupby(event.kind)).run())
		clicked = (frappe.qb.from_(event).select(event.campaign, event.contact).distinct()
			.where((event.mail == key) & (event.kind == CLICKED) & (event.occurred_at >= start))).run()
		out.append({"key": key, "label": automation.label, "template": automation.template, "mode": mode(key),
			"custom": automation.custom, "sent": counts.get(SENT, 0), "would_send": counts.get(WOULD_SEND, 0),
			"opened": counts.get(OPENED, 0), "clicked": len(clicked),
			**purchases({"mail": key, "occurred_at": (">=", start)})})
	return out


def stamp_modes(doc) -> None:
	"""Marketing Settings validate: refuse a repeated automation, and one this version does not know unless
	it is Off; drop the row of a custom email that was deleted; stamp ``since`` on every row whose mode
	changed (or that is new), and keep the stored one on the others (a form opened before a custom email's
	edit restarted it must not put the old one back)."""
	from ffl_core.marketing.custom_emails import PREFIX

	known = registry()
	before = {row.name: row for row in frappe.get_all(ROW, filters={"parent": SETTINGS, "parenttype": SETTINGS},
		fields=["name", "mode", "since"])}
	seen = set()
	now = now_datetime()
	kept = []
	for row in doc.get("automations") or []:
		if row.mode not in MODES:
			row.mode = OFF
		if row.key not in known:
			if str(row.key).startswith(PREFIX):   # a custom email deleted since the form was opened
				continue
			if row.mode != OFF:   # a row for an email this version does not send may stay, Off
				frappe.throw(_("No automatic email {0}.").format(frappe.utils.escape_html(str(row.key))))
			kept.append(row)
			continue
		if row.key in seen:
			frappe.throw(_("{0} is listed twice.").format(known[row.key].label))
		seen.add(row.key)
		stored = before.get(row.name)
		row.since = stored.since if stored and stored.mode == row.mode else now
		kept.append(row)
	doc.set("automations", kept)


def seed_templates() -> list[str]:
	"""after_install / after_migrate: each registered automation's template from its factory content: made
	when there is no template of that name, and brought up to the factory content when no one has saved
	it since it was made (``modified`` still equals ``creation``; this rewrite keeps it so). One someone
	saved is never touched. Returns the names made or brought up to date."""
	from ffl_core.marketing.templating import TEMPLATE

	if not frappe.db.table_exists(TEMPLATE):
		return []
	done = []
	for automation in registry().values():
		if automation.default is None:
			continue
		factory = {"subject": automation.default.subject, "preheader": automation.default.preheader,
			"body": automation.default.body, "sample": frappe.as_json(automation.sample) if automation.sample else None}
		row = frappe.db.get_value(TEMPLATE, automation.template, ["creation", "modified", *factory], as_dict=True)
		if not row:
			frappe.get_doc({"doctype": TEMPLATE, "template_name": automation.template, **factory}).insert(
				ignore_permissions=True)
			done.append(automation.template)
		elif row.modified == row.creation and any((row[key] or None) != (value or None) for key, value in factory.items()):
			frappe.db.set_value(TEMPLATE, automation.template, factory, update_modified=False)
			done.append(automation.template)
	return done
