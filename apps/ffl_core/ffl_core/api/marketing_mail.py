"""Marketing mail from the Desk: the test email (Marketing Settings › Send test to me)."""
from __future__ import annotations

import frappe
from frappe.utils import get_url

from ffl_core.marketing import campaigns, templating
from ffl_core.roles import MARKETING_MANAGER_ROLES

# Variables: sent_by, link.
TEST = templating.Stored(
	subject="Test email",
	preheader="A test of {{ brand.name }}'s marketing email.",
	body="""<p style="margin:0 0 18px 0;font-family:Georgia,'Times New Roman',serif;font-size:26px;line-height:1.2;font-weight:bold;color:#1c1c1c;">Test email</p>
<p style="margin:0 0 16px 0;">Hello {{ contact.first_name or "there" }},</p>
<p style="margin:0 0 16px 0;">This is a test of {{ brand.name }}'s marketing email, sent to {{ contact.email }} by {{ sent_by }}. It went through the same queue, headers, tracking and unsubscribe link as every marketing email.</p>
<p style="margin:0 0 24px 0;">Check the logo, the address and phone at the bottom, and the Unsubscribe link.</p>
<p style="margin:0;"><a href="{{ track(link) }}" style="display:inline-block;padding:15px 34px;background-color:{{ brand.accent_text }};color:#ffffff;text-decoration:none;font-weight:bold;letter-spacing:.04em;text-transform:uppercase;">Test link</a></p>""")


@frappe.whitelist(methods=["POST"])
def send_test_email() -> dict:
	"""Queue a test marketing email for the signed-in staff member, at their own address.

	It goes the way every marketing email goes: the mail queue from the marketing Email Account, the
	List-Unsubscribe headers, tracking as Marketing Settings has it, and a working unsubscribe link
	(using it unsubscribes this address, and the next test is refused until a manager puts it back).
	The mail queue sends it a moment later. Each call is its own campaign, so it can be queued again.

	Returns:
	    {"queued": true when it is in the mail queue, "email": the address, "status": that address's
	    marketing status (a test is refused for an unsubscribed, bounced or complained one)}.
	"""
	frappe.only_for(MARKETING_MANAGER_ROLES)
	return campaigns.send_test(TEST, {"sent_by": frappe.session.user, "link": get_url()}, mail="test")
