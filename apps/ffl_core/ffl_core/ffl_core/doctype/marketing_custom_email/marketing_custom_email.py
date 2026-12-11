"""Marketing Custom Email: an automatic email staff add in Marketing Settings › Automatic emails.
What it does and when it sends: ffl_core.marketing.custom_emails. Its mode is its row in Marketing Settings."""
from __future__ import annotations

from frappe.model.document import Document


class MarketingCustomEmail(Document):
	def autoname(self):
		from ffl_core.marketing import custom_emails

		self.key = self.name = custom_emails.new_key(self.label)

	def validate(self):
		from ffl_core.marketing import custom_emails

		custom_emails.validate(self)

	def on_update(self):
		from ffl_core.marketing import custom_emails

		custom_emails.restart(self)

	def on_trash(self):
		from ffl_core.marketing import custom_emails

		custom_emails.removed(self)
