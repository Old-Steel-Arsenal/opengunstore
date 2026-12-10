"""Unsubscribing from marketing mail: the link, and what ``/unsubscribe`` does with it (``www/unsubscribe``).

* ``GET /unsubscribe?t=<token>`` shows the store's name and an Unsubscribe button and changes nothing
  (mail scanners fetch every link in a message);
* ``&c=<campaign>`` says which mail the link was in. It is kept on the ``Unsubscribed`` event when that
  campaign was sent to the address, and ignored otherwise; a link without it (every mail sent before
  links carried it) works the same;
* ``POST`` to the same address unsubscribes: the page's button (with an optional reason), and the
  one-click unsubscribe mailbox providers send for ``List-Unsubscribe-Post`` (no page, no cookie, no
  CSRF token: a Guest request);
* ``?legacy=<hash>`` finds the contact by the previous mail plugin's hashes (``legacy_hash`` /
  ``legacy_hash_2``) instead of a token, for links in mail sent before the switch;
* a ``legacy`` hash that is on no contact (the previous plugin replaced its hashes over time, and made
  new ones after the last import) asks for the email address instead, and a ``POST`` with ``email``
  unsubscribes that address.

Every unsubscribe goes through :func:`ffl_core.marketing.contacts.set_status`. A validly signed token
for an address with no contact gets the same page and the same "done" as one that has a contact, and
so does a typed address: the page never says whether an address is on file. A typed address that is
not on file changes nothing and is not put on file: nothing stands behind it but someone's typing, so it
makes no record. Typed addresses are also counted for the whole site (:data:`SITE_EMAIL_LIMIT` an hour),
whatever addresses they come from.
"""
from __future__ import annotations

import re
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from ffl_core.marketing import CONTACT, EVENT, site_url
from ffl_core.marketing.contacts import UNSUBSCRIBED, event_detail, normalize_email, plain_text, retried, set_status
from ffl_core.marketing.signing import contact_token, email_of
from ffl_core.marketing.track import CAMPAIGN_CAP

PATH = "/unsubscribe"
ONE_CLICK = "One-Click"   # the body a provider posts: List-Unsubscribe=One-Click (RFC 8058)
# Optional reasons on the page; the key is what the form posts.
REASONS = {
	"too_many": "Too many emails",
	"not_relevant": "Not relevant to me",
	"never_signed_up": "I never signed up",
	"other": "Other",
}
_LEGACY = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
# Per IP address and hour, for requests that carry no valid token (a link that is not valid, an old
# ``legacy`` hash): those are the ones that guess. A validly signed token is never limited, GET or POST:
# one-click posts come from a mailbox provider's servers (few addresses, many readers) and a limit there
# would silently keep real people on the list.
LIMIT = 300
# Per IP address and hour, for a POST that names its address in ``email``: no link stands behind it, so
# anyone can type anyone's address.
EMAIL_LIMIT = 30
# The same, for the whole site and hour: many addresses typing at once are still one site's list.
SITE_EMAIL_LIMIT = 300
SITE_EMAIL_WINDOW = 3600



def url(email: str, campaign: str | None = None) -> str:
	"""The unsubscribe link (and ``List-Unsubscribe`` target) for *email*, in a mail of *campaign*."""
	return site_url(PATH) + "?" + urlencode({"t": contact_token(email), **({"c": campaign} if campaign else {})})


def page(form: dict, method: str) -> dict:
	"""What ``/unsubscribe`` shows for a request, after doing what a POST asks. A request without a validly
	signed token is rate-limited per IP address (:data:`LIMIT` an hour); one with is not.

	Returns ``{"state": "invalid"}`` for a link that is not one; ``{"state": "ask", "t", "c", "legacy",
	"reasons"}`` for a GET; ``{"state": "done"}`` after a POST; ``{"state": "lookup", "legacy"}`` for an
	old link whose hash is on no contact, until a POST names an address (:data:`EMAIL_LIMIT` an hour
	per IP address, :data:`SITE_EMAIL_LIMIT` an hour for the site).

	An unsubscribe that meets a mail being queued or sent to the same contact is done again from the
	start (``contacts.retried``) rather than answered with an error."""
	form, method = dict(form or {}), (method or "GET").upper()
	if email_of(form.get("t")):
		return retried(_page, form, method)
	return _unsigned(form, method)


@rate_limit(limit=LIMIT, seconds=3600)
def _unsigned(form: dict, method: str) -> dict:
	return retried(_page, form, method)


