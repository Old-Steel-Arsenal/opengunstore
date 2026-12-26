"""Merge one customer's parked register tickets into one.

A customer with two or three draft POS Invoices — each often carrying a card deposit taken on the
terminal — pays the rest once and leaves with one 4473. :func:`merge_tickets` moves every other
ticket's lines, its card tender and its terminal charges onto one ticket (the *kept* one), records
where each charge came from, and deletes the others. One transaction, every ticket row-locked.

What moves and what does not:

* **Lines** — copied with their prices, discounts, serials and batch (a line kept in a Serial and
  Batch Bundle is copied with its serials / its one batch written out; the bundle goes with the
  deleted ticket). The kept ticket is saved as our own pricing (``price_approval``: a builder's save
  is not asked). Frappe deletes a ticket's comments with it, so the kept ticket's comment is the
  merge's record; the deleted ticket's fields stay in its Deleted Document.
* **Card money** — a ticket's terminal captures (Card Charge rows) move with it, each stamped with
  the ticket it was taken on (``origin_invoice``): the gateway's orderId still names that ticket,
  and the Payroc ledger reads the stamp to find the money's new home. The kept ticket's card tender
  grows by what was captured.
* **Money taken any other way** (cash, Zelle, check, a card tender without a terminal capture —
  on a ticket Take Payment stamped, or held paid in full — a legacy single-stamp charge, a card
  settled by hand) does not move: the cash drawer dates a draft's cash by its own Take Payment
  stamp, and a Zelle or check number is one per tender row. Such a ticket is the one kept, so its
  money never changes documents. Two such tickets cannot be merged. A tender only typed on an
  unstamped ticket (the payment screen's pre-fill) is not money and is left behind.
* **4473** — a ticket whose 4473 is Completed (FastBound, a manager override or a paper
  attestation), or whose NICS answer is in, is refused: its 4473 cannot take another gun. One
  Pending ticket merges; the clerk adds the other guns to that 4473 in FastBound, and the webhook
  matches them by serial. Two Pending tickets are refused: two 4473s were started.

Refused as well: a return, another customer or company, a different tax template or price list, an
invoice-level discount (owner decision: move it onto the lines first), a pickup ticket for a
counter / web order, a pre-order or gunsmith deposit, a trade-in credit, a transfer-in, a line of
several batches, and a card charge still on the terminal. The deleted tickets are marked ``ffl_merged_into`` so the POS
recycle bin never brings one back — its lines and money already live on the kept ticket.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt

from ffl_core.api.pending_4473 import stamp_4473_start
from ffl_core.api.pos_session import date_for_open_shift
from ffl_core.roles import COUNTER_ROLES
from ffl_core.utils import commit

DOCTYPE = "POS Invoice"
MERGED_INTO_FIELD = "ffl_merged_into"
CARD_MODE = "Credit Card"
MAX_TICKETS = 10  # lazy: 10 tickets a merge, more than any customer parks; raise when one does
TOL = 0.005

# A header link that makes a ticket something other than a plain counter sale.
_FOREIGN_LINKS = (
	("ffl_counter_order", _("a counter order pickup")),
	("woo_online_order", _("a web order pickup")),
	("gunbroker_order", _("a GunBroker order pickup")),
	("ffl_preorder", _("a pre-order")),
	("ffl_work_order", _("a gunsmith job")),
)
# Must agree across every ticket: the kept ticket's header is the merged sale's.
_SAME = (
	("customer", _("customer")),
	("company", _("company")),
	("currency", _("currency")),
	("selling_price_list", _("price list")),
	("taxes_and_charges", _("tax template")),
	("tax_category", _("tax category")),
	("ffl_le_excise_exempt", _("law-enforcement excise exemption")),
)
# The 4473 group the kept ticket ends up with when one of the tickets had started it.
_4473_FIELDS = ("form_4473_status", "fastbound_url")
# Line fields that belong to the ticket a line sits on, never copied.
_LINE_IDENTITY = {"name", "parent", "parenttype", "parentfield", "idx", "owner", "creation",
	"modified", "modified_by", "docstatus", "serial_and_batch_bundle", "pos_invoice_item"}


def _check_perm(kept, others) -> None:
	"""Per ticket, after the lock: write on the kept one, delete on each other (an if-owner rule
	lets a clerk delete only their own drafts)."""
	if not frappe.has_permission(DOCTYPE, "write", doc=kept):
		frappe.throw(_("You cannot edit {0}.").format(kept.name), frappe.PermissionError)
	for doc in others:
		if not frappe.has_permission(DOCTYPE, "delete", doc=doc):
			frappe.throw(_("Merging deletes {0}, and you cannot delete it.").format(doc.name),
				frappe.PermissionError)


def _names(invoices) -> list[str]:
	invoices = frappe.parse_json(invoices) if isinstance(invoices, str) else invoices
	if not isinstance(invoices, (list, tuple)):
		frappe.throw(_("Pick the tickets to merge."))
	names = list(dict.fromkeys(str(n).strip() for n in invoices if str(n or "").strip()))
	if len(names) < 2:
		frappe.throw(_("Pick at least two tickets to merge."))
	if len(names) > MAX_TICKETS:
		frappe.throw(_("At most {0} tickets can be merged at once.").format(MAX_TICKETS))
	return names


def _lock(names: list[str]) -> list:
	"""Every ticket, row-locked in name order (two merges over the same tickets queue, never
	deadlock), oldest first."""
	# A locking read sees rows committed while it waited; the card checks below read locking too
	# (_charges), since this request's plain reads keep the snapshot of its first query.
	heads = {r.name: r for r in frappe.db.sql(f"SELECT * FROM `tab{DOCTYPE}` WHERE name IN %(names)s "
		"ORDER BY name FOR UPDATE", {"names": tuple(names)}, as_dict=True)}
	missing = [n for n in names if n not in heads]
	if missing:
		frappe.throw(_("Ticket {0} was not found.").format(missing[0]))
	docs = []
	for n in names:
		doc = frappe.get_doc(DOCTYPE, n)
		if str(doc.modified) != str(heads[n].modified):
			frappe.throw(_("{0} was just changed. Try the merge again.").format(n))
		# The header as the lock read it (a 4473 stamp or a payment committed while we waited).
		doc.update({k: v for k, v in heads[n].items() if k not in ("name", "modified")})
		_lock_children(doc)
		docs.append(doc)
	return sorted(docs, key=lambda d: (d.creation, d.name))


def _lock_children(doc) -> None:
	"""Child rows as a locking read sees them: a row written without touching the parent's
	modified (update_modified=False) while we waited is not in this request's snapshot."""
	for df in doc.meta.get_table_fields():
		if df.options == "Card Charge":
			continue  # read locking by _charges
		rows = {r.name: r for r in frappe.db.sql(f"SELECT * FROM `tab{df.options}` WHERE parent=%s "
			"AND parenttype=%s AND parentfield=%s ORDER BY idx FOR UPDATE",
			(doc.name, DOCTYPE, df.fieldname), as_dict=True)}
		mine = doc.get(df.fieldname) or []
		if set(rows) != {r.name for r in mine}:
			frappe.throw(_("{0} was just changed. Try the merge again.").format(doc.name))
		for row in mine:
			row.update({k: v for k, v in rows[row.name].items() if k not in ("name", "parent")})


