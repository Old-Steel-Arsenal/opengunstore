"""Shared serial-number extraction for transaction lines.

ERPNext stores a line's serials as either a newline-separated string in
row.serial_no (use_serial_batch_fields=1) or a Serial and Batch Bundle
reference (v16 default). Every consumer of per-line serials — acquisitions on
Purchase Receipt, dealer-transfer dispositions on SI/DN — must handle both,
so the dual-path lives here once.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

import frappe
from frappe import _


# ------------------------------------------------------------ ledger serial vs key
#
# A Serial No's NAME is the POS's internal key for one physical gun. For almost
# every gun it IS the bound-book serial, and nothing below changes that. Two kinds
# of gun can't be named by their serial, because ERPNext names Serial Nos uniquely
# (case-insensitively): guns the bound book records with no serial ("NONE MARKED",
# "NSN", ...) and two different guns that carry the same serial. Those get a TAGGED
# key, "<serial> (FB 01074)" or "<serial> (POS 0003)", and the serial exactly as the
# bound book writes it lives in Serial No.ledger_serial.
#
# Rules every caller relies on:
#   * read the bound-book serial only through ledger_serial()/ledger_serials()/
#     ledger_serial_text() — it falls back to the name, so an untagged gun reads
#     exactly what it always did;
#   * mint a key only through allocate_serial_key();
#   * an untagged gun's name == its ledger serial; a tagged gun's name starts
#     with its ledger serial (cleaned of separator characters) followed by " (".

DEFAULT_PLACEHOLDERS = ("NONE", "NONE MARKED", "NSN", "NO SERIAL", "N/A", "UNKNOWN")
NO_SERIAL_TEXT = "NO SERIAL"
# What the POS itself writes in the bound book for a gun received with no serial number.
NO_SERIAL_LEDGER = "NSN"
# The Gun Control Act has required a serial number on every new firearm since Dec 16, 1968.
_SERIALS_REQUIRED_AFTER = 1968
# Characters a KEY may not carry: ERPNext splits serial text on commas and line
# breaks, "::" separates the Woo/GB SKU, "|" the price-approval key, and the rest
# break desk URLs or Frappe's name validation. An untagged gun keeps its serial as
# its name even when it holds one of the URL-unfriendly ones (it always has); only a
# comma or line break forces a tag, since such a name cannot work at all.
_KEY_UNSAFE = re.compile(r"[,\r\n|#/?%<>]|::")
_NAME_UNSAFE = re.compile(r"[,\r\n<>]")
# lazy: a ledger longer than this is cut in a tagged key (the name column is 140);
# the tag survives, the invariant "key starts with the ledger" then holds for the cut text only.
_KEY_BASE_MAX = 100
_POS_SERIES = "SNTAG-"
# The shape allocate_serial_key gives a tagged key: "<ledger> (FB <number>)" or
# "<ledger> (POS <number>)", the tag last. Only the FB / POS prefix inside the final
# parentheses counts, so a real serial that merely ends in parentheses ("A123 (2)")
# does not look like a key. Case-blind, as typed text may be.
_TAG_SHAPE = re.compile(r"^.*\S \((?:FB|POS) [^()\s][^()]*\)$", re.IGNORECASE)


def _norm(text: str | None) -> str:
	"""Comparison form of a serial: case-folded, dots dropped, runs of space collapsed."""
	return " ".join(str(text or "").replace(".", "").casefold().split())


def same_serial(a: str | None, b: str | None) -> bool:
	"""Two ledger serials name the same number (case and spacing aside)."""
	return " ".join(str(a or "").casefold().split()) == " ".join(str(b or "").casefold().split())


def placeholder_serials() -> set[str]:
	"""Normalised "no serial" spellings: the defaults plus FFL Settings › Serial placeholders."""
	# Meta-guarded: this code is live before `bench migrate` adds the field.
	extra = frappe.db.get_single_value("FFL Settings", "serial_placeholders") \
		if frappe.get_meta("FFL Settings").has_field("serial_placeholders") else None
	words = list(DEFAULT_PLACEHOLDERS) + (extra or "").splitlines()
	return {_norm(w) for w in words if _norm(w)}


def is_placeholder(ledger: str | None) -> bool:
	"""True for a blank serial or one of the bound book's "no serial" spellings."""
	norm = _norm(ledger)
	return not norm or norm in placeholder_serials()


