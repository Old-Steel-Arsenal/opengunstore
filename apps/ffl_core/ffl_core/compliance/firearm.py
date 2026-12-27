"""Firearm compliance validators wired into ERPNext's transaction pipeline.

Server-side enforcement so any client (POS, Frappe Desk, REST API, mobile) is covered.
"""
from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import escape_html, flt, format_datetime

from ffl_core.acquisition import _existing as open_acquisition
from ffl_core.firearm import (
	ALL_FIREARM_GROUPS as FIREARM_ITEM_GROUPS,  # noqa: F401  re-exported for legacy callers
	is_consignment_acquisition_type,
	is_firearm_item,
	is_regulated_firearm_item,
)
from ffl_core.compliance.channel_invoice import CHANNEL_INVOICE_FIELDS
from ffl_core.compliance.mode import paper_4473_mode
from ffl_core.serials import serials_for_line
from ffl_core.utils import split_serials

# 4473 form must be completed before firearm leaves the store.
FORM_4473_REQUIRED = "Completed"

# NICS background check outcomes that legally allow disposition. "Delayed" is
# *not* sufficient on its own — store may proceed only after FBI 3-day window
# elapses and a separate "Proceed" determination is recorded; that workflow
# happens outside of POS submit and produces a Proceed status on retry.
NICS_PROCEED_STATUSES: frozenset[str] = frozenset({"Proceed"})


def is_distributor_dropship_row(row) -> bool:
	"""True ONLY for a line the distributor ships direct (FDS drop-ship):
	ERPNext's native ``delivered_by_supplier`` AND our ``dropship_distributor`` pin,
	**both** set.

	Deliberately the narrowest expressible predicate, because it switches off a
	compliance guard:

	* a LOCAL firearm row carries neither flag, so every guard still applies to it;
	* a **procure-to-store** row (P4c) is a LOCAL row — received into our inventory,
	  dispositioned here, serial assigned — so ``delivered_by_supplier`` is 0 by
	  design and its guards stay intact;
	* requiring BOTH means a stray core flag alone can never widen the exemption.
	"""
	return bool(getattr(row, "delivered_by_supplier", 0)) and bool(
		str(getattr(row, "dropship_distributor", "") or "").strip())


def is_awaiting_procurement_row(doc, row) -> bool:
	"""True ONLY for a counter procure-to-store FIREARM line whose gun has not
	arrived yet: a deferred (``update_stock=0``) Sales Invoice, a line carrying the
	``ffl_to_store_distributor`` pin, not a distributor drop-ship row, and no serial.

	The sale is booked before the gun exists in our inventory (an order placed
	ahead of procurement); the serial is written onto the line when the
	procure-to-store receive hangs it (``receive_bridge``). Nothing leaves stock on this invoice, and the
	disposition that eventually ships the gun still requires that serial — so the
	bound-book guard is deferred, never dropped."""
	return (getattr(doc, "doctype", "") == "Sales Invoice"
		and not int(getattr(doc, "update_stock", 0) or 0)
		and bool(str(getattr(row, "ffl_to_store_distributor", "") or "").strip())
		and not bool(getattr(row, "delivered_by_supplier", 0))
		and not (getattr(row, "serial_no", None) or "").strip()
		and is_firearm_item(row.item_code))


def canonical_serial_no(serial: str | None) -> str | None:
	"""The Serial No's name exactly as stored, or None when no such record.

	MariaDB matches Link values case-insensitively, so a cashier's ``1901ON-9786``
	resolves to the stored ``1901on-9786`` and passes validation — but ERPNext
	builds the Serial and Batch Bundle from the STORED name and later compares
	it to ``row.serial_no`` with a case-sensitive Python ``==``
	(stock_controller.validate_serial_nos_and_batches_with_bundle). The
	mismatch surfaces only at consolidation, as the misleading "Bundle has
	already created" error."""
	serial = (serial or "").strip()
	if not serial:
		return None
	return frappe.db.get_value("Serial No", serial, "name")


def canonicalize_serial_string(raw: str | None) -> str:
	"""Rewrite each serial token of an ERPNext ``serial_no`` field to its stored
	case; unknown serials pass through untouched (the Link check reports them)."""
	tokens = split_serials(raw)
	return "\n".join(canonical_serial_no(t) or t for t in tokens)