def _charges(name: str) -> list:
	if not frappe.db.has_column("Card Charge", "parent"):
		return []
	# Locking read while a merge holds the tickets (frappe.flags.ffl_merging): a request's plain
	# reads see the snapshot its first query took, before a charge committed while we waited.
	lock = " FOR UPDATE" if frappe.flags.ffl_merging else ""
	return frappe.db.sql("SELECT name, status, amount FROM `tabCard Charge` "
		"WHERE parenttype = %s AND parent = %s" + lock, (DOCTYPE, name), as_dict=True)


def _tender(doc) -> dict[str, float]:
	out: dict[str, float] = {}
	for p in doc.get("payments") or []:
		if flt(p.amount):
			out[p.mode_of_payment] = out.get(p.mode_of_payment, 0.0) + flt(p.amount)
	return out


def captured(name: str) -> float:
	"""The terminal card money on a ticket: its CHARGED rows."""
	return flt(sum(flt(c.amount) for c in _charges(name) if c.status == "CHARGED"), 2)


def _taken(doc) -> bool:
	"""Take Payment stamped it, or it was parked paid in full: its tender is money, not a pre-fill."""
	return bool(doc.get("ffl_cash_taken_at") or cint(doc.get("ffl_payment_held")))


def pinned_money(doc) -> list[str]:
	"""What on *doc* cannot move to another ticket — one phrase each; empty when its only money is
	terminal card captures, which move with their charge rows."""
	charges = _charges(doc.name)
	card = captured(doc.name)
	out = []
	if _taken(doc):
		tender = _tender(doc)
		for mode, amount in tender.items():
			if mode == CARD_MODE and abs(amount - card) <= TOL:
				continue
			out.append(_("{0} {1}").format(mode, frappe.format_value(amount, {"fieldtype": "Currency"})))
	else:
		# Not stamped as taken, but a reference number (Zelle, check) says money arrived.
		for row in doc.payments:
			if row.mode_of_payment != CARD_MODE and flt(row.amount) > TOL and (row.get("reference_no") or "").strip():
				out.append(_("{0} {1} ref {2}").format(row.mode_of_payment,
					frappe.format_value(row.amount, {"fieldtype": "Currency"}), row.reference_no))
	if not charges and (doc.get("card_status") or "") in ("CHARGED", "PARTIAL"):
		out.append(_("a card charge recorded before charge rows"))
	if cint(doc.get("card_manual_settlement")):
		out.append(_("a card settled by hand"))
	return out


