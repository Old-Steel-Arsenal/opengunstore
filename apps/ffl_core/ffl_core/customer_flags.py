"""The counter's view of a customer: flags panel, ban gate, ID scan lookup, duplicates.

Built on the profile fields from ``setup/customer_profile.py`` (status, alerts,
ID documents, family; rules in ``customer_profile.py``):

* **Flags** — :func:`get_customer_flags` is what the shared counter panel
  (``public/js/customer_flags.js``) shows when a customer is picked on the POS,
  Create Order, a trade-in or Receive Goods: status, active alerts, tags, family,
  IDs that expire within :data:`ID_EXPIRY_WARN_DAYS`, and where the customer
  stands with the agreements shown on the panel (``agreements.counter_panel_rows``).
  Never an ID number.
* **Ban gate** — a Banned customer cannot be sold to at the counter.
  :func:`refuse_banned_customer` runs on POS Invoice, Sales Invoice and Sales
  Order ``validate`` and refuses a NEW document for a Banned customer (or an
  existing draft switched to one) unless a manager has opened a window with
  :func:`override_customer_ban` (:data:`OVERRIDE_MINUTES`). A document created
  under the window keeps going after it closes — a card charged on a held draft
  must still be able to complete. Left alone on purpose (user decision): returns,
  POS consolidation invoices and channel mirrors (web / GunBroker sales booked
  after the goods left — :mod:`ffl_core.compliance.channel_invoice`), and every
  FFL Disposition (the bound book records what happened; the sale is decided
  upstream). Web orders from a Banned buyer are marked on the Pending Order page
  instead (:func:`banned_order_rows`).
* **Who may ban** — only a manager (``CUSTOMER_MANAGER_ROLES``) may set or lift
  Banned or edit a Banned customer's reason; the override fields are written by
  :func:`override_customer_ban` alone (:func:`guard_ban_fields`, called from
  ``customer_profile.validate_customer``).
* **ID scan** — :func:`find_customers_by_id_number`: a licence scanned at the
  register finds the customer holding that ID number (only while the store keeps
  ID numbers, FFL Settings → Store Customer ID Numbers).
  :func:`apply_id_scan` then brings that customer's ID documents and address up
  to the ID in hand (a renewed licence, a move).
* **Duplicates** — :func:`find_possible_duplicates`: before a new customer is
  saved, the customers already holding the same email, phone or ID number.
"""
from __future__ import annotations

import re
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_days, escape_html, get_datetime, getdate, now_datetime, nowdate

from ffl_core.agreements import counter_panel_rows
from ffl_core.compliance.channel_invoice import is_channel_mirrored_invoice
from ffl_core.customer_profile import ACTIVE, BANNED, find_customer_by_email, find_customer_by_gb_id
from ffl_core.feature_gate import customer_id_numbers_enabled
from ffl_core.roles import CUSTOMER_MANAGER_ROLES

OVERRIDE_MINUTES = 30
ID_EXPIRY_WARN_DAYS = 30
_MAX_MATCHES = 5


def is_manager() -> bool:
	return bool(set(frappe.get_roles()) & set(CUSTOMER_MANAGER_ROLES))


def ban_window_open(row) -> bool:
	"""Whether a manager's override is still open for this customer row/doc."""
	until = row.get("ban_override_until")
	return bool(until) and get_datetime(until) > now_datetime()


def is_blocked(customer: str | None) -> bool:
	"""True when *customer* is Banned and no manager override is open."""
	if not customer:
		return False
	row = frappe.db.get_value("Customer", customer,
		["customer_status", "ban_override_until"], as_dict=True)
	return bool(row) and row.customer_status == BANNED and not ban_window_open(row)


# ---------------------------------------------------------------- doc events