def canonicalize_row_serials(doc, method: str | None = None) -> None:
	"""validate hook (POS Invoice / Sales Invoice / Delivery Note): make every
	line's ``serial_no`` match the stored Serial No case so the bundle ERPNext
	creates at submit agrees with the line at consolidation. See
	canonical_serial_no for why."""
	for row in doc.get("items") or []:
		raw = row.get("serial_no")
		if not (raw or "").strip():
			continue
		fixed = canonicalize_serial_string(raw)
		if fixed != raw:
			row.serial_no = fixed


def require_serial_for_firearm(doc, method: str | None = None) -> None:
	"""Reject any transaction line where a firearm-class Item has no Serial No
	picked on the line.

	Every firearm is has_serial_no=1, so ERPNext's row.serial_no field is the
	only source of truth (the legacy Item.firearm_serial fallback was removed
	when the Used Firearm path was unified). Item Group membership decides
	"firearm-ness", so a misconfigured Item still cannot smuggle a firearm
	through without a serial.

	Hooked on `validate` of Sales Invoice / Sales Order / Delivery Note /
	POS Invoice.

	Sales Order is exempt: an SO is a pre-order carrier (Create Order, B2B)
	— the gun may not be in the building yet and SO Item has no serial_no
	field at all. The serial is enforced where stock actually leaves:
	Delivery Note / Sales Invoice / POS Invoice — and only at SUBMIT, like
	the 4473 gate: drafts legitimately park serial-less firearm rows (a
	pickup before the cashier assigns the physical gun), and
	no stock moves until submit.
	"""
	if getattr(doc, "doctype", "") == "Sales Order":
		return
	if int(getattr(doc, "docstatus", 0) or 0) != 1:
		return
	rows = getattr(doc, "items", None) or []
	for row in rows:
		if not is_firearm_item(row.item_code):
			continue
		if is_distributor_dropship_row(row):
			# A distributor drop-ship (FDS) gun ships from RSR's dock straight to the
			# buyer's transfer FFL and its serial is reported back on the Distributor
			# Order — there is no serial of OURS to put on the line, and no bound-book
			# entry is made here (H1). Every local firearm row is unaffected: it
			# carries neither flag (see is_distributor_dropship_row).
			continue
		if is_awaiting_procurement_row(doc, row):
			continue
		if (getattr(row, "serial_no", None) or "").strip():
			continue
		frappe.throw(
			_("Firearm item '{0}' (row #{1}) requires a serial number on the line.")
				.format(row.item_code, row.idx),
			title=_("Serial Number Required"),
		)


def require_one_firearm_per_line(doc, method: str | None = None) -> None:
	"""Reject a regulated-firearm line that rings more than one gun.

	Every regulated firearm is unique (has_serial_no=1) and the ENTIRE 4473 /
	A&D pipeline assumes ONE gun per line: the FastBound webhook matches a
	completed 4473's serials back to invoice lines, and each gun needs its own
	4473 + per-serial bound-book disposition. A line with qty>1 — or multiple
	newline-joined serials — silently breaks that: the completed 4473 can't
	match the line and the sale stalls at form_4473_status=Pending (incident
	a past invoice: 2× CZ 75 rung on one line, serial_no "J9940\\n9805C").

	Enforce the invariant at the counter, on EVERY validate (Draft saves too),
	so the malformed line never persists — the cashier splits it while building
	the cart, not after the 4473 already failed to sync. Non-firearm lines (ammo,
	accessories) stack freely; antiques are GCA-exempt and out of scope
	(is_regulated_firearm_item excludes them).

	Hooked on `validate` of POS Invoice — the retail-to-individual counter path
	where the incident occurred. The web-order path books per-unit serial rows
	elsewhere (ffl_woo_sync fulfillment), so it doesn't ring firearms on POS
	lines and is intentionally out of this gate's scope.
	"""
	for row in getattr(doc, "items", None) or []:
		if not is_regulated_firearm_item(row.item_code):
			continue
		serials = split_serials(getattr(row, "serial_no", None))
		qty = flt(getattr(row, "qty", 0))
		if qty > 1 or len(serials) > 1:
			n = max(int(qty) if qty > 0 else 0, len(serials), 2)
			frappe.throw(
				_("Row #{0} ({1}) has {2} firearms on one line. Remove it and add {2} lines, one gun "
					"each, so that each gun gets its own 4473.").format(row.idx, row.item_code, n),
				title=_("One Firearm Per Line"),
			)


