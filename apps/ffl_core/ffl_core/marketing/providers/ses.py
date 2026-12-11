"""Bounces, complaints and deliveries from Amazon SES, delivered by an SNS topic subscribed to :func:`notify` over HTTPS.

Every message is checked before anything is read from it:

* its ``TopicArn`` must be Marketing Settings › SNS topic ARN (403 otherwise, and while none is set);
* its signature must verify (SignatureVersion 1 = RSA SHA-1, 2 = RSA SHA-256) against the certificate
  at ``SigningCertURL``, which must be an ``https://sns.<region>.amazonaws.com/….pem`` address.

Then, by ``Type``:

* ``SubscriptionConfirmation``: the subscription is confirmed by fetching ``SubscribeURL`` (also an
  ``https://sns.<region>.amazonaws.com`` address);
* ``Notification`` carrying an SES event: a ``Permanent`` bounce moves the contact to ``Bounced``; a
  ``Transient`` or ``Undetermined`` one is only logged (a ``Bounced`` event, status unchanged); a
  complaint moves the contact to ``Complained``; a delivery is a ``Delivered`` event, only for a mail
  whose campaign tag names one sent to that address (the store's transactional mail, sent by the same
  SES identity, carries none). Other event types are ignored, and so is any address with no Marketing
  Contact.

A message is processed once: its events are keyed ``sns:<MessageId>:<email>``, and a status already
reached does not move again, so SNS retrying a delivery changes nothing.

Which campaign a bounce or complaint answers: SES event publishing hands back the message tags the mail
was sent with (``mail.tags``), and the mailer tags every mail ``campaign=<key>`` (``mailer.SES_TAGS``).
The event is filed under the campaign, among those sent to that address, whose tag it is
(:func:`_sent_mail`). A notification without the tag (SES's plain feedback notifications carry none) is
filed without a campaign.

The first verified message from the configured topic is noted in Marketing Settings
(:func:`feedback_problem` reads it): until then nothing says bounces and complaints reach this site,
and a campaign is not sent.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parseaddr
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from ffl_core.marketing import CONTACT, EVENT, SETTINGS
from ffl_core.marketing.contacts import (
	BOUNCED, COMPLAINED, DELIVERED, SENT, event_detail, log_event, normalize_email, plain_text, retried, set_status,
)
from ffl_core.utils import single_raw

SES_TAG_CAP = 256
_NOT_TAG = re.compile(r"[^A-Za-z0-9_-]")


def ses_tag(campaign: str) -> str:
	"""*campaign* as an Amazon SES message tag's value: letters, digits, ``_`` and ``-`` (anything else
	becomes ``_``), at most 256. A Marketing Campaign's key is already one; :func:`_sent_mail` finds the
	campaign a changed key stands for among the mails sent to the address."""
	return _NOT_TAG.sub("_", campaign)[:SES_TAG_CAP]


SNS_HOST = re.compile(r"^sns\.[a-z0-9-]+\.amazonaws\.com$")
# The fields signed for each message type, in the order AWS documents.
SIGNED = {
	"Notification": ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type"),
	"SubscriptionConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
	"UnsubscribeConfirmation": ("Message", "MessageId", "SubscribeURL", "Timestamp", "Token", "TopicArn", "Type"),
}
OPTIONAL = {"Subject"}
BODY_CAP = 512 * 1024   # an SNS message is at most 256 KB, plus the envelope
CERT_CACHE_SECONDS = 24 * 3600
# SNS posts from many AWS addresses; a bounce wave after a large send is many posts. Wide, per address.
LIMIT = 10000


class Refused(frappe.PermissionError):
	"""Not a message from the configured SNS topic (403)."""


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=LIMIT, seconds=3600)
def notify():
	"""Amazon SNS posts SES bounce and complaint notifications here (Guest).

	The body is the SNS message (JSON, sent as text/plain). Refused with a 403 unless it comes from the
	topic in Marketing Settings and its signature verifies. 10000 calls an hour per IP address.

	Returns:
	    {"type": the SNS message type, "processed": how many addresses changed or were logged}.
	"""
	request = frappe.request
	if request.content_length and request.content_length > BODY_CAP:
		frappe.throw(_("Message too large."), Refused)
	return retried(handle, request.get_data(cache=False, as_text=True))


def handle(body: str, *, http_get: Callable[[str], bytes] | None = None) -> dict:
	"""Check and process one SNS message (the request body). *http_get* fetches a URL's bytes; the
	default is an HTTPS GET whose certificates are cached a day. Raises ``Refused``."""
	try:
		message = json.loads(body)
	except (TypeError, ValueError):
		frappe.throw(_("Not an SNS message."), Refused)
	if not isinstance(message, dict) or not isinstance(message.get("Type"), str):
		frappe.throw(_("Not an SNS message."), Refused)
	topic = single_raw(SETTINGS, "sns_topic_arn")
	if not topic or message.get("TopicArn") != topic.strip():
		frappe.throw(_("Not the configured SNS topic."), Refused)
	verify(message, http_get or _cached_get)
	kind = message["Type"]
	if kind == "SubscriptionConfirmation":
		url = message["SubscribeURL"]
		if not is_sns_url(url):
			frappe.throw(_("Not an SNS address."), Refused)
		(http_get or _get)(url)
		_note_verified(topic.strip())
		return {"type": kind, "processed": 0}
	if kind == "Notification":
		_note_verified(topic.strip())
		return {"type": kind, "processed": _notification(message)}
	return {"type": kind, "processed": 0}


def _note_verified(topic: str) -> None:
	"""Marketing Settings remembers the topic a verified message came from (once per topic)."""
	if single_raw(SETTINGS, "sns_confirmed_topic") != topic:
		frappe.db.set_single_value(SETTINGS, {"sns_confirmed_topic": topic, "sns_confirmed_at": frappe.utils.now_datetime()})


def feedback_problem() -> str | None:
	"""Why bounces and complaints cannot be relied on to reach this site, or None when they can: an SNS
	topic is set in Marketing Settings and a verified message has arrived from that same topic (its
	subscription confirmation, or a notification)."""
	topic = (single_raw(SETTINGS, "sns_topic_arn") or "").strip()
	if not topic:
		return _("Bounces and complaints are not connected: set the SNS topic ARN in Marketing Settings.")
	if (single_raw(SETTINGS, "sns_confirmed_topic") or "") != topic:
		return _("Nothing has arrived from the SNS topic in Marketing Settings yet: subscribe the topic to this "
			"site and wait for the subscription to be confirmed.")
	return None


def is_sns_url(url, *, pem: bool = False) -> bool:
	"""An ``https://sns.<region>.amazonaws.com`` address (a ``.pem`` file when *pem*)."""
	if not isinstance(url, str):
		return False
	try:
		parts = urlsplit(url)
		port = parts.port
	except ValueError:
		return False
	return (parts.scheme == "https" and bool(SNS_HOST.match(parts.hostname or "")) and port is None
		and not parts.username and not parts.password and parts.netloc == parts.hostname
		and (not pem or (parts.path.endswith(".pem") and not parts.query)))