def guard_ban_fields(doc) -> None:
	"""Customer.validate: Banned is a manager's call; the override fields are not editable.

	A clerk who can edit a Customer must not be able to lift a ban (or ban someone)
	or open an override window by saving the form or calling REST. The override
	fields always keep their stored value on a save (only
	:func:`override_customer_ban` writes them); changing to or from Banned, or a
	Banned customer's reason, needs a manager (Administrator holds every role).
	"""
	before = None if doc.is_new() else doc.get_doc_before_save()
	# Put back whatever is stored: a form loaded before an override was opened
	# would otherwise erase it on save (the override does not bump `modified`).
	for field in ("ban_override_until", "ban_override_by"):
		doc.set(field, before.get(field) if before else None)
	if is_manager():
		return
	was = before.get("customer_status") if before else None
	now = doc.get("customer_status")
	if BANNED in (was, now) and was != now:
		frappe.throw(_("Only a manager (Sales Manager) can mark a customer as Banned or lift a "
			"ban."), frappe.PermissionError, title=_("Manager required"))
	if was == BANNED and now == BANNED and \
			(doc.get("status_reason") or "") != (before.get("status_reason") or ""):
		frappe.throw(_("Only a manager (Sales Manager) can change a Banned customer's reason."),
			frappe.PermissionError, title=_("Manager required"))


def refuse_banned_customer(doc, method=None) -> None:
	"""POS Invoice / Sales Invoice / Sales Order validate: no counter sale to a Banned customer.

	Checked when the document is new or its customer changed; see the module
	docstring for what is left alone and why.
	"""
	customer = doc.get("customer")
	if not customer or doc.get("is_return") or doc.get("is_consolidated"):
		return
	if frappe.flags.in_import or frappe.flags.in_patch or frappe.flags.in_migrate:
		return
	if is_channel_mirrored_invoice(doc):
		# Booked after the goods left, so never refused; leave a note on the buyer.
		if doc.is_new() and frappe.db.get_value("Customer", customer, "customer_status") == BANNED:
			ref = doc.get("woo_online_order") or doc.get("gunbroker_order")
			frappe.get_doc("Customer", customer).add_comment("Comment", _(
				"Online order {0} was booked to this customer while Banned.").format(escape_html(ref)))
		return
	if not doc.is_new():
		before = doc.get_doc_before_save()
		if before and before.get("customer") == customer:
			return
	if is_blocked(customer):
		name = frappe.db.get_value("Customer", customer, "customer_name") or customer
		frappe.throw(_("{0} is Banned. A manager must open an override first: pick the "
			"customer on a counter screen (register or Create Order) and choose Override ban "
			"(30 min), then save this {1} again.").format(
			frappe.bold(escape_html(name)), _(doc.doctype)), title=_("Banned customer"))


# ------------------------------------------------------------------ endpoints


@frappe.whitelist()
def get_customer_flags(customer: str) -> dict:
	"""What the counter panel shows when this customer is picked.

	Args:
	    customer: Customer name (document id).

	Returns:
	    {"name", "customer_name", "status", "status_reason" (only when not Active),
	    "banned": Banned with no open override, "override_until": end of an open
	    manager override or None, "can_override": whether the caller may override,
	    "alerts": [{"message", "created_by", "created_on"}] (active ones, oldest
	    first), "tags": [str], "family": {"primary": {"name", "customer_name"} or
	    None, "relationship", "members": int}, "ids": [{"id_type", "expiry_date",
	    "expired": bool}] for ID documents expired or expiring within 30 days,
	    "agreements": [{"template", "state", "expires_on", "agreement"}] for each
	    active Agreement Template shown on the counter panel — state is signed,
	    expiring (within 30 days), expired, pending or missing, "membership": the member badge
	    (``membership_benefits.membership_badge``: {"text", "memberships"}) or None}.
	    Never carries an ID number or date of birth.
	"""
	from ffl_core.membership_benefits import membership_badge

	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	doc = frappe.get_doc("Customer", customer)
	status = doc.get("customer_status") or ACTIVE
	window = status == BANNED and ban_window_open(doc)
	primary = None
	if doc.get("primary_customer"):
		primary = {"name": doc.primary_customer, "customer_name": frappe.db.get_value(
			"Customer", doc.primary_customer, "customer_name")}
	return {
		"name": doc.name,
		"customer_name": doc.customer_name,
		"status": status,
		"status_reason": (doc.get("status_reason") or "") if status != ACTIVE else "",
		"banned": status == BANNED and not window,
		"override_until": str(doc.ban_override_until) if window else None,
		"can_override": is_manager(),
		"alerts": [{"message": a.message, "created_by": a.created_by,
			"created_on": str(a.created_on or "")}
			for a in doc.get("customer_alerts") or [] if a.active and (a.message or "").strip()],
		"tags": [t for t in (doc.get("_user_tags") or "").split(",") if t.strip()],
		"family": {"primary": primary,
			"relationship": doc.get("relationship") if primary else None,
			"members": frappe.db.count("Customer", {"primary_customer": doc.name})},
		"ids": expiring_ids(doc.get("customer_ids") or []),
		"agreements": counter_panel_rows(doc.name),
		"membership": membership_badge(doc.name),
	}