def gun_owner(item_code: str, serial: str) -> str | None:
	"""Whose gun this is while it is in the store: the customer a transfer in was received for, or
	the one who left it for repair (gunsmith.ACQUISITION_TYPE). Any other source_customer is a seller."""
	acquisition = open_acquisition(item_code, serial)
	if not acquisition:
		return None
	received_for, source, kind = frappe.db.get_value("FFL Acquisition", acquisition,
		["transfer_for_customer", "source_customer", "transaction_type"])
	return received_for or (source if kind == "Gunsmithing" else None)


def _consignor(item_code: str, serial: str) -> str | None:
	"""Who left this gun here to be sold, by its receipt or the Consignment tick on its Serial No.
	Not its gun_owner: a consigned gun is sold to anybody."""
	acquisition = open_acquisition(item_code, serial)
	source, kind = (frappe.db.get_value("FFL Acquisition", acquisition,
		["source_customer", "transaction_type"]) if acquisition else None) or (None, None)
	return source if is_consignment_acquisition_type(kind) \
		or frappe.db.get_value("Serial No", serial, "is_consignment") else None


def refuse_wrong_gun_on_transfer(doc, method: str | None = None) -> None:
	"""validate (POS Invoice): on a transfer ticket, only a manager lets one customer's gun go home
	with another, or one of the store's own guns leave at $0. Only what this save changes is asked:
	a clerk may finish a ticket a manager started."""
	from ffl_core.custody import is_custody_serial
	from ffl_core.customer_flags import is_manager

	if doc.get("is_return") or not doc.get("is_ffl_transfer") or is_manager():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	lines = before.items if before and before.is_ffl_transfer and before.customer == doc.customer else []
	settled = regulated_firearm_serials(lines)
	settled_free = regulated_firearm_serials([row for row in lines if not flt(row.rate)])
	for row in doc.items:
		for serial in regulated_firearm_serials([row]):
			owner = gun_owner(row.item_code, serial)
			if owner and owner != doc.customer and serial not in settled:
				frappe.throw(
					_("{0} belongs to {1}. Check the gun and the customer, or ask a manager.").format(
						serial, frappe.db.get_value("Customer", owner, "customer_name") or owner),
					title=_("Another customer's gun"))
			if not (owner or flt(row.rate) or serial in settled_free or is_custody_serial(serial)
					or _consignor(row.item_code, serial) == doc.customer):
				frappe.throw(
					_("{0} is a store gun. Sell it on the register, or ask a manager to start this transfer.").format(
						serial), title=_("Store gun"))


def drop_sales_invoice_fields(doc, method: str | None = None) -> None:
	"""before_validate (POS Invoice): a ticket has none of these Sales Invoice fields, so a value on
	one came with the request. Every check that steps aside for a merge, a shipment to an FFL or a
	channel's invoice would believe it."""
	for field in ("is_consolidated", "ffl_destination_ffl", *CHANNEL_INVOICE_FIELDS):
		if doc.get(field) and not doc.meta.has_field(field):
			doc.set(field, None)


def _how_to_clear_4473() -> str:
	"""The 'what do I do about it' half of the gate's refusal, in this store's terms.

	The gate is the same either way — a firearm does not leave without a recorded
	4473 and NICS — but the two configurations clear it by completely different
	actions, and naming the wrong one is how a cashier ends up staring at a button
	that will never arrive.

	The FastBound wording also has to name the way OUT of a dead end: a store that
	has switched FastBound off but not yet switched Paper 4473 Mode on cannot
	satisfy this gate by any counter action at all. Telling it to "wait for the
	webhook" would be advice to wait forever, so the setting to change is in the
	message.
	"""
	if paper_4473_mode():
		return _(
			"Complete the paper form, run the background check, then click Record Paper 4473 on the "
			"payment screen.")
	return _(
		"Click FastBound 4473 and complete the form in FastBound. This order then updates by itself. A "
		"store that keeps paper 4473s turns on Paper 4473 Mode in FFL Settings.")


