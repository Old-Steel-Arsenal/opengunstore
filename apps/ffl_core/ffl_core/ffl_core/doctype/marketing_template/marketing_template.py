"""Marketing Template: a marketing mail's subject, preheader and body, stored so staff can edit it.
What a template may contain, and how it is rendered: ffl_core.marketing.templating."""
from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document


class MarketingTemplate(Document):
	def autoname(self):
		self.template_name = (self.template_name or "").strip()
		self.name = self.template_name

	def validate(self):
		from ffl_core.marketing import tags, templating
		from ffl_core.marketing.contacts import plain_text

		if not tags.is_slug(self.template_name):
			frappe.throw(_("A template's name is lowercase letters, digits and dashes, up to 60."))
		if not self.is_new() and self.template_name != self.name:
			frappe.throw(_("A template's name cannot change. Save it under the new name as another template."))
		self.subject = plain_text(self.subject, 255)
		self.preheader = plain_text(self.preheader, 255) or None
		sample = templating.variables(self.sample)
		self.sample = frappe.as_json(sample) if sample else None
		templating.check(templating.Stored(self.subject, self.preheader or "", self.body or ""), sample)

	def on_trash(self):
		from ffl_core.marketing import automations

		if self.flags.force_delete:   # as Frappe's own check of a linked document does
			return
		for automation in automations.registry().values():
			if automation.template == self.name:
				frappe.throw(_("The {0} email is sent from this template. Edit the template instead of deleting it.").format(
					frappe.utils.escape_html(automation.label)), title=_("Not deleted"))