def key_base(ledger: str | None) -> str:
	"""The ledger serial as it may appear at the front of a tagged key."""
	base = " ".join(_KEY_UNSAFE.sub(" ", str(ledger or "")).split())
	return (base or NO_SERIAL_TEXT)[:_KEY_BASE_MAX].strip()


def allocate_serial_key(ledger: str | None, *, fb_item_number: str | None = None,
		force_tag: bool = False) -> str:
	"""The Serial No name for a NEW gun whose bound-book serial is `ledger`.

	The serial itself when it can be one: not a placeholder, no comma or line
	break, `force_tag` not set, and no Serial No already has that name. Otherwise a
	tagged key: "<ledger> (FB <item number>)" when the bound-book item number is
	known (stable across re-imports), else "<ledger> (POS 0001)" from a naming
	series. A tagged key that is somehow taken gets "-2", "-3", ... inside the tag.

	Callers that must NOT tag a collision (the importer meeting an in-stock gun it
	does not know) check existence themselves before calling."""
	raw = str(ledger or "").strip()
	if (raw and not force_tag and not is_placeholder(raw) and not _NAME_UNSAFE.search(raw)
			and not frappe.db.exists("Serial No", raw)):
		return raw
	from frappe.model.naming import getseries

	number = str(fb_item_number or "").strip()
	tag = f"FB {number}" if number else "POS " + getseries(_POS_SERIES, 4)
	base = key_base(raw)
	key, n = f"{base} ({tag})", 1
	while frappe.db.exists("Serial No", key):
		n += 1
		key = f"{base} ({tag}-{n})"
	return key


# A "no serial" word with a few digits or punctuation after it: "NSN0", "NSN-1", "NONE2".
_MADE_UP_TAIL = re.compile(r"^(.*?)[\W_]*\d{0,4}[\W_]*$")


def looks_made_up(text: str | None) -> bool:
	"""`text` is a "no serial" word with a short number after it, as people type to get an unmarked gun past
	is_placeholder. It could still be a real marking, so callers ask; they never refuse for good."""
	text = str(text or "").strip()
	word = _MADE_UP_TAIL.match(text)
	return bool(word and word.group(1)) and not is_placeholder(text) and is_placeholder(word.group(1))


def refuse_made_up_serials(typed: Iterable[str], confirmed: Iterable[str] = ()) -> None:
	"""Refuse serials that look made up for a gun without one, unless confirmed as stamped on the gun
	(or already on file: a gun coming back)."""
	stamped = {str(s or "").strip().casefold() for s in confirmed or ()}
	odd = [s for s in typed if looks_made_up(s) and s.strip().casefold() not in stamped
		and not frappe.db.exists("Serial No", s.strip())]
	if odd:
		frappe.throw(_("{0} looks typed in for a gun without a serial number. If the gun has none, leave the serial "
			"blank and tick No serial number (no_serial). If it is stamped on the gun, confirm it "
			"(confirmed_serials).").format(", ".join(odd)), title=_("Check the Serial Number"))


def extend_bootinfo(bootinfo) -> None:
	"""``frappe.boot.ffl_no_serial_words``: what the receiving screens ask about before they submit."""
	bootinfo.ffl_no_serial_words = sorted(placeholder_serials())


def mint_no_serial_keys(count: int, *, confirmed, year_made=None) -> list[str]:
	"""Keys for `count` guns received with no serial number: the one door every receiving
	screen uses. `confirmed` is the person's explicit yes that the gun was made without one.
	A removed or altered serial is contraband (27 CFR 478.34) and a homemade gun must be
	marked by the licensee before it is booked, so neither may come through here."""
	if not frappe.utils.cint(confirmed):
		frappe.throw(_("Confirm the gun was made without a serial number before 1968. A gun whose serial was "
			"removed or altered, or a homemade gun, can't be received this way."),
			title=_("No Serial Number"))
	if frappe.utils.cint(year_made) > _SERIALS_REQUIRED_AFTER:
		frappe.throw(_("A gun made in {0} must have a serial number.").format(frappe.utils.cint(year_made)),
			title=_("No Serial Number"))
	return [allocate_serial_key(NO_SERIAL_LEDGER) for _i in range(count)]