def require_4473_and_nics_for_firearm_sale(doc, method: str | None = None) -> None:
	"""Reject SI / POS Invoice submissions that move a firearm without 4473 + NICS Proceed.

	Hooked on `validate` of Sales Invoice / POS Invoice (the points where stock
	leaves the building to an individual). Sales Order doesn't trigger this
	check — pre-orders and FFL-to-FFL transfers (dealer portal) don't require
	4473/NICS. The stock-leaving event is what matters.

	**Gate fires only at submit time** (docstatus transitioning to 1). The
	POS hold state — Draft with form_4473_status="Pending" while FastBound
	collects the 4473 — must NOT raise on every Draft save, or the cashier
	can't even build the cart for a firearm sale.

	The doc carries custom fields `form_4473_status` and `nics_status`;
	these are populated by the FastBound integration's webhook handler
	(`ffl_integrations.fastbound.webhook`) once 4473 is signed (form4473.completed)
	and the disposition is committed in FastBound UI (disposition.committed,
	which implies NICS came back Proceed).
	"""
	if not _has_firearm_line(doc):
		return

	# Only block at actual submit — draft saves stay open so the POS hold
	# flow can advance (serial entry, FastBound disposition creation, etc.)
	# before the cashier hits Complete Order.
	if getattr(doc, "docstatus", 0) != 1:
		return

	# Consolidated Sales Invoices roll up POS Invoices that already cleared
	# the gate; the SI doesn't carry form_4473_status itself, so checking
	# it would always fail. Trust the source POS Invoices.
	if getattr(doc, "is_consolidated", 0):
		return

	# Shipped to a destination FFL: the gun is mailed to an FFL where the buyer
	# completes the 4473 + NICS — we don't run that check here. The bound-book
	# exit is recorded as an FFL/Dealer Transfer disposition by
	# dealer_transfer.create_dealer_dispositions. getattr keeps this a no-op on
	# POS Invoice (no such field → retail gate unchanged); applies to both
	# individual and dealer buyers, so it sits ahead of the is_ffl_dealer skip.
	if (getattr(doc, "ffl_destination_ffl", None) or "").strip():
		return

	# FFL-to-FFL transfer: selling a firearm to another licensed dealer is NOT
	# a transfer to a non-licensee, so no 4473 / NICS is required (the bound-book
	# entry is recorded via an FFL Disposition of type FFL/Dealer Transfer). The
	# buyer being an FFL dealer is the signal. Retail sales to individuals go
	# through POS, which carries the 4473/NICS fields and is gated normally.
	customer = getattr(doc, "customer", None)
	if customer and frappe.db.get_value("Customer", customer, "is_ffl_dealer"):
		# ...but not a gun already booked out to the person whose 4473 is on this ticket.
		if getattr(doc, "doctype", None) == "POS Invoice":
			refuse_another_buyers_4473(doc, regulated_firearm_serials(getattr(doc, "items", None)))
		return

	# In-store pickup: a web order whose receiving FFL is our own licence. The
	# buyer collects at the counter and completes a retail 4473 here, so there is
	# no destination FFL to skip on — and a Sales Invoice has no 4473 fields of
	# its own to satisfy the check below. Read the proof where that 4473 records
	# it instead: a committed Retail Sale disposition per serial on this order.
	if getattr(doc, "doctype", None) == "Sales Invoice" and (
			_web_retail_4473_covers(doc) or _gunbroker_pickup_covers(doc) or _is_gunbroker_credit_note(doc)):
		return

	# Counter pickup with a gun ordered to the store (api/counter_pickup): this
	# invoice moves NO stock (update_stock=0 — the gun is not even here yet);
	# it is handed over later on its own POS Invoice, which runs the 4473 and
	# is gated here in full. Both halves are required: the marker alone must
	# not let a stock-moving invoice through.
	if getattr(doc, "doctype", None) == "Sales Invoice" and _is_counter_pickup(doc) \
			and not int(getattr(doc, "update_stock", 0) or 0):
		return

	# Sales Invoice has neither field: a value on one came with the request and proves nothing.
	proof = None if getattr(doc, "doctype", None) == "Sales Invoice" else doc
	form_status = (getattr(proof, "form_4473_status", None) or "").strip()
	nics_status = (getattr(proof, "nics_status", None) or "").strip()

	if form_status != FORM_4473_REQUIRED:
		frappe.throw(
			_("The 4473 of this sale is '{0}'. It must be '{1}' before the firearm can leave. {2}")
				.format(form_status or "(missing)", FORM_4473_REQUIRED, _how_to_clear_4473()),
			title=_("4473 Required"),
		)

	if nics_status not in NICS_PROCEED_STATUSES:
		frappe.throw(
			_("The NICS result of this sale is '{0}'. It must be 'Proceed' before the firearm can leave. {1}")
				.format(nics_status or "(missing)", _how_to_clear_4473()),
			title=_("NICS Proceed Required"),
		)

	# The doc-level flags above can't catch a firearm added — or a serial
	# swapped — AFTER the 4473 completed (the flags stay Completed/Proceed).
	# Verify every firearm serial on a POS Invoice has its OWN committed
	# disposition for THIS order, so each gun clears its own 4473 + NICS.
	if getattr(doc, "doctype", None) == "POS Invoice":
		_require_disposition_coverage(doc)

	_require_no_transfer_refusal(doc)


