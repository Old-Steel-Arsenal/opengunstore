"""Marketing Settings page: the state shown above the settings, and the automatic emails' rows."""
from __future__ import annotations

from datetime import timedelta
from email.utils import formataddr

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import SETTINGS, automations
from ffl_core.marketing.providers.ses import feedback_problem
from ffl_core.marketing.unsubscribe import store_name
from ffl_core.utils import single_raw


@frappe.whitelist(methods=["GET"])
def overview() -> dict:
	"""What the Marketing Settings page shows besides its fields.

	Returns:
	    {"connected": true when bounces and complaints are known to reach this site,
	    "verified_at": when the last verified message from the SNS topic arrived (or null),
	    "sender": the marketing Email Account as "Name <address>" ("" when none is chosen),
	    "automations": [{"key", "label", "template", "mode", "custom", "sent", "would_send", "opened",
	    "clicks", "orders", "revenue"}, ...] one per automatic email (custom: one staff added, a Marketing
	    Custom Email named key), with the last seven days' counts, "window_start": when those seven days
	    began}.
	"""
	frappe.has_permission(SETTINGS, "read", throw=True)
	account = single_raw(SETTINGS, "email_account")
	email_id = frappe.db.get_value("Email Account", account, "email_id") if account else None
	return {
		"connected": feedback_problem() is None,
		"verified_at": single_raw(SETTINGS, "sns_confirmed_at") or None,
		"sender": formataddr((store_name(), email_id)) if email_id else "",
		"automations": automations.summary(),
		"window_start": str(now_datetime() - timedelta(days=automations.WINDOW_DAYS)),
	}