def register_no_serial_gun(key: str, item_code: str, company: str | None, confirmed_by: str | None = None) -> None:
	"""Create the Serial No of a gun mint_no_serial_keys named, BEFORE its stock receipt: ERPNext
	reuses the row, and every hook of the receipt already reads its bound-book serial. No doc
	events, as in ERPNext's own bulk insert. Rolls back with the receipt."""
	from ffl_core.firearm import audit_trace

	if frappe.db.exists("Serial No", key):
		return
	item = frappe.db.get_value("Item", item_code, ["item_name", "description"], as_dict=True) or frappe._dict()
	frappe.get_doc({"doctype": "Serial No", "name": key, "serial_no": key, "item_code": item_code,
		"item_name": item.item_name, "description": item.description, "company": company, "status": "Inactive",
		"ledger_serial": NO_SERIAL_LEDGER, "no_serial": 1}).db_insert()
	audit_trace("Serial No", key, "Firearm received with no serial number",
		f"Confirmed by {confirmed_by or frappe.session.user}: made without a serial number before 1968; "
		"not removed, altered or homemade.")


def _fields_ready() -> bool:
	"""The Serial No columns exist. This code is live before `bench migrate` adds them
	during a deploy; until then every gun reads as untagged (name = ledger serial)."""
	return frappe.db.has_column("Serial No", "ledger_serial")


def ledger_serial(name: str | None) -> str:
	"""The bound-book serial of one gun — what anything facing a customer, the ATF,
	FastBound or a sales channel must print. Falls back to the name (rows from
	before the field, non-firearm serials, a name with no Serial No)."""
	name = str(name or "").strip()
	if not name or not _fields_ready():
		return name
	return (frappe.db.get_value("Serial No", name, "ledger_serial") or "").strip() or name


def ledger_serials(names: Iterable[str]) -> dict[str, str]:
	"""Bulk ledger_serial: {name: ledger serial} in one query; unknown names map to themselves."""
	wanted = [n for n in dict.fromkeys(str(n or "").strip() for n in names) if n]
	if not wanted or not _fields_ready():
		return {n: n for n in wanted}
	found = dict(frappe.get_all("Serial No", filters={"name": ("in", wanted)},
		fields=["name", "ledger_serial"], as_list=True))
	# The DB matches names case-insensitively; key the answer by the caller's spelling.
	by_fold = {k.casefold(): (v or "").strip() or k for k, v in found.items()}
	return {n: by_fold.get(n.casefold()) or n for n in wanted}


def ledger_serial_text(serial_no_text: str | None, sep: str = ", ") -> str:
	"""A line's serial_no text (one key per line) as bound-book serials joined by `sep`."""
	from ffl_core.utils import split_serials

	keys = split_serials(serial_no_text)
	mapped = ledger_serials(keys)
	return sep.join(mapped.get(k, k) for k in keys)


def looks_like_tagged_key(text: str | None) -> bool:
	"""`text` has the shape of a key allocate_serial_key mints ("NSN (POS 0001)")."""
	return bool(_TAG_SHAPE.match(str(text or "").strip()))


def is_tagged(name: str | None) -> bool:
	"""The gun's name is not its bound-book serial (a no-serial or same-serial gun)."""
	name = str(name or "").strip()
	return bool(name) and not same_serial(name, ledger_serial(name))


def serial_label(name: str | None) -> str:
	"""Staff-facing description that tells same-serial guns apart: the ledger serial
	alone for an ordinary gun, else "<ledger> · <maker> <model> · FB#<number>"."""
	name = str(name or "").strip()
	if not _fields_ready():
		return name
	row = frappe.db.get_value("Serial No", name,
		["ledger_serial", "manufacturer", "model_name", "fastbound_item_number"], as_dict=True) if name else None
	if not row:
		return name
	ledger = (row.ledger_serial or "").strip() or name
	if same_serial(ledger, name):
		return ledger
	parts = [ledger, " ".join(p for p in (row.manufacturer, row.model_name) if p)]
	if row.fastbound_item_number:
		parts.append(f"FB#{row.fastbound_item_number}")
	return " · ".join(p for p in parts if p)


_RESOLVE_FIELDS = ["name", "ledger_serial", "item_code", "status", "warehouse",
	"fastbound_item_id", "fastbound_item_number", "no_serial"]


