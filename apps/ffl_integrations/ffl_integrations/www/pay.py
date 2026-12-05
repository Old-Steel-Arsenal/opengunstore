"""/pay#t=<token> — where a customer pays a Sales Invoice from a payment link (Guest).

A static shell: nothing about the invoice is rendered on the server. The page reads the token
from the URL fragment (never sent with the page, so it stays out of access logs and Referer
headers), keeps it for the trip to the card processor's page and back, and calls the two Guest
endpoints in ``ffl_integrations.payments.pay_link``.
"""
from __future__ import annotations

import hashlib
import os

import frappe

from ffl_core.hooks import _hashed

no_cache = 1
sitemap = 0


def get_context(context):
	context.no_header = 1
	context.no_breadcrumbs = 1
	# A signed-in browser's POSTs are checked for the CSRF token; Guest needs none.
	context.csrf_token = frappe.sessions.get_csrf_token() if frappe.session.user != "Guest" else ""
	context.page_css = _hashed("agreement/signing.css")
	context.page_js = _asset("pay/pay.js")
	return context


def _asset(rel_path: str) -> str:
	full = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "public", rel_path)
	try:
		with open(full, "rb") as f:
			return f"/assets/ffl_integrations/{rel_path}?v={hashlib.md5(f.read()).hexdigest()[:10]}"
	except OSError:
		return f"/assets/ffl_integrations/{rel_path}"
