"""Signing in from an MCP client that registers itself: Frappe takes the http://localhost callback of a client
on the user's own computer (Claude Code) and no other plain-http one, and the website connector roles may
use the client."""
from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.integrations.utils import OAuth2DynamicClientMetadata, validate_dynamic_client_metadata
from frappe.tests.utils import FrappeTestCase


class TestLocalhostRedirect(FrappeTestCase):
	"""Frappe's own check. If an upgrade tightens it, terminal clients cannot sign in to the connector."""

	def setUp(self):
		super().setUp()
		mode = patch.dict(frappe.local.conf, {"developer_mode": 0})   # a developer site takes any address
		mode.start()
		self.addCleanup(mode.stop)

	def _refused(self, url: str) -> bool:
		client = OAuth2DynamicClientMetadata(client_name="Test connector", redirect_uris=[url])
		return "redirect_uris" in (validate_dynamic_client_metadata(client) or "")

	def test_a_callback_on_the_users_own_computer_or_over_https_is_taken(self):
		for url in ("http://localhost:33418/callback", "http://LOCALHOST:33418/callback", "http://127.0.0.1:33418/callback",
				"https://claude.ai/api/mcp/auth_callback"):
			self.assertFalse(self._refused(url), url)

	def test_other_plain_http_is_refused(self):
		for host in ("evil.example.com", "localhost.evil.com", "10.0.0.5"):
			self.assertTrue(self._refused(f"http://{host}/callback"), host)


class TestWebsiteRolesSignIn(FrappeTestCase):
	"""A user whose only POS role is a website connector role (no Desk access, so a
	Website User) can authorize a connector client; Desk users still can; a client made
	in Desk keeps Frappe's default (Desk users only)."""

	def setUp(self):
		super().setUp()
		from ffl_core.ffl_core.doctype.mcp_settings import mcp_settings
		mcp_settings.ensure_web_roles()
		self.addCleanup(frappe.set_user, "Administrator")

	def _client(self, as_guest):
		frappe.set_user("Guest" if as_guest else "Administrator")
		doc = frappe.get_doc({"doctype": "OAuth Client", "app_name": "Test connector",
			"scopes": "all", "redirect_uris": "http://localhost:33418/callback",
			"default_redirect_uri": "http://localhost:33418/callback"}).insert(ignore_permissions=True)
		frappe.set_user("Administrator")
		return doc

	def _user(self, *roles):
		email = f"dcr-{frappe.generate_hash(length=8)}@example.com"
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Dcr", "send_welcome_email": 0,
			"roles": [{"role": r} for r in roles]}).insert(ignore_permissions=True)
		return email

	def _allowed(self, client, user):
		frappe.set_user(user)
		try:
			return client.user_has_allowed_role()
		finally:
			frappe.set_user("Administrator")

	def test_website_only_users_can_use_a_connector_client(self):
		from ffl_core.ffl_core.doctype.mcp_settings.mcp_settings import WEB_MANAGER_ROLE, WEB_VIEWER_ROLE
		client = self._client(as_guest=True)
		for role in (WEB_VIEWER_ROLE, WEB_MANAGER_ROLE):
			user = self._user(role)
			self.assertEqual(frappe.db.get_value("User", user, "user_type"), "Website User")
			self.assertTrue(self._allowed(client, user), role)
		self.assertTrue(self._allowed(client, self._user("Sales User")), "Desk users keep access")
		self.assertFalse(self._allowed(client, self._user()), "no role, no sign-in")

	def test_a_desk_made_client_keeps_frappes_default(self):
		client = self._client(as_guest=False)
		self.assertEqual([r.role for r in client.allowed_roles], ["Desk User"])
