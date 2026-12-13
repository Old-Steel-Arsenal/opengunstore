"""Test support for marketing templates and campaigns: a template that passes the checks, a draft
campaign with its audience, and the settings a send needs (the mail account of ``MailTestCase`` plus an
SNS topic a verified message has arrived from)."""
from __future__ import annotations

from unittest.mock import patch

import frappe

from ffl_core.marketing import SETTINGS, campaigns, tags
from ffl_core.marketing.contacts import SUBSCRIBED
from ffl_core.tests.marketing_mail_support import MailTestCase, contact

TOPIC = "arn:aws:sns:us-east-1:123456789012:store-ses-events"
SUBJECT = "{{ contact.first_name or 'Hello' }}, {{ headline }}"
BODY = """<h1 style="margin:0 0 16px 0;">{{ headline }}</h1>
<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }}, use code {{ code }} at {{ brand.name }}.</p>
<p style="margin:0;"><a href="{{ track(link) }}" style="color:#111111;">Shop now</a></p>"""
SAMPLE = {"headline": "New arrivals", "code": "SPRING10", "link": "https://shop.example.com/new?a=1"}


def slug(prefix: str) -> str:
	return f"{prefix}-{frappe.generate_hash(length=8).lower()}"


def make_template(body: str = BODY, subject: str = SUBJECT, preheader: str = "{{ headline }} at {{ brand.name }}",
		sample: dict | None = None, name: str | None = None):
	return frappe.get_doc({"doctype": "Marketing Template", "template_name": name or slug("tpl"), "subject": subject,
		"preheader": preheader, "body": body, "sample": frappe.as_json(SAMPLE if sample is None else sample)}).insert()


def make_campaign(template: str | None = None, *, tag: str | None = None, key: str | None = None, **fields):
	"""A draft campaign for the contacts tagged *tag* (a fresh tag by default), with SAMPLE as its variables."""
	values = {"doctype": "Marketing Campaign", "key": key or slug("camp"), "template": template or make_template().name,
		"variables": frappe.as_json(SAMPLE), "include_tags": tag or slug("tag"), **fields}
	return frappe.get_doc(values).insert()


def audience(tag: str, count: int, status: str = SUBSCRIBED, **names) -> list[str]:
	"""*count* new contacts in *status* tagged *tag*, in address order."""
	emails = []
	for _ in range(count):
		email = contact(status, **names)
		tags.add(email, tag)
		emails.append(email)
	return sorted(emails)


def confirm_and_send(doc) -> None:
	"""Preview *doc* and send it with the preview's code."""
	from ffl_core.marketing import campaigns

	campaigns.send(doc.name, campaigns.preview(frappe.get_doc(doc.doctype, doc.name))["confirm"])


def status_of_campaign(name: str) -> str:
	return frappe.db.get_value("Marketing Campaign", name, "status")


class CampaignTestCase(MailTestCase):
	"""MailTestCase, with bounces and complaints connected: an SNS topic, verified. ``self.enqueued``:
	the ``(method, kwargs)`` of every background job the campaigns module started."""

	def setUp(self):
		super().setUp()
		self.set_single(SETTINGS, "sns_topic_arn", TOPIC)
		self.set_single(SETTINGS, "sns_confirmed_topic", TOPIC)
		# A campaign's send job is recorded, not put on a queue, and lets go of its campaign as if it had
		# ended at once: each tick queues the next batch.
		self.enqueued: list[tuple[str, dict]] = []

		def record(method, **kwargs):
			self.enqueued.append((method, kwargs))
			campaigns._release(kwargs["name"])

		patcher = patch.object(campaigns, "_enqueue", side_effect=record)
		patcher.start()
		self.addCleanup(patcher.stop)
