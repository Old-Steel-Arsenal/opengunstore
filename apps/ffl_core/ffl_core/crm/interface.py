"""What the rest of the POS may use of the CRM side: the one module outside code imports from ``ffl_core.crm``.

The CRM side is this package, ``ffl_core.api.crm``, the CRM DocTypes, their tests and patches; the boundary
check (``ffl_core/tests/test_crm_boundary.py``) fails any other module that imports past this file.
Everything else crosses through hooks (``hooks.py`` doc_events and ``gunshop_*`` hook points), which move with
the package if it ever becomes an extension. A name joins this list only when outside code needs it.
"""
from __future__ import annotations

# Guns held for a deal: the register's check and override, the web listing lane.
from ffl_core.crm.holds import KIND as DEAL_HOLD_KIND
from ffl_core.crm.holds import HeldText, counter_hold_rows, fire_changed, held_message, throw_reason

# The Create Order draft a deal opens, and the gun a seller brings in at the register.
from ffl_core.crm.orders import deal_for_order
from ffl_core.crm.sell_requests import after_intake

# A customer found by a contact's email; deals linked to a customer once the web order commits.
from ffl_core.crm.customer import _customers_by_contact_email as customers_by_contact_email
from ffl_core.crm.customer import auto_link_after_commit

# A new assignment reloads its person's open CRM lists (assignment_notice).
from ffl_core.crm.assignments import refresh_lists

# The Closed ToDos that share team mail, which the To Do list leaves out (assignment_notice.todo_query).
from ffl_core.crm.mail import SHARED_NOTE

# A link to a CRM record opens in the CRM its reader uses (assignment_notice).
from ffl_core.crm.version import link as crm_link

# Web orders on the customer's deal, and website inquiries filed as leads.
from ffl_core.crm.inquiries import file_inquiry
from ffl_core.crm.web_orders import (
	CANCELLED,
	PLACED,
	REFUNDED,
	TRANSFERRED,
	note_web_order,
	payment_recovered,
)
from ffl_core.crm.web_orders import after_commit as web_order_after_commit

__all__ = [
	"CANCELLED", "DEAL_HOLD_KIND", "PLACED", "REFUNDED", "SHARED_NOTE", "TRANSFERRED", "HeldText", "after_intake",
	"auto_link_after_commit", "counter_hold_rows", "crm_link", "customers_by_contact_email", "deal_for_order",
	"file_inquiry", "fire_changed", "held_message", "note_web_order",
	"payment_recovered", "refresh_lists", "throw_reason", "web_order_after_commit",
]