def resolve_serial(text: str | None, *, item_code: str | None = None,
		status: str | None = "Active") -> list[dict]:
	"""A serial a person or another system typed → every gun it may mean.

	A tagged key names one gun outright (fast path). Otherwise the answer is every
	Serial No whose ledger serial matches (case and spacing aside), plus the gun
	NAMED by the text when its ledger serial is not stamped yet. Callers decide:
	one → that gun, several → ask, none → not found. Never pick the first of many.

	Returns:
	    [{name, ledger_serial, label, item_code, status, warehouse,
	      fastbound_item_id, fastbound_item_number, no_serial}]
	"""
	text = str(text or "").strip()
	if not text or not _fields_ready():
		return []
	filters: dict = {}
	if item_code:
		filters["item_code"] = item_code
	if status:
		filters["status"] = status

	exact = frappe.db.get_value("Serial No", text, _RESOLVE_FIELDS, as_dict=True)
	if exact and not same_serial(exact.name, (exact.ledger_serial or "").strip() or exact.name):
		rows = [exact]
	else:
		spaced = " ".join(text.split())
		rows = frappe.get_all("Serial No", fields=_RESOLVE_FIELDS,
			filters={**filters, "ledger_serial": ("in", list({text, spaced}))}, order_by="creation asc")
		if exact and exact.name not in {r.name for r in rows}:
			rows.append(exact)
	out = []
	for r in rows:
		if item_code and r.item_code != item_code:
			continue
		if status and r.status != status:
			continue
		r = dict(r)
		r["ledger_serial"] = (r.get("ledger_serial") or "").strip() or r["name"]
		r["label"] = serial_label(r["name"])
		out.append(r)
	return out


def known_by_serial(name: str | None) -> bool:
	"""The gun's bound-book serial is its own number, so another system may be asked for the gun by it.
	False for a gun with no serial ("NSN" may be any of them) and for one sharing its serial: those are
	found only by their FastBound item id or by their key."""
	ledger = ledger_serial(name)
	return not is_placeholder(ledger) and same_serial(name, ledger) and not (_fields_ready() and frappe.db.exists(
		"Serial No", {"ledger_serial": ledger, "name": ("!=", str(name or "").strip())}))


def match_typed_serial(text: str | None, item_code: str | None) -> tuple[str, list[str]]:
	"""The in-stock gun of `item_code` a person or a sales channel names by its serial:
	(its Serial No name, []), or ("", [names]) when several carry that serial. Text that matches
	none comes back as it is, for the caller's own "not on file" answer."""
	text = str(text or "").strip()
	if not text or not _fields_ready():
		return text, []
	rows = frappe.get_all("Serial No", fields=["name", "ledger_serial"], order_by="creation asc, name asc",
		filters={"status": "Active", **({"item_code": item_code} if item_code else {})},
		or_filters={"name": text, "ledger_serial": ("in", list({text, " ".join(text.split())}))})
	names = [r.name for r in rows]
	if len(names) > 1:
		return "", names
	return (names[0] if names and names[0].casefold() != text.casefold() else text), []


def print_ledger_serials(doc, method: str | None = None, settings=None) -> None:
	"""before_print hook: a printed, PDF'd or emailed document shows bound-book serials. Only the
	copy being rendered changes; the keys stay on the saved document."""
	for row in doc.get("items") or []:
		if row.get("serial_no"):
			row.serial_no = ledger_serial_text(row.serial_no, "\n")
	if doc.get("serial"):
		doc.serial = ledger_serial(doc.serial)
	if doc.get("serials"):
		doc.serials = ledger_serial_text(doc.serials.replace(", ", "\n"))


# GunBroker takes a SKU of 50 characters and the WooCommerce plugin a serial of 50; "::" is two of them.
LISTING_KEY_MAX = 48


def listing_block_reason(serial_no: str | None) -> str | None:
	"""Why a gun cannot be listed on a sales channel, or None. Tagged guns only: the key links the
	listing back to the gun, so a longer one than the channels keep would lose it."""
	if len(serial_no or "") <= LISTING_KEY_MAX or not is_tagged(serial_no):
		return None
	return _("{0} is over {1} characters, longer than the sales channels keep. Sell it at the counter.").format(
		serial_no, LISTING_KEY_MAX)


def only_active_serial(item_code: str | None) -> str | None:
	"""The Item's Serial No when it has exactly ONE Active serial, else None.

	The A&D auto-fill rule shared by FFL Acquisition and FFL Disposition: a
	blank serial on a single-gun Item is stamped server-side too (defence in
	depth for REST/script callers that bypass the form's auto-pick)."""
	if not item_code:
		return None
	active = frappe.get_all(
		"Serial No",
		filters={"item_code": item_code, "status": "Active"},
		pluck="name", limit=2,
	)
	return active[0] if len(active) == 1 else None


