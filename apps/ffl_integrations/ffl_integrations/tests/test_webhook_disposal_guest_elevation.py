"""P4 — the FastBound webhook runs as Guest
(allow_guest=True). Taking a directly-disposed firearm out of ERPNext stock
submits a Stock Entry whose auto-created Serial and Batch Bundle runs its OWN
permission check (it does NOT inherit the Stock Entry's ignore_permissions), so
a Guest hits PermissionError and the whole direct-disposal stock-sync path dies.

The HMAC-verified path must elevate to a system user for this trusted
server-to-server stock move — WITHOUT weakening issue_serial itself (it is the
sole stock-out exit, shared by the consignment G guard and the reconcile).
"""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase


_DATA = {"items": [{"id": "FB-IT-1", "serial": "FBX-SYNC-1"}]}
_TARGET = {"serial": "FBX-SYNC-1", "item_code": "GUN-X", "warehouse": "WH-1", "fb_id": "FB-IT-1"}


class TestFbDirectDisposalGuestElevation(FrappeTestCase):
	def setUp(self):
		super().setUp()
		self._prev_user = frappe.session.user

	def tearDown(self):
		frappe.set_user(self._prev_user)
		super().tearDown()

	@patch("ffl_integrations.fastbound.webhook._serial_on_open_pos_invoice", return_value=False)
	@patch("ffl_integrations.fastbound.inventory_sync.in_stock_targets", return_value=[_TARGET])
	def test_issue_serial_runs_elevated_under_guest(self, _targets, _onpos):
		"""Under a Guest session, issue_serial must be invoked with an elevated
		(system) user so the auto-created Serial and Batch Bundle passes its own
		permission check — and the Guest context is restored afterward."""
		from ffl_integrations.fastbound import webhook as fb
		frappe.set_user("Guest")
		seen = {}

		def _capture_user(*a, **k):
			seen["user"] = frappe.session.user
			return "STE-CAPTURE"

		with patch("ffl_core.firearm.issue_serial", side_effect=_capture_user) as mock_issue:
			fb._sync_fb_direct_disposal_stock("FB-DISP-9", _DATA)

		mock_issue.assert_called_once()
		self.assertNotEqual(seen.get("user"), "Guest",
			"issue_serial ran as Guest — the Serial and Batch Bundle insert will PermissionError")
		self.assertEqual(seen.get("user"), "Administrator")
		self.assertEqual(frappe.session.user, "Guest", "Guest context must be restored")

	@patch("ffl_integrations.fastbound.webhook._serial_on_open_pos_invoice", return_value=False)
	@patch("ffl_integrations.fastbound.inventory_sync.in_stock_targets", return_value=[_TARGET])
	def test_user_restored_even_if_issue_serial_raises(self, _targets, _onpos):
		"""The elevation must be unwound even when the stock move fails (the error
		is swallowed + logged per-target); the session must not leak Administrator."""
		from ffl_integrations.fastbound import webhook as fb
		frappe.set_user("Guest")
		with patch("ffl_core.firearm.issue_serial",
				side_effect=frappe.PermissionError("boom")), \
		     patch.object(fb, "_log_error"):
			fb._sync_fb_direct_disposal_stock("FB-DISP-9", _DATA)  # must not raise
		self.assertEqual(frappe.session.user, "Guest",
			"session.user leaked — elevation was not unwound on error")


class ALostRowGoesBackToTheEvent(FrappeTestCase):
	"""FastBound never sends an event again: fastbound_event runs one that lost a row a second time, so the
	stock exit has to hand that error on instead of logging it as this gun's own failure."""

	def _issue(self, data):
		from ffl_integrations.fastbound import webhook as fb
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		with patch.object(fb, "_log_error") as logged:
			try:
				fb._sync_fb_direct_disposal_stock("FB-DISP-9", data, is_4473=False)
			finally:
				self.assertEqual(frappe.session.user, "Guest")
				logged.assert_not_called()

	def test_another_stock_entry_is_named_meanwhile(self):
		from ffl_core.api.receive_goods import create_receive
		from ffl_integrations.fastbound.client import FastBoundClient, FastBoundConfigError
		from ffl_integrations.tests.site_fixtures import another_session, ensure_ffl_supplier

		with another_session():
			frappe.new_doc("Stock Entry").set_new_name()   # the series exists: a new site has none to lock
		token = frappe.generate_hash(length=8)
		item, serial, fb_id = f"_T-LOST-{token}", f"LOST{token}", f"FB-{token}"
		frappe.get_doc({"doctype": "Item", "item_code": item, "item_name": item, "item_group": "All Item Groups",
			"stock_uom": "Nos", "is_stock_item": 1, "has_serial_no": 1, "is_firearm": 1,
			"firearm_type": "Pistol"}).insert(ignore_permissions=True)
		ensure_ffl_supplier(f"_T Dealer {token}")
		with patch.object(FastBoundClient, "from_settings", side_effect=FastBoundConfigError("off")), \
				patch.object(frappe.db, "commit"):
			create_receive({"supplier": f"_T Dealer {token}", "source": "Other", "acquisition_type": "Purchase",
				"items": [{"item_code": item, "qty": 1, "rate": 400, "serials": [serial], "manufacturer": "Glock",
					"model_name": "19", "firearm_type": "Pistol", "caliber": "9mm"}]})
		frappe.db.set_value("Serial No", serial, "fastbound_item_id", fb_id)
		with another_session():
			frappe.new_doc("Stock Entry").set_new_name()   # takes the next number, and commits it
		with self.assertRaises(frappe.QueryDeadlockError):
			self._issue({"items": [{"id": fb_id, "serial": serial}]})

	@patch("ffl_integrations.fastbound.webhook._serial_on_open_pos_invoice", return_value=False)
	@patch("ffl_integrations.fastbound.inventory_sync.in_stock_targets", return_value=[_TARGET])
	def test_a_lock_wait_that_ran_out(self, _targets, _onpos):
		"""The error is injected: a real wait takes most of a minute."""
		with patch("ffl_core.firearm.issue_serial", side_effect=frappe.QueryTimeoutError), \
				self.assertRaises(frappe.QueryTimeoutError):
			self._issue(_DATA)