def refusal(doc) -> str | None:
	"""Why *doc* cannot be merged at all, whatever it is merged with — None when it can."""
	if doc.doctype != DOCTYPE or doc.docstatus != 0:
		return _("{0} is not a parked ticket.").format(doc.name)
	if cint(doc.get("is_return")) or cint(doc.get("is_consolidated")):
		return _("{0} is a return.").format(doc.name)
	for field, what in _FOREIGN_LINKS:
		if doc.get(field):
			return _("{0} is {1}.").format(doc.name, what)
	if cint(doc.get("is_ffl_transfer")):
		return _("{0} is a transfer-in.").format(doc.name)
	if flt(doc.get("additional_discount_percentage")) or flt(doc.get("discount_amount")):
		return _("{0} has a discount on the whole ticket. Move it onto the lines first.").format(doc.name)
	if doc.get("coupon_code") or cint(doc.get("redeem_loyalty_points")):
		return _("{0} uses a coupon or loyalty points.").format(doc.name)
	from ffl_core import deposits
	from ffl_core.setup.trade_in_credit import TRADE_IN_CREDIT_ITEM
	for row in doc.items or []:
		if row.item_code in deposits.ITEMS:
			return _("{0} carries a deposit line.").format(doc.name)
		if row.item_code == TRADE_IN_CREDIT_ITEM:
			return _("{0} carries a trade-in credit.").format(doc.name)
	status = doc.get("form_4473_status") or "N/A"
	if status not in ("N/A", "Pending") or doc.get("fastbound_disposition_id"):
		return _("The 4473 of {0} is complete, so it cannot take another gun.").format(doc.name)
	if (doc.get("nics_status") or "N/A") != "N/A":
		return _("{0} already has a NICS answer.").format(doc.name)
	if (doc.get("card_status") or "") == "IN_PROGRESS" or any(
			c.status == "IN_PROGRESS" for c in _charges(doc.name)):
		return _("{0} has a card charge still on the terminal.").format(doc.name)
	return None