def expiring_ids(rows, today=None) -> list[dict]:
	"""ID documents already expired or expiring within ``ID_EXPIRY_WARN_DAYS``."""
	today = getdate(today or nowdate())
	horizon = getdate(add_days(today, ID_EXPIRY_WARN_DAYS))
	out = []
	for row in rows:
		if not row.get("expiry_date"):
			continue
		expiry = getdate(row.expiry_date)
		if expiry <= horizon:
			out.append({"id_type": row.id_type, "expiry_date": str(expiry), "expired": expiry < today})
	return out


@frappe.whitelist(methods=["POST"])
def override_customer_ban(customer: str, reason: str) -> dict:
	"""Manager lets a Banned customer be served for the next 30 minutes.

	Opens the window every counter screen and the server-side sale gate read
	(``ban_override_until`` / ``ban_override_by``) and records who and why on the
	customer's timeline. The customer stays Banned.

	Args:
	    customer: Customer name (document id); must be Banned.
	    reason: Why the sale is allowed (required, kept on the timeline).

	Returns:
	    {"customer": name, "override_until": the window's end, "by": the manager}.
	"""
	frappe.only_for(CUSTOMER_MANAGER_ROLES)
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Enter a reason for serving this Banned customer."), title=_("Reason required"))
	status = frappe.db.get_value("Customer", customer, "customer_status")
	if status is None:
		frappe.throw(_("Customer {0} not found.").format(escape_html(customer)), frappe.DoesNotExistError)
	if status != BANNED:
		frappe.throw(_("{0} is not Banned.").format(escape_html(customer)))
	until = now_datetime() + timedelta(minutes=OVERRIDE_MINUTES)
	# db.set_value, not save: no validate (guard_ban_fields refuses these fields
	# on a save), no modified bump on the customer.
	frappe.db.set_value("Customer", customer, {"ban_override_until": until,
		"ban_override_by": frappe.session.user}, update_modified=False)
	frappe.get_doc("Customer", customer).add_comment("Comment", _(
		"Ban overridden by {0} until {1}: {2}").format(escape_html(frappe.session.user),
		until.strftime("%Y-%m-%d %H:%M"), escape_html(reason)))
	return {"customer": customer, "override_until": str(until), "by": frappe.session.user}


def _id_key(value: str | None) -> str:
	"""An ID number compared without case, spaces or dashes."""
	return re.sub(r"[\s\-]", "", (value or "")).upper()


@frappe.whitelist()
def find_customers_by_id_number(id_number: str) -> list[dict]:
	"""Customers holding this ID number (a licence scanned at the register).

	Only while FFL Settings → Store Customer ID Numbers is on (otherwise none are
	stored, and the answer is an empty list). Compared without case, spaces or dashes.

	Args:
	    id_number: The number read from the ID.

	Returns:
	    [{"name", "customer_name", "customer_status"}], at most 5.
	"""
	frappe.has_permission("Customer", "read", throw=True)
	key = _id_key(id_number)
	if not key or not customer_id_numbers_enabled():
		return []
	# lazy: REPLACE() in the WHERE scans every ID row (fine at 140k customers, a
	# few ms); normalise on save + index id_number if it ever shows up in a profile.
	names = frappe.db.sql("""select distinct parent from `tabCustomer ID Document`
		where parenttype = 'Customer' and parentfield = 'customer_ids'
		and upper(replace(replace(id_number, ' ', ''), '-', '')) = %s
		limit %s""", (key, _MAX_MATCHES), pluck=True)
	return _customer_rows(names)


