"""Marketing Settings page: the state shown above the settings, and the automatic emails' rows."""
from __future__ import annotations

from datetime import timedelta
from email.utils import formataddr

import frappe
from frappe.utils import now_datetime

from frappe import _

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


@frappe.whitelist(methods=["POST"])
def set_mode(key: str, mode: str) -> dict:
	"""Switch one automatic email Off, to Dry run or Live, as its row on Marketing Settings does.

	Only that row changes: the other emails keep their modes and since stamps, whatever changed since the
	caller last read them. Live emails customers from then on.

	Args:
	    key: The automatic email's key, as overview lists it (a built-in one, or a custom email's).
	    mode: Off, Dry run or Live.

	Returns:
	    The automatic email's entry as overview lists it under automations.
	"""
	frappe.has_permission(SETTINGS, "write", throw=True)
	if key not in automations.registry():
		frappe.throw(_("No automatic email {0}.").format(frappe.utils.escape_html(str(key)[:80])), frappe.DoesNotExistError)
	if mode not in automations.MODES:
		frappe.throw(_("Mode is one of {0}.").format(", ".join(automations.MODES)))
	settings = frappe.get_doc(SETTINGS)
	row = next((row for row in settings.automations or [] if row.key == key), None)
	if row:
		row.mode = mode
	else:
		settings.append("automations", {"key": key, "mode": mode})
	settings.save()
	return next(row for row in automations.summary() if row["key"] == key)