def plan(docs: list) -> tuple:
	"""``(kept, others)`` for tickets that may merge, or throws the first reason they may not.
	*docs* oldest first; the kept ticket is the oldest, unless one ticket holds money that cannot
	move — then that one."""
	for doc in docs:
		reason = refusal(doc)
		if reason:
			frappe.throw(reason, title=_("Cannot merge"))
	first = docs[0]
	for doc in docs[1:]:
		for field, what in _SAME:
			if (doc.get(field) or "") != (first.get(field) or ""):
				frappe.throw(_("{0} and {1} differ in {2}.").format(first.name, doc.name, what),
					title=_("Cannot merge"))
	pinned = [(d, pinned_money(d)) for d in docs]
	pinned = [(d, p) for d, p in pinned if p]
	if len(pinned) > 1:
		frappe.throw(_("{0} and {1} both hold payments other than terminal card charges ({2}; {3}). "
			"Only one ticket in a merge may.").format(pinned[0][0].name, pinned[1][0].name,
			", ".join(pinned[0][1]), ", ".join(pinned[1][1])), title=_("Cannot merge"))
	pending = [d.name for d in docs if (d.get("form_4473_status") or "N/A") == "Pending"]
	if len(pending) > 1:
		frappe.throw(_("{0} and {1} each have a 4473 started. Void one in FastBound and Redo it, or "
			"merge before starting the 4473.").format(pending[0], pending[1]), title=_("Cannot merge"))
	kept = pinned[0][0] if pinned else first
	return kept, [d for d in docs if d.name != kept.name]


def _bundle_batches(bundle: str | None) -> list[str]:
	if not bundle:
		return []
	return sorted(set(frappe.get_all("Serial and Batch Entry", filters={"parent": bundle,
		"batch_no": ("is", "set")}, pluck="batch_no")))


def _copy_lines(kept, other) -> None:
	from ffl_core.serials import serials_for_lines

	for row, serials in zip(other.items, serials_for_lines(other.items)):
		values = {k: v for k, v in row.as_dict().items() if k not in _LINE_IDENTITY}
		bundle = row.get("serial_and_batch_bundle")
		if bundle:
			batches = _bundle_batches(bundle)
			if len(batches) > 1:
				frappe.throw(_("{0} line {1} uses several batches. Split it before you merge.")
					.format(other.name, row.idx), title=_("Cannot merge"))
			values["use_serial_batch_fields"] = 1
			if serials:
				values["serial_no"] = "\n".join(serials)
			if batches:
				values["batch_no"] = batches[0]
		kept.append("items", values)


def _drop_prefill(kept) -> None:
	"""Zero the register's pre-fill of the kept ticket's old total, told from money and from a typed part as the
	register tells it (pos_tender_guard.js reopenKeepsTender): Checkout fills in the merged total."""
	rows = [p for p in kept.get("payments") or [] if flt(p.amount)]
	if (len(rows) == 1 and cint(rows[0].default) and not (rows[0].reference_no or "").strip()
			and flt(kept.outstanding_amount) <= TOL and not pinned_money(kept) and not captured(kept.name)):
		rows[0].amount = 0


def _add_card_tender(kept, amount: float) -> None:
	if not amount:
		return
	row = next((p for p in kept.get("payments") or [] if p.mode_of_payment == CARD_MODE), None)
	if row is None:
		account = frappe.db.get_value("Mode of Payment Account",
			{"parent": CARD_MODE, "company": kept.company}, "default_account")
		row = kept.append("payments", {"mode_of_payment": CARD_MODE, "account": account, "amount": 0})
	row.amount = flt(flt(row.amount) + amount, 2)


def _move_charges(source: str, target: str) -> None:
	"""The card module's own move (it is the only writer of charge rows and their stamps)."""
	for path in frappe.get_hooks("pos_ticket_merge_charges"):
		frappe.get_attr(path)(source, target)