# Scan key for the number, scan key for its expiry → the customer_ids row of that type.
_SCANNED_ROWS = (("Driver License", "idNumber", "expiry"), ("CCW", "carryNumber", "carryExpiry"))
_SCANNED_GENDERS = ("Male", "Female")


@frappe.whitelist(methods=["POST"])
def apply_id_scan(customer: str, scan: dict | str, force: bool | int | str = False) -> dict:
	"""Bring an existing customer's ID documents and address up to the ID just scanned.

	For a customer who renewed or replaced an ID, or moved. Nothing is written while FFL
	Settings → Store Customer ID Numbers is off, for a customer who is not an Individual, or
	when the ID is someone else's (unless ``force``): another first + last name, or another
	date of birth than the one on file (a parent and child can share a name).

	* ID documents: the Driver License row from ``idNumber`` / ``expiry`` and the CCW row from
	  ``carryNumber`` / ``carryExpiry``. A row of that type is updated in place (the one with
	  the same number, else the only one); otherwise a row is added. An expiry the scan does
	  not carry leaves the stored one alone, unless the number changed.
	* Date of birth and gender: filled when empty, never overwritten.
	* Address: when the ID's street and ZIP are not the primary address (an ID whose ZIP did
	  not read changes nothing). An address the customer already has under that street and
	  ZIP becomes the primary one. Otherwise the primary address is changed in place when
	  only this customer uses it; a shared one is left alone and a new primary address is
	  made. The old address goes on the customer's timeline.

	Args:
	    customer: Customer name (document id).
	    scan: What ``ffl.aamva.parse(raw, {ids: true})`` returned in the browser: first, last,
	        address1, address2, city, state, zip, country, idNumber, dob, expiry, gender and,
	        for a licence to carry, carryNumber, carryExpiry.
	    force: Write although the name or date of birth on the ID differs from the customer's.

	Returns:
	    {"changed": [str]} naming what was written ("Driver License", "CCW", "Date of Birth",
	    "Gender", "Address"; empty when the record already matched), or {"changed": [],
	    "mismatch": {"on_id": str, "customer": str}} (each a name, with "(born YYYY-MM-DD)" when
	    the dates of birth differ) when the ID is someone else's and nothing was written, or
	    {"changed": [], "skipped": "not_individual" | "ids_off"} for a Company / Partnership
	    customer, or while the store keeps no ID numbers.
	"""
	frappe.has_permission("Customer", "write", doc=customer, throw=True)
	scan = frappe.parse_json(scan) or {}
	if not customer_id_numbers_enabled():
		return {"changed": [], "skipped": "ids_off"}
	doc = frappe.get_doc("Customer", customer)
	if doc.customer_type != "Individual":
		return {"changed": [], "skipped": "not_individual"}
	text = lambda key: str(scan.get(key) or "").strip()  # noqa: E731
	born, on_file = _scan_date(text("dob")), str(doc.get("date_of_birth") or "")
	other_birth = bool(born and on_file and born != on_file)
	if not frappe.utils.cint(force) and (other_birth or _name_key(text("first"), text("last")) != _name_key(
			doc.get("ffl_first_name"), doc.get("ffl_last_name"))):
		who = lambda name, date: name + (f" (born {date})" if other_birth else "")  # noqa: E731
		return {"changed": [], "mismatch": {
			"on_id": who(" ".join(filter(None, [text("first"), text("last")])), born),
			"customer": who(doc.customer_name, on_file)}}

	changed = []
	for id_type, number_key, expiry_key in _SCANNED_ROWS:
		number, expiry = text(number_key), _scan_date(text(expiry_key))
		if not number:
			continue
		rows = [r for r in doc.get("customer_ids") or [] if r.id_type == id_type]
		row = next((r for r in rows if _id_key(r.id_number) == _id_key(number)), None) \
			or (rows[0] if len(rows) == 1 else None)
		if not row:
			doc.append("customer_ids", {"id_type": id_type, "id_number": number, "expiry_date": expiry})
			changed.append(id_type)
			continue
		same = _id_key(row.id_number) == _id_key(number)
		expiry = expiry or (row.expiry_date if same else None)
		if same and str(expiry or "") == str(row.expiry_date or ""):
			continue
		if not same:
			row.id_number = number
		row.expiry_date = expiry
		changed.append(id_type)
	if not doc.get("date_of_birth") and _scan_date(text("dob")):
		doc.date_of_birth = _scan_date(text("dob"))
		changed.append("Date of Birth")
	if not doc.get("gender") and text("gender") in _SCANNED_GENDERS and frappe.db.exists("Gender", text("gender")):
		doc.gender = text("gender")
		changed.append("Gender")
	if changed:
		doc.save()
	if _apply_scanned_address(doc, {key: text(key) for key in ("address1", "address2", "city", "state", "zip")}):
		changed.append("Address")
	return {"changed": changed}