TRANSFER_REFUSAL_HOOK = "gunshop_firearm_transfer_refusal"


def _require_no_transfer_refusal(doc) -> None:
	"""Ask ``gunshop_firearm_transfer_refusal`` providers, last: only a sale that has already
	cleared this gate's own 4473 + NICS checks reaches them. The first reason stops the submit
	and is shown to staff as it is.

	A provider that fails is logged and counts as no objection. What the law requires is
	checked above and never depends on an extension; a provider adds a store's own second
	look, and its bug must not close the counter."""
	for hook in frappe.get_hooks(TRANSFER_REFUSAL_HOOK):
		try:
			reason = frappe.get_attr(hook)(doc)
		except Exception:
			frappe.log_error(title=f"{TRANSFER_REFUSAL_HOOK} provider failed: {hook}")
			continue
		if reason:
			frappe.throw(str(reason), title=_("Firearm Transfer Stopped"))


def _is_counter_pickup(doc) -> bool:
	"""api/counter_pickup.is_pickup_order — imported late: that module imports
	from this package's neighbours, and the gate must stay importable first."""
	from ffl_core.api.counter_pickup import is_pickup_order
	return is_pickup_order(doc)


def _covered_serials(link: dict, serials) -> set[str]:
	"""The subset of `serials` proved by a committed Retail Sale FFL Disposition
	hanging off the document named in `link`.

	SINGLE SOURCE OF TRUTH for firearm-serial coverage — these criteria live here
	ONCE and are shared by every caller: the POS submit hard-gate
	(_require_disposition_coverage), the web retail gate (_web_retail_4473_covers),
	and the webhook's early mismatch alarm
	(ffl_integrations.fastbound.webhook._alert_invoice_serial_coverage). The alarm
	is just an earlier preview of the gate, and the web and counter paths must
	demand the SAME proof, so the only thing a caller may vary is WHICH document
	the disposition is linked to, and the buyer it must name. Only a Retail Sale disposition (what the webhook
	stamps Completed/Proceed) proves a 4473 for THIS buyer; a non-sale disposition
	carrying those fields off-form must not satisfy any of them.
	"""
	serials = list(serials)
	if not serials:
		return set()
	return set(frappe.get_all(
		"FFL Disposition",
		filters={
			**link,
			"serial": ("in", serials),
			"disposition_type": "Retail Sale",
			"form_4473_status": FORM_4473_REQUIRED,
			"nics_status": ("in", list(NICS_PROCEED_STATUSES)),
			# Submitted only. A draft is not in the bound book yet and a cancelled
			# one has been voided — neither proves a 4473. Without this, cancelling
			# a disposition still let the invoice submit, and a manager's 4473 redo
			# (ffl_integrations.fastbound.pos_4473_recovery.manager_redo_4473) could
			# be undone by the counter's Refresh button reading the voided rows back
			# as coverage.
			"docstatus": 1,
		},
		pluck="serial",
	))


