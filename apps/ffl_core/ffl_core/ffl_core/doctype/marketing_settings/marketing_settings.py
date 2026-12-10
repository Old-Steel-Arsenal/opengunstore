"""Marketing Settings: the marketing switch, the sending account, and the automatic emails' modes. Read by ffl_core.marketing."""
import frappe
from frappe import _
from frappe.model.document import Document


class MarketingSettings(Document):
	def validate(self):
		from ffl_core.marketing import automations, reviews
		from ffl_core.marketing.track import is_web_url

		self.review_url = (self.review_url or "").strip() or None
		if self.review_url and not is_web_url(self.review_url):
			frappe.throw(_("The review link must be a web address starting with https://."))
		automations.stamp_modes(self)
		review = next((row for row in self.automations or [] if row.key == reviews.KEY), None)
		if review and review.mode != automations.OFF and not self.review_url:
			frappe.throw(_("Fill in the review link before turning on {0}.").format(reviews.automation.label))