def _name_key(first: str | None, last: str | None) -> str:
	return re.sub(r"[^a-z]", "", f"{first or ''}{last or ''}".lower())


def _scan_date(value: str) -> str | None:
	"""A YYYY-MM-DD date from the scan, or None for anything else."""
	if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
		return None
	try:
		return str(getdate(value))
	except Exception:
		return None


def _address_key(line1: str | None, zip_code: str | None) -> str:
	"""Street line + five-digit ZIP, compared without case, spaces or punctuation."""
	return re.sub(r"[^a-z0-9|]", "", f"{line1 or ''}|{(zip_code or '')[:5]}".lower())


def _apply_scanned_address(doc, on_id: dict) -> bool:
	"""Make the address on the ID the customer's primary address; True when one was written."""
	if not on_id["address1"] or not on_id["city"] or not on_id["zip"]:
		return False
	fields = ["address_line1", "address_line2", "city", "state", "pincode"]
	wanted = _address_key(on_id["address1"], on_id["zip"])
	primary = doc.get("customer_primary_address")
	current = frappe.db.get_value("Address", primary, fields, as_dict=True) if primary else None
	if current and _address_key(current.address_line1, current.pincode) == wanted:
		return False
	# Already theirs under another record (a web order's billing address, never made primary).
	for row in frappe.get_all("Address", filters=[["Dynamic Link", "link_doctype", "=", "Customer"],
			["Dynamic Link", "link_name", "=", doc.name], ["disabled", "=", 0]],
			fields=["name", "address_line1", "pincode"], order_by="is_primary_address desc, creation asc"):
		if row.name != primary and _address_key(row.address_line1, row.pincode) == wanted:
			return _make_primary(doc, row.name, current, fields)
	values = {"address_line1": on_id["address1"], "address_line2": on_id["address2"] or None,
		"city": on_id["city"], "state": on_id["state"] or None, "pincode": on_id["zip"] or None}
	if primary and not _is_shared(primary):
		address = frappe.get_doc("Address", primary)
		address.update(values)
	else:
		address = frappe.new_doc("Address")
		# Not flagged here: Address.validate would unflag the old primary even when it is shared;
		# _make_primary sets the flag.
		address.update({**values, "address_title": doc.customer_name, "address_type": "Billing",
			"country": "United States"})
		address.append("links", {"link_doctype": "Customer", "link_name": doc.name})
	# The caller's write permission on the Customer is the gate (checked in apply_id_scan).
	address.flags.ignore_permissions = True
	address.save()
	return _make_primary(doc, address.name, current, fields)


def _is_shared(address: str) -> bool:
	"""True when the Address is linked to anything besides one party."""
	return frappe.db.count("Dynamic Link", {"parenttype": "Address", "parent": address}) > 1


