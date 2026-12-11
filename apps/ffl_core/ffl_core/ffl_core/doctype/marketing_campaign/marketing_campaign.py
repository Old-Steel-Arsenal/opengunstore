"""Marketing Campaign: one send of a Marketing Template to an audience. Its status, the confirmation a
send needs and the sending itself: ffl_core.marketing.campaigns, the only code that changes its status."""
from __future__ import annotations

from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, get_datetime


class MarketingCampaign(Document):
	def autoname(self):
		from ffl_core.marketing import campaigns
		from ffl_core.marketing.contacts import plain_text

		# Staff name a campaign; its key (on every event, in the links' utm_campaign) is made from the name.
		# Code that makes a campaign (New arrivals, the API) may still give a key of its own.
		self.title = plain_text(self.title, 140) or None
		self.key = (self.key or "").strip() or campaigns.key_for(self.title)
		self.name = self.key

	def validate(self):
		from ffl_core.marketing import EVENT, campaigns, tags, templating
		from ffl_core.marketing.contacts import OPENED, SENT, plain_text
		from ffl_core.marketing.track import switches

		before = self.get_doc_before_save()
		if not before:
			if not campaigns.KEY.match(self.key or ""):
				frappe.throw(_("A campaign's key is lowercase letters, digits and dashes, up to 80."))
			if frappe.db.exists(EVENT, {"campaign": self.key}):
				frappe.throw(_("{0} was already used for a mail: choose another key.").format(escape_html(self.key)))
			if not self.flags.via_campaigns:
				self.update({field: None for field in campaigns.SYSTEM_FIELDS})
				self.status = campaigns.DRAFT
		elif self.key != self.name:
			frappe.throw(_("A campaign's key cannot change."))

		self.title = plain_text(self.title, 140) or self.name
		self.all_subscribed = cint(self.all_subscribed)
		for field in ("include_tags", "exclude_tags"):
			wanted = campaigns.tag_list(self.get(field))
			bad = [tag for tag in wanted if not tags.is_slug(tag)]
			if bad:
				frappe.throw(_("Not a tag: {0}. A tag is lowercase letters, digits and dashes, up to 60.").format(
					escape_html(", ".join(plain_text(tag, 60) for tag in bad))))
			self.set(field, ",".join(dict.fromkeys(wanted)) or None)
		values = templating.variables(self.variables)
		self.variables = frappe.as_json(values) if values else None
		self.not_opened = plain_text(self.not_opened, 80) or None
		# The kind of content and the direct links: from the code that makes the campaign, else from the
		# campaign this one is sent again for; never from an edit.
		if not before:
			origin = self.flags.origin or (frappe.db.get_value(campaigns.CAMPAIGN, self.not_opened,
				list(campaigns.ORIGIN_FIELDS), as_dict=True) if self.not_opened else None) or {}
			self.content, self.direct_links = plain_text(origin.get("content"), 60) or None, cint(origin.get("direct_links"))
		else:
			self.content, self.direct_links = before.content, cint(before.direct_links)
		self.utm_campaign = plain_text(self.utm_campaign, 80) or self.key
		if not campaigns.UTM.match(self.utm_campaign):
			frappe.throw(_("The UTM campaign is letters, digits, dashes, dots and underscores, up to 80."))

		if before and not self.flags.via_campaigns:
			for field in campaigns.SYSTEM_FIELDS:
				if self._changed(before, field):
					frappe.throw(_("{0} is set by sending the campaign, not by editing it.").format(
						_(self.meta.get_label(field))), title=_("Not changed"))
		if before and before.status != campaigns.DRAFT:
			for field in campaigns.CONTENT_FIELDS:
				if self._changed(before, field):
					frappe.throw(_("Campaign {0} is {1}: only a draft can be edited.").format(
						escape_html(self.name), _(before.status)), title=_("Not changed"))
		if (self.status or campaigns.DRAFT) == campaigns.DRAFT and self.not_opened:
			if self.not_opened == self.key or not frappe.db.exists(EVENT, {"campaign": self.not_opened, "kind": SENT}):
				frappe.throw(_("No mail was sent as campaign {0}.").format(escape_html(self.not_opened)))
			# Who did not open a mail is known only where opens were recorded: a campaign keeps whether
			# its mail carried the open pixel (``opens_tracked``); for a key that is only on events (a
			# campaign imported from the previous plugin) the setting as it is now stands in. Without
			# either, and with no open of it on file, "did not open" would be everyone it was sent to.
			if not self.flags.via_campaigns and not frappe.db.exists(EVENT, {"campaign": self.not_opened, "kind": OPENED}):
				named = frappe.db.get_value(campaigns.CAMPAIGN, self.not_opened, "opens_tracked")
				if not cint(switches()["track_opens"] if named is None else named):
					frappe.throw(_("Opens of {0} were not recorded (Marketing Settings › Track opens was off), so who "
						"did not open it is not known.").format(escape_html(self.not_opened)), title=_("Not saved"))

	def _changed(self, before, field: str) -> bool:
		old, new = before.get(field), self.get(field)
		if isinstance(old, datetime) or isinstance(new, datetime):
			old, new = old and get_datetime(old), new and get_datetime(new)
		return (old or None) != (new or None)

	def on_trash(self):
		from ffl_core.marketing import campaigns

		# A campaign cancelled after a pause has mailed people: its record stays with their events.
		if self.status != campaigns.DRAFT and (self.status != campaigns.CANCELLED or self.started_at):
			frappe.throw(_("Campaign {0} is {1}: only a draft, or a campaign cancelled before any of it was sent, "
				"can be deleted.").format(escape_html(self.name), _(self.status)))