def string_to_sign(message: dict) -> str:
	"""What SNS signed for *message* (its type's fields, ``Key\\nValue\\n`` each). Raises ``Refused``
	for an unknown type or a missing field."""
	fields = SIGNED.get(message.get("Type"))
	if not fields:
		frappe.throw(_("Unknown SNS message type."), Refused)
	out = []
	for key in fields:
		if key not in message:
			if key in OPTIONAL:
				continue
			frappe.throw(_("Not an SNS message."), Refused)
		if not isinstance(message[key], str):
			frappe.throw(_("Not an SNS message."), Refused)
		out.append(f"{key}\n{message[key]}\n")
	return "".join(out)


def verify(message: dict, http_get: Callable[[str], bytes]) -> None:
	"""Raise ``Refused`` unless *message*'s signature verifies against its SNS signing certificate."""
	from cryptography import x509
	from cryptography.exceptions import InvalidSignature
	from cryptography.hazmat.primitives import hashes
	from cryptography.hazmat.primitives.asymmetric import padding

	digest = {"1": hashes.SHA1, "2": hashes.SHA256}.get(message.get("SignatureVersion"))
	url = message.get("SigningCertURL")
	if not digest or not is_sns_url(url, pem=True):
		frappe.throw(_("Not signed by SNS."), Refused)
	payload = string_to_sign(message)
	try:
		signature = base64.b64decode(message.get("Signature") or "", validate=True)
		cert = x509.load_pem_x509_certificate(http_get(url))
		now = datetime.now(UTC)
		if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
			raise ValueError("certificate out of date")
		cert.public_key().verify(signature, payload.encode(), padding.PKCS1v15(), digest())
	except (InvalidSignature, ValueError, TypeError, binascii.Error):
		frappe.throw(_("The SNS signature does not verify."), Refused)