def _make_primary(doc, address: str, was: dict | None, fields: list[str]) -> bool:
	"""Point the customer at *address*, make it their one flagged address and note on the
	timeline what the address was.

	``is_primary_address`` sits on the Address, so it is primary for everyone linked to it.
	The customer's other flagged addresses are unflagged only when nobody else uses them; a
	shared one keeps its flag because it may still be another customer's primary. (Writes
	the flag with ``db.set_value``: ``Address.validate`` would unflag one of the customer's
	flagged addresses, shared or not.)
	"""
	from frappe.contacts.doctype.address.address import render_address

	for other in frappe.get_all("Address", pluck="name", filters=[
			["Dynamic Link", "link_doctype", "=", "Customer"], ["Dynamic Link", "link_name", "=", doc.name],
			["is_primary_address", "=", 1], ["name", "!=", address]]):
		if not _is_shared(other):
			frappe.db.set_value("Address", other, "is_primary_address", 0)
	frappe.db.set_value("Address", address, "is_primary_address", 1)
	if address != doc.get("customer_primary_address"):
		doc.db_set({"customer_primary_address": address,
			"primary_address": render_address(address, check_permissions=False)})
	line = lambda a: escape_html(", ".join(filter(None, [a.get(f) for f in fields])))  # noqa: E731
	now = frappe.db.get_value("Address", address, fields, as_dict=True)
	doc.add_comment("Comment", _("ID scan: address changed from {0} to {1}.").format(line(was), line(now))
		if was else _("ID scan: address set to {0}.").format(line(now)))
	return True


@frappe.whitelist()
def find_customers_by_scan(first: str | None = None, last: str | None = None,
		id_number: str | None = None) -> list[dict]:
	"""Customers a scanned licence may belong to (the gunsmith work order's Scan ID): by
	its number (only while ID numbers are stored, as :func:`find_customers_by_id_number`),
	then by first + last name. A name match is only a guess, so the caller lets the clerk
	pick; a number match is the person.

	Args:
	    first: First name read from the ID.
	    last: Last name read from the ID.
	    id_number: The licence number read from the ID, if any.

	Returns:
	    [{"name", "customer_name", "customer_status", "address": primary address on one
	    line, "by_id": matched on the ID number}], at most 5.
	"""
	from ffl_core.api.trade_in import customer_address_line

	frappe.has_permission("Customer", "read", throw=True)
	by_id = [r.name for r in find_customers_by_id_number(id_number)] if id_number else []
	names = list(dict.fromkeys(by_id + find_customers_by_name(first, last)))[:_MAX_MATCHES]
	rows = _customer_rows(names)
	for r in rows:
		r["address"] = customer_address_line(r.name)
		r["by_id"] = r.name in by_id
	return rows


def find_customers_by_name(first: str | None, last: str | None, full_name: bool = False) -> list[str]:
	"""Enabled customers with this first + last name (``ffl_first_name`` / ``ffl_last_name``), at
	most 5. With ``full_name``, also those whose ``customer_name`` is the first name, any middle
	words, then the last name, however spaced: customers made before the name fields leave them
	empty. A name match is only a guess; the caller lets someone confirm it."""
	first, last = (first or "").strip(), (last or "").strip()
	if not (first and last):
		return []
	names = frappe.get_all("Customer", pluck="name", limit=_MAX_MATCHES, order_by="modified desc",
		filters={"ffl_first_name": first, "ffl_last_name": last, "disabled": 0})
	if full_name:
		like = lambda s: s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")  # noqa: E731
		# A prefix LIKE on the indexed customer_name, then the words checked here.
		for row in frappe.get_all("Customer", fields=["name", "customer_name"], order_by="modified desc",
				filters={"customer_name": ("like", f"{like(first)} %{like(last)}"), "disabled": 0}):
			words = row.customer_name.lower().split()
			if words[0] == first.lower() and words[-1] == last.lower() and row.name not in names:
				names.append(row.name)
	return names[:_MAX_MATCHES]


def _phone_key(value: str | None) -> str:
	"""The last 10 digits of a phone number (drops +1, punctuation)."""
	digits = re.sub(r"\D", "", value or "")
	return digits[-10:] if len(digits) >= 7 else ""