@frappe.whitelist(methods=["POST"])
def merge_tickets(invoices) -> dict:
	"""Merge parked register tickets of one customer into one.

	Args:
	    invoices: Draft POS Invoice names (a list or a JSON list), 2 to 10 of them.

	Returns:
	    ``{name, merged}``: the ticket kept, and the tickets merged into it (now deleted).

	Permissions:
	    Counter roles; write on the kept ticket and delete on each other one.
	"""
	frappe.only_for(COUNTER_ROLES)
	# Cheap doctype-level gate before taking row locks; _check_perm asks per ticket after.
	for ptype in ("write", "delete"):
		frappe.has_permission(DOCTYPE, ptype, throw=True)
	frappe.flags.ffl_merging = True
	try:
		return _merge(_names(invoices))
	finally:
		frappe.flags.ffl_merging = False


def _merge(names: list[str]) -> dict:
	docs = _lock(names)
	kept, others = plan(docs)
	_check_perm(kept, others)
	held = all(cint(d.get("ffl_payment_held")) for d in docs)
	pending = next((d for d in docs if (d.get("form_4473_status") or "N/A") == "Pending"), None)

	_drop_prefill(kept)
	for other in others:
		_copy_lines(kept, other)
		# Only what the terminal captured: anything else on an unpinned ticket is a typed pre-fill.
		_add_card_tender(kept, captured(other.name))
	merged = [o.name for o in others]
	for name in merged:
		_move_charges(name, kept.name)
		# Read by the recycle bin: this ticket's lines and money are on the kept one now.
		frappe.db.set_value(DOCTYPE, name, MERGED_INTO_FIELD, kept.name, update_modified=False)
		# ignore_permissions: _check_perm asked for each ticket above.
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True)

	kept.flags.ignore_permissions = True
	if cint(kept.set_posting_time):   # any other draft is dated by the save
		date_for_open_shift(kept)
	kept.save()
	for path in frappe.get_hooks("pos_ticket_merged"):
		frappe.get_attr(path)(kept.name)
	# ERPNext sets a POS Invoice's outstanding only at submit; a draft's is the register's figure
	# from its last edit. The merged total and tender are new, so the balance is too.
	kept.set_outstanding_amount()
	stamps = {"ffl_payment_held": 1 if held else 0, "outstanding_amount": kept.outstanding_amount}
	if pending:
		stamps.update({f: pending.get(f) or "" for f in _4473_FIELDS})
	# Straight to the row: protect_webhook_4473_fields and the money guards own these on a save.
	frappe.db.set_value(DOCTYPE, kept.name, stamps, update_modified=False)
	if pending:
		stamp_4473_start(kept.name, pending.get("ffl_4473_started_at"))
	kept.add_comment("Info", _("Merged {0} into this ticket by {1}.").format(
		", ".join(merged), frappe.session.user))
	commit()
	frappe.publish_realtime("doc_update", {"doctype": DOCTYPE, "name": kept.name}, after_commit=True)
	return {"name": kept.name, "merged": merged}


@frappe.whitelist(methods=["GET"])
def mergeable_tickets(invoice: str) -> list[dict]:
	"""The customer's other parked tickets, for the Merge dialog: each with its total and why it
	cannot merge (``reason``, None when it can). Whether a set merges as a whole (same tax, one
	ticket with non-card money) is :func:`merge_tickets`' answer.

	Args:
	    invoice: The draft POS Invoice open on the register.

	Returns:
	    ``[{name, posting_date, grand_total, currency, reason}]``, oldest first.

	Permissions:
	    Counter roles.
	"""
	frappe.only_for(COUNTER_ROLES)
	customer = frappe.db.get_value(DOCTYPE, {"name": invoice, "docstatus": 0}, "customer")
	if not customer:
		return []
	out = []
	for name in frappe.get_all(DOCTYPE, filters={"customer": customer, "docstatus": 0,
			"is_return": 0, "name": ("!=", invoice)}, order_by="creation asc", pluck="name",
			limit=MAX_TICKETS * 3):
		doc = frappe.get_doc(DOCTYPE, name)
		out.append({"name": name, "posting_date": doc.posting_date,
			"grand_total": flt(doc.rounded_total) or flt(doc.grand_total), "currency": doc.currency,
			"reason": refusal(doc)})
	return out
