"""The HTTP methods a whitelisted function takes, as tests compare them."""
from __future__ import annotations

import frappe


def allowed_methods(fn) -> list[str]:
	"""``frappe.whitelist``'s methods for ``fn``, as a list, without QUERY: Frappe 16.66 adds QUERY
	wherever GET is allowed and stores a tuple."""
	return [m for m in frappe.allowed_http_methods_for_whitelisted_func[fn] if m != "QUERY"]