def _page(form: dict, method: str) -> dict:
	token = form.get("t") or ""
	legacy = "" if token else (form.get("legacy") or "")
	email = _resolve(token, legacy)
	if not email:
		if not _is_legacy(legacy):
			return {"state": "invalid"}
		if method != "POST" or not form.get("email"):
			return {"state": "lookup", "legacy": legacy}
		return _by_email(form.get("email"), legacy)
	campaign = form.get("c") if token and isinstance(form.get("c"), str) else ""
	if method != "POST":
		return {"state": "ask", "t": token, "c": campaign, "legacy": legacy, "reasons": REASONS}
	one_click = form.get("List-Unsubscribe") == ONE_CLICK
	unsubscribe(email, reason=None if one_click else form.get("reason"),
		via="one_click" if one_click else ("legacy_link" if legacy else "page"), campaign=campaign)
	return {"state": "done"}


@rate_limit(limit=EMAIL_LIMIT, seconds=3600)
def _by_email(email, legacy: str) -> dict:
	"""Unsubscribe the address typed on an old link's page. "done" whether or not it had a contact; back
	to the form for text that is not an address. An address with no contact stays without one."""
	address = normalize_email(email)
	if not address:
		return {"state": "lookup", "legacy": legacy}
	_count_site_wide()
	unsubscribe(address, via="legacy_email")
	return {"state": "done"}


def site_email_counter() -> bytes:
	"""The cache key of this site's count of typed-address unsubscribes."""
	return frappe.cache.make_key("mkt:unsubscribe-by-email")


def _count_site_wide() -> None:
	"""Count one typed-address unsubscribe for the whole site; refused (HTTP 429) past
	:data:`SITE_EMAIL_LIMIT` in :data:`SITE_EMAIL_WINDOW` seconds. A counter of the moment, like the
	rate limiter's own: nothing is lost when the cache is cleared."""
	key = site_email_counter()
	frappe.cache.set(key, 0, ex=SITE_EMAIL_WINDOW, nx=True)   # nosemgrep: frappe-cache-breaks-multitenancy
	if frappe.cache.incrby(key, 1) > SITE_EMAIL_LIMIT:
		frappe.throw(_("Too many requests. Please try again later."), frappe.RateLimitExceededError)


def _is_legacy(legacy) -> bool:
	return isinstance(legacy, str) and bool(_LEGACY.match(legacy))


def _resolve(token, legacy) -> str | None:
	"""The address a link stands for, or None for a link that is not one. A signed token stands for
	its address whether or not it has a contact; a legacy hash only for a contact that has it."""
	if token:
		return email_of(token)
	if _is_legacy(legacy):
		return (frappe.db.get_value(CONTACT, {"legacy_hash": legacy}, "name")
			or frappe.db.get_value(CONTACT, {"legacy_hash_2": legacy}, "name"))
	return None


def unsubscribe(email: str | None, *, reason: str | None = None, via: str = "page", campaign: str | None = None) -> bool:
	"""Unsubscribe *email*'s contact (no-op without one); True when its status changed. *reason* is a
	key of :data:`REASONS` (anything else is dropped); *via* is how: ``page``, ``one_click``,
	``legacy_link``, ``legacy_email``. *campaign* is the mail the link was in, as the link says it: it
	goes on the event (with that mail's name) only when that campaign was sent to this address."""
	if not email or not frappe.db.exists(CONTACT, email):
		return False
	reason = reason if reason in REASONS else None
	label = REASONS[reason] if reason else ("One-click unsubscribe" if via == "one_click" else "Unsubscribe link")
	sent = _sent(email, campaign)
	return set_status(email, UNSUBSCRIBED, reason=label, mail=sent.mail if sent else None,
		campaign=sent.campaign if sent else None,
		detail=event_detail(via=via, reason=reason, ip=getattr(frappe.local, "request_ip", None)))


def _sent(email: str, campaign) -> dict | None:
	"""The ``Sent`` event of *campaign* to *email*, or None: a link's ``c`` is not signed, so it counts
	only for a mail that was sent."""
	campaign = plain_text(campaign, CAMPAIGN_CAP) if isinstance(campaign, str) else ""
	if not campaign:
		return None
	return frappe.db.get_value(EVENT, {"dedupe_key": f"sent:{campaign}:{email}"}, ["mail", "campaign"], as_dict=True)


def store_name() -> str:
	from ffl_core.store_identity import company_brand
	from ffl_core.utils import default_company

	try:
		return company_brand(default_company()).get("name") or ""
	except frappe.ValidationError:   # a site without a Company
		return ""


def invalid_message() -> str:
	return _("This unsubscribe link is not valid. If you copied it, check that you copied all of it.")
