"""A small FastBound account on 127.0.0.1, so the real client (retry adapter included) can be driven end to end.

It answers the way the code and the published spec say the live service does: pages by
``skip`` = page index, 404 for a committed acquisition's id, "already been acquired" for a
second acquisition of a live serial, and a whole-record ``PUT /Items/{id}``.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote, urlsplit

import frappe
from frappe.utils.password import get_decrypted_password, remove_encrypted_password, set_encrypted_password

SETTINGS = "FastBound Settings"
ACCOUNT = "STUB"

# What PUT /Items/{id} does not touch; every other field it omits becomes null.
_READ_ONLY = {"id", "status", "deleted", "dispositionId", "dispositionType", "dispose_Date", "acquire_License",
	"acquire_LicenseName", "acquire_FirstName", "acquire_LastName", "acquire_Address1", "acquire_City",
	"acquire_State", "acquire_Postal"}


def _alnum(value) -> str:
	return "".join(ch for ch in str(value or "") if ch.isalnum()).upper()


class FastBoundStub:
	"""``with FastBoundStub() as fb:`` points FastBound Settings at the stub until the block ends."""

	def __init__(self, *, filters: bool = True):
		self.filters = filters  # False: GET /Contacts ignores its query filters
		self.contacts: list[dict] = []
		self.items: dict[str, dict] = {}
		self.dispositions: set[str] = set()
		self.calls: list[tuple] = []  # (method, path, params, body)
		self.fail: dict[str, int] = {}  # "METHOD path-prefix" -> status answered instead (0: hang up)
		self.fail_after_acquiring: dict[str, int] = {}  # joins `fail` once a gun is accepted

	def __enter__(self):
		stub = self

		class Handler(BaseHTTPRequestHandler):
			# HTTP/1.0: no kept-alive connection outlives stop().
			def _serve(self):
				url = urlsplit(self.path)
				path = unquote(url.path).split("/api/", 1)[1]
				raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
				status, body = stub._answer(self.command, path, dict(parse_qsl(url.query)),
					json.loads(raw) if raw else None)
				if not status:
					return
				out = b"" if body is None else json.dumps(body).encode()
				self.send_response(status)
				self.send_header("Content-Type", "application/json")
				self.send_header("Content-Length", str(len(out)))
				self.end_headers()
				self.wfile.write(out)

			do_GET = do_POST = do_PUT = do_DELETE = _serve

			def log_message(self, *args):
				pass

		self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		self.server.daemon_threads = True
		threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
		self._before = frappe.db.get_singles_dict("FastBound Settings")
		self._settings({"enabled": 1, "account_num": ACCOUNT, "request_timeout_seconds": 5,
			"base_url": f"http://127.0.0.1:{self.server.server_port}"})
		self._key = get_decrypted_password(SETTINGS, SETTINGS, "api_key", raise_exception=False)
		set_encrypted_password(SETTINGS, SETTINGS, "stub-key", "api_key")
		# The client's and the adapter's back-off, without the waiting.
		self._sleep = patch("time.sleep")
		self._sleep.start()
		return self

	def __exit__(self, *exc):
		self._sleep.stop()
		self._settings({k: self._before.get(k) for k in
			("enabled", "account_num", "request_timeout_seconds", "base_url")})
		if self._key:
			set_encrypted_password(SETTINGS, SETTINGS, self._key, "api_key")
		else:
			remove_encrypted_password(SETTINGS, SETTINGS, "api_key")
		self.stop()

	def stop(self) -> None:
		"""Close the port: the next call is refused, as when FastBound is down."""
		if self.server:
			self.server.shutdown()
			self.server.server_close()
			self.server = None

	@staticmethod
	def _settings(values: dict) -> None:
		frappe.db.set_single_value("FastBound Settings", values, update_modified=False)
		frappe.clear_document_cache("FastBound Settings", "FastBound Settings")

	# ------------------------------------------------------------ the account

	@staticmethod
	def new_id(kind: str) -> str:
		# Never repeated: a Serial No of an earlier test may still carry the last one.
		return f"{kind}-{frappe.generate_hash(length=10)}"

	def add_contact(self, **fields) -> dict:
		contact = {"id": self.new_id("contact"), **fields}
		self.contacts.append(contact)
		return contact

	def add_item(self, contact: dict | None = None, **fields) -> dict:
		item = {"id": self.new_id("item"), "itemNumber": f"{len(self.items) + 1:05d}",
			"status": {"id": 1, "name": "Available"}, "deleted": False, "dispositionId": None, **fields}
		self.items[item["id"]] = item
		self._bought_from(item, contact or {})
		return item

	def sent(self, method: str, prefix: str = "") -> list[tuple]:
		return [c for c in self.calls if c[0] == method and c[1].startswith(prefix)]

	@staticmethod
	def _bought_from(item: dict, contact: dict) -> None:
		item.update({"acquire_License": contact.get("fflNumber"), "acquire_LicenseName": contact.get("licenseName"),
			"acquire_FirstName": contact.get("firstName"), "acquire_LastName": contact.get("lastName"),
			"acquire_Address1": contact.get("premiseAddress1"), "acquire_City": contact.get("premiseCity"),
			"acquire_State": contact.get("premiseState"), "acquire_Postal": contact.get("premiseZipCode")})

	# ------------------------------------------------------------ routes

	def _answer(self, method, path, params, body):
		self.calls.append((method, path, params, body))
		for rule, status in self.fail.items():
			verb, _sep, prefix = rule.partition(" ")
			if verb == method and path.startswith(prefix):
				return status, {"errors": [{"message": f"stub {status}"}]}
		for verb, pattern, route in self._ROUTES:
			match = verb == method and re.fullmatch(pattern, path)
			if match:
				return route(self, params, body or {}, *match.groups())
		return 404, None

	@staticmethod
	def _refuse(message: str):
		return 400, {"errors": [{"message": message}]}

	def _contacts(self, params, _body):
		rows = self.contacts
		if self.filters:
			for key, value in params.items():
				if key == "fflNumber":
					rows = [c for c in rows if _alnum(value) in _alnum(c.get(key))]
				elif key not in ("take", "skip"):
					rows = [c for c in rows if value.casefold() in str(c.get(key) or "").casefold()]
		take = min(int(params.get("take") or 100), 100)
		start = int(params.get("skip") or 0) * take
		return 200, {"contacts": rows[start:start + take], "records": len(rows)}

	def _contact_by_external_id(self, _params, _body, external_id):
		found = [c for c in self.contacts if c.get("externalId") == external_id]
		return (200, found[0]) if found else (404, None)

	def _new_contact(self, body: dict) -> dict | None:
		"""The inline or POSTed contact, or None when FastBound already has it."""
		for c in self.contacts:
			same_ffl = body.get("fflNumber") and _alnum(c.get("fflNumber")) == _alnum(body["fflNumber"])
			same_name = not body.get("fflNumber") and not c.get("fflNumber") and all(
				(c.get(k) or "") == (body.get(k) or "") for k in ("firstName", "lastName"))
			if same_ffl or same_name:
				return None
		return self.add_contact(**body)

	def _create_contact(self, _params, body):
		contact = self._new_contact(body)
		return (201, contact) if contact else self._refuse("This contact already exists.")

	def _contact_for(self, body: dict) -> dict | None:
		contact_id = body.get("ContactId") or body.get("contactId")
		if contact_id:
			return next(c for c in self.contacts if c["id"] == contact_id)
		return self._new_contact(body.get("contact") or {})

	def _acquire(self, _params, body):
		new = body["items"][0]
		if any(i.get("serial") == new["serial"] and not i["deleted"] and i["status"]["name"] != "Disposed"
				for i in self.items.values()):
			return self._refuse(f"{new['serial']} has already been acquired.")
		contact = self._contact_for(body)
		if not contact:
			return self._refuse("This contact already exists.")
		item = self.add_item(contact, **new, acquire_Date=body["date"], acquisitionType=body["type"])
		self.fail.update(self.fail_after_acquiring)
		return 201, {"id": self.new_id("acquisition"), "items": [item]}

	def _dispose(self, _params, body):
		contact = self._contact_for(body)
		if not contact:
			return self._refuse("This FFL Number already exists.")
		item = self.items[body["items"][0]["id"]]
		if item["status"]["name"] == "Disposed":
			return self._refuse(f"Item {item['itemNumber']} was disposed.")
		item.update(status={"id": 3, "name": "Disposed"}, dispositionId=self.new_id("disposition"),
			dispose_Date=body["date"], dispositionType=body.get("type"))
		self.dispositions.add(item["dispositionId"])
		return 204, None

	def _undo_disposition(self, _params, _body, disposition_id):
		if disposition_id not in self.dispositions:
			return 404, None
		self.dispositions.discard(disposition_id)
		return 204, None  # the item stays Disposed, as seen live

	def _undispose(self, _params, _body, item_id):
		self.items[item_id].update(status={"id": 1, "name": "Available"}, dispositionId=None, dispose_Date=None)
		return 204, None

	def _items(self, params, _body):
		rows = [i for i in self.items.values() if not params.get("serial")
			or params["serial"].casefold() in str(i.get("serial")).casefold()]
		if params.get("status"):
			rows = [i for i in rows if i["status"]["id"] == int(params["status"])]
		take = min(int(params.get("take") or 100), 100)
		start = int(params.get("skip") or 0) * take
		return 200, {"records": len(rows), "items": [  # only the list says it with this flag
			{**i, "disposed": i["status"]["name"] == "Disposed"} for i in rows[start:start + take]]}

	def _item(self, _params, _body, item_id):
		return (200, self.items[item_id]) if item_id in self.items else (404, None)

	def _item_by_external_id(self, _params, _body, external_id):
		found = [i for i in self.items.values() if i.get("externalId") == external_id]
		return (200, found[0]) if found else (404, None)

	def _edit_item(self, _params, body, item_id):
		missing = [k for k in ("serial", "manufacturer", "model", "caliber", "type", "acquire_Date", "acquisitionType")
			if not body.get(k)]
		if missing:
			return self._refuse(f"Required: {', '.join(missing)}")
		item = self.items[item_id]
		item.update({**{k: None for k in item if k not in _READ_ONLY}, **body})
		return 204, None

	def _set_seller(self, _params, _body, item_id, contact_id):
		self._bought_from(self.items[item_id], next(c for c in self.contacts if c["id"] == contact_id))
		return 204, None

	_ROUTES = (
		("GET", r"Contacts", _contacts),
		("POST", r"Contacts", _create_contact),
		("GET", r"Contacts/GetByExternalId/(.+)", _contact_by_external_id),
		("POST", r"Acquisitions/CreateAndCommit", _acquire),
		("POST", r"Dispositions/CreateAndCommit", _dispose),
		("DELETE", r"Dispositions/(.+)", _undo_disposition),
		("GET", r"Items", _items),
		("GET", r"Items/GetByExternalId/(.+)", _item_by_external_id),
		("PUT", r"Items/([^/]+)/Undispose", _undispose),
		("PUT", r"Items/([^/]+)/AcquisitionContact/([^/]+)", _set_seller),
		("GET", r"Items/([^/]+)", _item),
		("PUT", r"Items/([^/]+)", _edit_item),
	)