def _notification(message: dict) -> int:
	try:
		event = json.loads(message["Message"])
	except ValueError:
		return 0
	if not isinstance(event, dict):
		return 0
	kind = event.get("notificationType") or event.get("eventType")
	key = f"sns:{plain_text(message['MessageId'], 100)}"
	tag = _campaign_tag(event)
	done = 0
	if kind == "Bounce":
		bounce = event.get("bounce") or {}
		permanent = bounce.get("bounceType") == "Permanent"
		for row in _rows(bounce.get("bouncedRecipients")):
			email = _known(row.get("emailAddress"))
			if not email:
				continue
			sent = _sent_mail(email, tag)
			detail = event_detail(provider="ses", bounce_type=bounce.get("bounceType"), bounce_subtype=bounce.get("bounceSubType"),
				diagnostic=row.get("diagnosticCode"), message_id=message["MessageId"])
			if permanent:
				done += set_status(email, BOUNCED, reason=_reason("Bounce", bounce.get("bounceSubType")), detail=detail,
					dedupe_key=f"{key}:{email}", **sent)
			else:   # transient / undetermined: the address may work tomorrow
				done += bool(log_event(email, BOUNCED, detail=detail, dedupe_key=f"{key}:{email}", **sent))
	elif kind == "Delivery":
		for address in _rows_of_text((event.get("delivery") or {}).get("recipients")):
			email = _known(address)
			sent = _sent_mail(email, tag) if email else {}
			if sent:
				done += bool(log_event(email, DELIVERED, dedupe_key=f"{key}:{email}",
					detail=event_detail(provider="ses", message_id=message["MessageId"]), **sent))
	elif kind == "Complaint":
		complaint = event.get("complaint") or {}
		for row in _rows(complaint.get("complainedRecipients")):
			email = _known(row.get("emailAddress"))
			if email:
				done += set_status(email, COMPLAINED, reason=_reason("Complaint", complaint.get("complaintFeedbackType")),
					detail=event_detail(provider="ses", feedback=complaint.get("complaintFeedbackType"),
						message_id=message["MessageId"]), dedupe_key=f"{key}:{email}", **_sent_mail(email, tag))
	return done


def _campaign_tag(event: dict) -> str:
	"""The ``campaign`` message tag SES hands back with an event (``mail.tags.campaign``, a list), or ""."""
	mail = event.get("mail")
	tags = mail.get("tags") if isinstance(mail, dict) else None
	values = tags.get("campaign") if isinstance(tags, dict) else None
	value = values[0] if isinstance(values, list) and values else values
	return value if isinstance(value, str) and len(value) <= SES_TAG_CAP else ""


SENT_SCAN = 200


def _sent_mail(email: str, tag: str) -> dict:
	"""``{"mail", "campaign"}`` of the mail to *email* that was tagged *tag*: the newest ``Sent`` event of
	that address whose campaign makes that tag (``mailer.ses_tag``). Empty when *tag* is, or when no such
	mail was sent to the address: a tag is never taken for a campaign on its own word."""
	if not tag:
		return {}
	exact = frappe.db.get_value(EVENT, {"dedupe_key": f"sent:{tag}:{email}"}, ["mail", "campaign"], as_dict=True)
	if exact:   # the usual case: the campaign key is a legal tag as it is
		return {"mail": exact.mail, "campaign": exact.campaign}
	# lazy: a key that had to be changed to make a tag is looked for among the address's last SENT_SCAN mails.
	for sent in frappe.get_all(EVENT, filters={"contact": email, "kind": SENT, "campaign": ("is", "set")},
			fields=["mail", "campaign"], order_by="occurred_at desc, creation desc", limit=SENT_SCAN):
		if ses_tag(sent.campaign) == tag:
			return {"mail": sent.mail, "campaign": sent.campaign}
	return {}


def _rows_of_text(value) -> list[str]:
	return [r for r in value if isinstance(r, str)] if isinstance(value, list) else []


def _rows(value) -> list[dict]:
	return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _known(address) -> str | None:
	"""The contact's email for *address*, or None when it is not a Marketing Contact."""
	email = normalize_email(parseaddr(address)[1]) if isinstance(address, str) else ""
	return email if email and frappe.db.exists(CONTACT, email) else None


def _reason(what: str, kind) -> str:
	return f"{what} ({plain_text(kind, 60)})" if isinstance(kind, str) and kind else what


def _get(url: str) -> bytes:
	import requests

	response = requests.get(url, timeout=10, allow_redirects=False)
	response.raise_for_status()
	return response.content


def _cached_get(url: str) -> bytes:
	"""A signing certificate, cached by its (SNS-only) address for a day."""
	key = f"ffl_core:sns_cert:{url}"
	pem = frappe.cache.get_value(key)
	if not pem:
		pem = _get(url).decode("ascii", "replace")
		frappe.cache.set_value(key, pem, expires_in_sec=CERT_CACHE_SECONDS)
	return pem.encode() if isinstance(pem, str) else pem
