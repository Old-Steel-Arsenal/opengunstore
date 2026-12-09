"""Marketing Settings: the marketing switch, the sending account, and the automatic emails' modes. Read by ffl_core.marketing."""
from frappe.model.document import Document


class MarketingSettings(Document):
	def validate(self):
		from ffl_core.marketing import automations

		automations.stamp_modes(self)
