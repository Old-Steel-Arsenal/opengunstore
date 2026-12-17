"""Membership Member — one person who shares a family or group membership. Rules: ``ffl_core.membership``."""
from frappe.model.document import Document


class MembershipMember(Document):
	"""Written only through ``ffl_core.membership.add_member`` / ``remove_member``."""