def regulated_firearm_serials(rows) -> list[str]:
	"""Every regulated-firearm serial on these invoice lines — one entry per gun,
	order kept. The one "which guns does this sale need a 4473 for" read shared by
	the submit gate, the web-pickup gate, the webhook's early mismatch alarm and
	the 4473 recovery actions, so they can't drift.

	Reads both line storages: newline-joined ``serial_no`` (qty>1, split by the
	canonical ``split_serials``) and, when that is blank, the v16 Serial and Batch
	Bundle via ``serials_for_line`` — a bundle-only line must not look gun-less.
	getattr, not row.get, so plain-object rows read too. Antiques are GCA-exempt
	and never need a 4473."""
	out: list[str] = []
	for row in rows or []:
		if not is_regulated_firearm_item(row.item_code):
			continue
		serial_no = getattr(row, "serial_no", None)
		if serial_no:
			out.extend(split_serials(serial_no))
		elif getattr(row, "serial_and_batch_bundle", None):
			out.extend(serials_for_line(row))
	return list(dict.fromkeys(out))


def covered_serials_for_invoice(invoice_name: str, serials, customer: str | None = None) -> set[str]:
	"""Coverage proved against a POS Invoice — the counter path. With `customer`, only
	the 4473s that customer filled in count."""
	link = {"linked_pos_invoice": invoice_name}
	if customer:
		link["customer"] = customer
	return _covered_serials(link, serials)


def let_go_of_voided_dispositions(doc, method: str | None = None) -> None:
	"""POS Invoice on_trash: the voided bound-book entries of a draft (Redo 4473) do not keep it alive, or the
	sale that fell through would hold its gun for good. The entry stays, and takes over what the ticket's
	timeline says (the manager's reason is there), since that goes with the ticket. An entry that still
	stands refuses the delete, as any linked record does."""
	if doc.docstatus:
		return
	voided = frappe.get_all("FFL Disposition", filters={"linked_pos_invoice": doc.name, "docstatus": 2}, pluck="name")
	if not voided:
		return
	kept = (doc.get("ffl_merged_into") or "").strip()
	story = [_("Its ticket {0} was merged into {1}.").format(doc.name, kept) if kept
		else _("Its ticket {0} was deleted.").format(doc.name)]
	for note in frappe.get_all("Comment", filters={"reference_doctype": doc.doctype, "reference_name": doc.name,
			"comment_type": "Comment"}, fields=["creation", "comment_email", "content"], order_by="creation"):
		story.append(f"{format_datetime(note.creation)} {escape_html(note.comment_email or '')}: {note.content}")
	for name in voided:
		frappe.get_doc("FFL Disposition", name).add_comment("Comment", "<br>".join(story))
		frappe.db.set_value("FFL Disposition", name, "linked_pos_invoice", None, update_modified=False)


def keep_4473_number(doc, method: str | None = None) -> None:
	"""POS Invoice after_delete: a ticket a 4473 was run on keeps its number out of use. Frappe hands the last
	deleted number out again, and the 4473 records name the ticket: the next sale would take over this one's."""
	if frappe.db.exists("Form 4473 Log", {"pos_invoice": ("like", f"%{doc.name}%")}):
		from ffl_core.api.pos_recycle_bin import _ensure_series_counter
		_ensure_series_counter(doc)


def refuse_another_buyers_4473(doc, serials) -> None:
	"""Stop when a gun on this ticket was cleared for a customer who is no longer on it, and
	name them: the ticket still reads Completed, so staff cannot see why it is refused."""
	others = covered_serials_for_invoice(doc.name, serials) - covered_serials_for_invoice(
		doc.name, serials, customer=getattr(doc, "customer", None))
	if not others:
		return
	buyer = frappe.db.get_value("FFL Disposition", {"linked_pos_invoice": doc.name,
		"serial": ("in", sorted(others)), "disposition_type": "Retail Sale", "docstatus": 1}, "customer")
	buyer = frappe.db.get_value("Customer", buyer, "customer_name") or buyer or _("another customer")
	frappe.throw(
		_("The 4473 on this order was completed for {0}. Put {0} back as the customer, or have a "
			"manager run Redo 4473 for the new one.").format(buyer),
		title=_("4473 for another customer"),
	)


def covered_serials_for_web_order(woo_online_order: str, serials) -> set[str]:
	"""Coverage proved against a Woo Online Order — the in-store pickup path.

	A pickup's 4473 is an ordinary retail 4473 run at the counter, so its proof is
	the same Retail Sale disposition the counter path produces. It just hangs off
	the web order rather than a POS Invoice, because a sale already paid on
	WooCommerce never gets rung up a second time at the register.
	"""
	return _covered_serials({"woo_online_order": woo_online_order}, serials)


