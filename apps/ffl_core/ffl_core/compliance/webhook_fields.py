"""Server-side protection for the webhook-owned 4473 fields on POS Invoice.

A past incident: the FastBound webhook stamps
form_4473_status / nics_status / fastbound_disposition_id / fastbound_4473_pdf_url
with ``frappe.db.set_value(update_modified=False)`` — so Frappe's modified-timestamp
conflict check never fires. A cashier's browser that loaded the draft BEFORE the
webhook still holds the pre-completion values; its next full-doc save (e.g. adding a
Zelle split) writes those stale values back and silently reverts the order to
Pending, blocking Complete Order at "Awaiting 4473".

We treat them, with the link and the start of the form, as ONE group. Once the DB shows
the group completed (``form_4473_status == "Completed"``), a Draft POS Invoice save may
not alter any of them — they are restored from the DB before the row is written. The
same goes for a copy that says completed after a manager voided the form: loaded before
the re-opening, it would put the voided form back. The webhook itself writes via
``db.set_value`` (which never runs doc-event hooks) so it is unaffected, and a legitimate
server-side reset (re-opening a 4473) opts out by setting
``doc.flags.ignore_webhook_4473_guard = True`` before it saves.

Hooked on ``before_save`` of POS Invoice.
"""
from __future__ import annotations

import re

import frappe

# Written by the server only, never by a save (ffl_integrations.fastbound webhook, pos_4473 and
# pos_4473_recovery) — a stale client can revert them only as a set, so we restore the set.
WEBHOOK_OWNED_4473_FIELDS = (
	"form_4473_status",
	"nics_status",
	"fastbound_disposition_id",
	"fastbound_4473_pdf_url",
	"fastbound_url",
	"ffl_4473_started_at",
)

# fastbound_4473_pdf_url holds FastBound's apiDownloadUrl,
# ".../api/Form4473s/Download/<form id>" (a trailing slash / query tolerated).
_FORM_4473_ID = re.compile(
	r"/Form4473s/Download/([0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})/?(?:[?#].*)?$")


def form_4473_id(pdf_url: str | None) -> str | None:
	"""The FastBound 4473 id in a stored fastbound_4473_pdf_url, or None when the
	value is not a 4473 download link. One parser for the report's "View PDF"
	and the viewer that serves it, so the two can never disagree."""
	match = _FORM_4473_ID.search((pdf_url or "").strip())
	return match.group(1) if match else None


def protect_webhook_4473_fields(doc, method: str | None = None) -> None:
	"""Restore the webhook-owned 4473 group from the DB on a Draft POS Invoice
	save that would regress it. Surgical: only fires when the group is Completed in the
	DB, or on a copy older than a redo, and only rewrites fields whose value differs."""
	if getattr(doc, "doctype", "") != "POS Invoice":
		return
	# Only Draft saves race the webhook. A submitted invoice's group is frozen and
	# already governed by the submit gate (require_4473_and_nics_for_firearm_sale).
	if int(getattr(doc, "docstatus", 0) or 0) != 0:
		return
	# Explicit, sanctioned server-side reset (e.g. pos_4473 re-opening a 4473).
	if getattr(doc.flags, "ignore_webhook_4473_guard", False):
		return
	# A brand-new invoice has no persisted truth to protect.
	is_new = getattr(doc, "is_new", None)
	if callable(is_new) and is_new():
		return

	# The start is a new column: a save during an upgrade must not name it.
	fields = [f for f in WEBHOOK_OWNED_4473_FIELDS if frappe.db.has_column("POS Invoice", f)]
	db = frappe.db.get_value("POS Invoice", doc.name, fields, as_dict=True)
	if not db:
		return
	# A Pending/empty draft saves normally (the common case), unless its copy still says Completed after a
	# manager voided that form.
	if db.get("form_4473_status") != "Completed" and not (
			getattr(doc, "form_4473_status", None) == "Completed"
			# One form can cover several orders: the log lists them in one field.
			and frappe.db.exists("Form 4473 Log", {"pos_invoice": ("like", f"%{doc.name}%"), "nics_status": "Cancelled"})):
		return

	# Force the group back to the DB truth. A fresh (post-webhook) client carries the
	# same values → no-op; a stale (pre-webhook) client is corrected.
	regressed = []
	for field in fields:
		db_val = db.get(field)
		if str(getattr(doc, field, None) or "") != str(db_val or ""):
			regressed.append(field)
			setattr(doc, field, db_val)
	if regressed:
		_log_blocked_regression(doc.name, regressed, db)


def _log_blocked_regression(name: str, fields: list, db: dict) -> None:
	"""Best-effort audit trail of a blocked stale save; never blocks the save."""
	try:
		frappe.log_error(
			title=f"POS Invoice {name}: blocked stale 4473 field revert",
			message=(
				f"A Draft save tried to revert webhook-owned field(s) {fields}; "
				f"restored from DB (form_4473_status={db.get('form_4473_status')}, "
				f"nics_status={db.get('nics_status')}, "
				f"fastbound_disposition_id={db.get('fastbound_disposition_id')}). "
				f"Stale-browser overwrite."
			),
		)
	except Exception:  # noqa: BLE001 — logging must never block the save
		pass