@frappe.whitelist()
def find_possible_duplicates(email: str | None = None, phone: str | None = None,
		id_number: str | None = None) -> list[dict]:
	"""Existing customers a new one may duplicate, for the New Customer dialog.

	Matches the customer's email (or an email merged into it), mobile number
	(last 10 digits) and — while the store keeps ID numbers — an ID number.

	Args:
	    email: Email typed in the dialog.
	    phone: Mobile number typed in the dialog.
	    id_number: Driver licence number from a scan (ignored when ID numbers are off).

	Returns:
	    [{"name", "customer_name", "customer_status", "matched": ["email" | "phone" |
	    "id_number"]}], at most 5.
	"""
	frappe.has_permission("Customer", "read", throw=True)
	matched: dict[str, list[str]] = {}

	def add(names, why):
		for n in names:
			matched.setdefault(n, [])
			if why not in matched[n]:
				matched[n].append(why)

	email = (email or "").strip()
	if email:
		hit = find_customer_by_email(email)
		if hit:
			add([hit.name], "email")
	key = _phone_key(phone)
	if key:
		# lazy: REGEXP_REPLACE scans every customer's mobile_no (~100 ms at 140k);
		# a normalised, indexed phone column is the upgrade path.
		add(frappe.db.sql("""select name from `tabCustomer`
			where regexp_replace(ifnull(mobile_no, ''), '[^0-9]', '') like %s limit %s""",
			("%" + key, _MAX_MATCHES), pluck=True), "phone")
	if id_number:
		add([r["name"] for r in find_customers_by_id_number(id_number)], "id_number")
	rows = _customer_rows(list(matched)[:_MAX_MATCHES])
	for r in rows:
		r["matched"] = matched[r["name"]]
	return rows


def _customer_rows(names: list[str]) -> list[dict]:
	if not names:
		return []
	rows = frappe.get_all("Customer", filters={"name": ("in", names)},
		fields=["name", "customer_name", "customer_status"])
	order = {n: i for i, n in enumerate(names)}
	return sorted(rows, key=lambda r: order.get(r.name, 0))


@frappe.whitelist()
def banned_order_rows(woo_orders: list | str | None = None, gb_orders: list | str | None = None,
		customers: list | str | None = None) -> dict:
	"""Which Pending Order rows belong to a Banned customer, for the page's red badge.

	A web or GunBroker order is booked to a customer only once it has shipped, so
	its buyer is looked up the way that booking will: a Woo order by its billing
	email (customer email, then merged-email alias); a GunBroker order by its linked
	customer, then the buyer's GunBroker id (field, then alias), then email.

	Args:
	    woo_orders: Woo Online Order names on the page.
	    gb_orders: GunBroker Order names on the page.
	    customers: Customer names of the counter rows.

	Returns:
	    {"woo": [names], "gb": [names], "customers": [names]} — only the Banned ones.
	"""
	frappe.has_permission("Customer", "read", throw=True)
	woo_orders, gb_orders, customers = (frappe.parse_json(v) if isinstance(v, str) else (v or [])
		for v in (woo_orders, gb_orders, customers))
	banned = set(frappe.get_all("Customer", filters={"customer_status": BANNED}, pluck="name"))
	if not banned:
		return {"woo": [], "gb": [], "customers": []}

	def email_owner(email):
		hit = find_customer_by_email(email)
		return hit.name if hit else None

	woo = []
	if woo_orders and frappe.db.exists("DocType", "Woo Online Order"):
		for o in frappe.get_all("Woo Online Order", filters={"name": ("in", woo_orders)},
				fields=["name", "customer_email"]):
			if email_owner(o.customer_email) in banned:
				woo.append(o.name)
	gb = []
	if gb_orders and frappe.db.exists("DocType", "GunBroker Order"):
		has_gb_id = frappe.db.has_column("Customer", "gb_user_id")
		for o in frappe.get_all("GunBroker Order", filters={"name": ("in", gb_orders)},
				fields=["name", "customer", "buyer_user_id", "customer_email"]):
			uid = (o.buyer_user_id or "").strip()
			owner = o.customer \
				or (uid and has_gb_id and frappe.db.get_value("Customer", {"gb_user_id": uid}, "name")) \
				or (uid and find_customer_by_gb_id(uid)) \
				or email_owner(o.customer_email)
			if owner in banned:
				gb.append(o.name)
	return {"woo": woo, "gb": gb, "customers": [c for c in customers or [] if c in banned]}