def _web_retail_4473_covers(doc) -> bool:
	"""True when every regulated firearm serial on this Sales Invoice is proved by
	a committed Retail Sale disposition on the invoice's own web order.

	Why the gate needs this at all: ``form_4473_status`` / ``nics_status`` are
	custom fields on **POS Invoice** — Sales Invoice carries neither. So for an SI
	the gate could only ever be satisfied by the ``ffl_destination_ffl`` escape,
	i.e. by the gun being mailed to a dealer. An in-store pickup has no destination
	FFL by definition, which left such an order permanently unsubmittable: its
	revenue and its sales-tax liability simply could not be booked (web order
	2026-08-15).

	This does not weaken the gate — it reads the proof where a web retail 4473
	actually records it. That proof is strong: FFL Disposition's
	``_reject_manual_retail_sale`` refuses a hand-made Retail Sale unless it
	carries a FastBound id (so it came from the 4473 webhook) or an audited
	manager override, and :func:`_covered_serials` still demands submitted +
	Completed + Proceed, per serial. A gun added or a serial swapped after the fact
	is uncovered and still blocks the submit.
	"""
	order = (getattr(doc, "woo_online_order", None) or "").strip()
	if not order:
		return False
	needed = set(regulated_firearm_serials(getattr(doc, "items", None)))
	if not needed:
		return False
	return not (needed - covered_serials_for_web_order(order, needed))


def _gunbroker_pickup_covers(doc) -> bool:
	"""A GunBroker order picked up here: its gun left on the order's $0 ticket, by a 4473 whose bound-book
	entry names the order, or as a dealer's. The invoice books the money only
	(ffl_integrations.gunbroker.pickup)."""
	order = (getattr(doc, "gunbroker_order", None) or "").strip()
	if not order or int(getattr(doc, "update_stock", 0) or 0):
		return False
	needed = set(regulated_firearm_serials(getattr(doc, "items", None)))
	left = _covered_serials({"gunbroker_order": order}, needed)
	for ticket in frappe.get_all("POS Invoice", filters={"gunbroker_order": order, "docstatus": 1, "is_return": 0},
			fields=["name", "customer"]):
		if frappe.db.get_value("Customer", ticket.customer, "is_ffl_dealer"):
			left |= set(regulated_firearm_serials(frappe.get_doc("POS Invoice", ticket.name).items))
	return bool(needed) and not needed - left


def _is_gunbroker_credit_note(doc) -> bool:
	"""A credit note on a GunBroker invoice. That invoice books money only, so no gun moves on either."""
	return bool(getattr(doc, "is_return", 0) and not int(getattr(doc, "update_stock", 0) or 0)
		and frappe.db.has_column("Sales Invoice", "gunbroker_order")
		and frappe.db.get_value("Sales Invoice", getattr(doc, "return_against", None) or "", "gunbroker_order"))


def _require_disposition_coverage(doc) -> None:
	"""Reject submit unless every firearm row's serial has a committed FFL
	Disposition (4473 Completed + NICS Proceed) linked to this POS Invoice.

	Closes the bypass where a second firearm is added — or a row's serial, or the
	customer, is changed — after the document-level 4473 status already flipped to
	Completed.
	"""
	# A qty>1 line carries its serials newline-joined — split so each gun is
	# checked for its OWN disposition, never the raw "J9940\n9805C" string.
	needed = set(regulated_firearm_serials(getattr(doc, "items", None)))
	if not needed:
		return

	covered = covered_serials_for_invoice(doc.name, needed, customer=getattr(doc, "customer", None))
	missing = sorted(needed - covered)
	if missing:
		refuse_another_buyers_4473(doc, missing)
		message = _("Serial {0} has no completed 4473 with NICS Proceed on this order. Have a manager run "
			"Redo 4473, then record the paper 4473 for every gun.") if paper_4473_mode() else _(
			"Serial {0} has no completed 4473 with NICS Proceed on this order. Run a new 4473 for it in "
			"FastBound. This order then updates by itself.")
		frappe.throw(message.format(", ".join(missing)), title=_("4473 Coverage Required"))


def _has_firearm_line(doc) -> bool:
	# Regulated firearms only — antiques (GCA-exempt) need no 4473/NICS, so an
	# antique-only sale skips this gate entirely.
	for row in getattr(doc, "items", None) or []:
		if is_regulated_firearm_item(row.item_code):
			return True
	return False