def serials_for_line(row) -> list[str]:
	# Legacy path: newline-separated string in row.serial_no
	if row.get("serial_no"):
		return [s.strip() for s in (row.serial_no or "").splitlines() if s.strip()]

	# v16 Bundle path
	if row.get("serial_and_batch_bundle"):
		bundle = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
		return [e.serial_no for e in bundle.entries if e.serial_no]

	return []


def serials_for_lines(rows) -> list[list[str]]:
	"""``serials_for_line`` for many rows, with ONE query for all their bundles —
	a report over years of v16 lines must not get_doc each bundle. Same answer
	per row, in input order; a bundle that no longer exists reads as no serials."""
	bundles = {r.get("serial_and_batch_bundle") for r in rows
		if not r.get("serial_no") and r.get("serial_and_batch_bundle")}
	by_bundle: dict[str, list[str]] = {}
	if bundles:
		for parent, serial in frappe.db.sql("""
				select parent, serial_no from `tabSerial and Batch Entry`
				where parent in %(bundles)s and ifnull(serial_no, '') != ''
				order by parent, idx""", {"bundles": tuple(bundles)}):
			by_bundle.setdefault(parent, []).append(serial)
	return [serials_for_line(r) if r.get("serial_no")
		else by_bundle.get(r.get("serial_and_batch_bundle") or "", []) for r in rows]


def repoint_serial_text(old: str, new: str) -> None:
	"""Follow a renamed Serial No into the documents that keep its serial as text: rename_doc moves Links only.
	Call right after the rename, in the same transaction (FFL Acquisition stays with the caller)."""
	from ffl_core.ffl_core.doctype.inventory_count_entry.inventory_count_entry import serial_key

	for doctype in ("Purchase Receipt Item", "Stock Entry Detail"):  # one serial per line
		for name, text in frappe.db.sql(f"select name, serial_no from `tab{doctype}` where instr(serial_no, %s)", old):
			lines = [new if s.strip().casefold() == old.casefold() else s for s in text.splitlines()]
			frappe.db.set_value(doctype, name, "serial_no", "\n".join(lines), update_modified=False)
	for doctype, field in (("Cash Drawer Entry", "serial"), ("Storage Move", "serial_no")):
		frappe.db.set_value(doctype, {field: old}, field, new, update_modified=False)
	for name, count in frappe.db.sql("""
			select e.name, e.inventory_count from `tabInventory Count Entry` e
			join `tabInventory Count` c on c.name = e.inventory_count
			where c.status = 'Open' and e.kind = 'serial' and e.serial_no = %s""", old):
		key = serial_key(count, new)
		if frappe.db.exists("Inventory Count Entry", {"serial_key": key}):  # counted under both
			frappe.db.delete("Inventory Count Entry", {"name": name})
		else:
			frappe.db.set_value("Inventory Count Entry", name, {"serial_no": new, "serial_key": key},
				update_modified=False)


def receipts_of(serial: str) -> list:
	"""The gun's standing receipts — submitted Purchase Receipts that took it IN,
	not purchase returns nor a receipt's rejected guns — latest first, each with
	the row (voucher_detail_no) and its posting_datetime. Read off the Serial and
	Batch Bundles, which every submitted receipt row carries whatever its serial
	storage."""
	return frappe.db.sql("""
		select b.voucher_no, b.voucher_detail_no, b.posting_datetime
		from `tabSerial and Batch Bundle` b
		join `tabSerial and Batch Entry` e on e.parent = b.name
		where e.serial_no = %s and b.voucher_type = 'Purchase Receipt'
			and b.type_of_transaction = 'Inward' and b.is_rejected = 0
			and b.docstatus = 1 and b.is_cancelled = 0
		order by b.posting_datetime desc, b.creation desc""", serial, as_dict=True)


def receipt_serials(receipt: str) -> dict[str, str]:
	"""Every serial a receipt took in (its rejected guns aside) → its item code,
	the receipt standing or cancelled: a cancel marks the row's bundle cancelled
	and unlinks it from the row (StockController.delete_auto_created_batches),
	but the bundle keeps its voucher and its entries."""
	return dict(frappe.db.sql("""
		select e.serial_no, b.item_code
		from `tabSerial and Batch Bundle` b
		join `tabSerial and Batch Entry` e on e.parent = b.name
		where b.voucher_type = 'Purchase Receipt' and b.voucher_no = %s
			and b.type_of_transaction = 'Inward' and b.is_rejected = 0
			and ifnull(e.serial_no, '') != ''""", receipt))
