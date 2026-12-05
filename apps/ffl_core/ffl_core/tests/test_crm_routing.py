"""Customer mail assigned as it arrives, by Lead Mail Settings › Who handles what (``crm.routing``).
Real mail pulls; the provider is a function of this module registered for the test."""
from __future__ import annotations

from unittest.mock import patch

import frappe

from ffl_core.crm import mail, routing
from ffl_core.tests.crm_support import user
from ffl_core.tests.test_crm_inbox_flow import _deal_of, _file
from ffl_core.tests.test_crm_team_mail import SALES, TeamMailCase, _customer_contact, _raw, _settings
from ffl_core.tests.test_extension_hooks import hooks

LANCE = "crm-route-lance@example.com"
TOM = "crm-route-tom@example.com"
JACK = "crm-route-jack@example.com"
HERE = "ffl_core.tests.test_crm_routing"
ASKED: list = []
ANSWER: list = [None]


def provider(context):
	ASKED.append(context)
	return ANSWER[0]


def failing(context):
	raise RuntimeError("model down")


class RoutingCase(TeamMailCase):
	def setUp(self):
		super().setUp()
		for u in (LANCE, TOM, JACK):
			user(u, "Sales User")
		ASKED.clear()
		ANSWER[0] = None
		self.queued_jobs = []
		self.enterContext(patch("frappe.enqueue", side_effect=lambda method, **kw: self.queued_jobs.append((method, kw))))
		self.enterContext(hooks(mail.SCREEN_HOOK, []))

	def table(self, default=JACK):
		_settings(crm_default_assignee=default, crm_mail_handlers=[
			{"user": LANCE, "handles": "Buying guns from customers, consignment"},
			{"user": TOM, "handles": "Web order questions, shipping"}])

	def run_jobs(self):
		jobs = [kw for method, kw in self.queued_jobs if method == "ffl_core.crm.routing.assign_new"]
		self.queued_jobs.clear()
		return [routing.assign_new(kw["doctype"], kw["name"], kw["communication"]) for kw in jobs]

	def owner_of(self, kept) -> str | None:
		doctype, name = kept.reference_doctype, kept.reference_name
		if doctype == "CRM Lead":
			doctype, name = mail._lead_or_its_deal(name)
		return frappe.db.get_value(doctype, name, mail.OWNER_FIELD[doctype])


class TestRouting(RoutingCase):
	def test_the_pick_gets_it_at_once_and_the_provider_sees_only_the_mail_and_the_table(self):
		self.table()
		ANSWER[0] = {"user": LANCE}
		with hooks(routing.HOOK, [f"{HERE}.provider"]):
			kept = _file(_raw("Pat Seller <pat-seller@example.org>", SALES))
			self.assertEqual(self.run_jobs(), [LANCE])
		self.assertEqual(self.owner_of(kept), LANCE)
		[ctx] = ASKED
		self.assertEqual(set(ctx), {"mail", "staff"})
		self.assertEqual(set(ctx["mail"]), {"subject", "body"})
		self.assertEqual([s["user"] for s in ctx["staff"]], [LANCE, TOM])
		self.assertNotIn("pat-seller@example.org", frappe.as_json(ctx))

	def test_no_pick_a_stranger_or_a_failure_goes_to_unclaimed_mail_at_once(self):
		self.table()
		for i, (answer, hook) in enumerate((({"user": None}, "provider"), ({"user": "someone-else@example.com"}, "provider"),
				(None, "failing"))):
			ANSWER[0] = answer
			with hooks(routing.HOOK, [f"{HERE}.{hook}"]):
				kept = _file(_raw(f"Unsure Sender <unsure-{i}@example.org>", SALES))
				self.assertEqual(self.run_jobs(), [JACK])
			self.assertEqual(self.owner_of(kept), JACK)

	def test_an_empty_table_leaves_it_to_the_two_hour_rule(self):
		_settings(crm_default_assignee=JACK, crm_mail_handlers=[])
		with hooks(routing.HOOK, [f"{HERE}.provider"]):
			kept = _file(_raw("Nobody Yet <nobody-yet@example.org>", SALES))
		self.assertEqual(self.run_jobs(), [])
		self.assertIsNone(self.owner_of(kept))

	def test_a_returning_customers_owner_keeps_them(self):
		self.table()
		contact = _customer_contact("returning@example.org")
		_deal_of(contact, owner=TOM, status="Won")
		ANSWER[0] = {"user": LANCE}
		with hooks(routing.HOOK, [f"{HERE}.provider"]):
			kept = _file(_raw("returning@example.org", SALES))
			self.assertEqual(self.run_jobs(), [])
		self.assertEqual(self.owner_of(kept), TOM)
		self.assertEqual(ASKED, [])

	def test_someone_who_took_it_meanwhile_keeps_it(self):
		self.table()
		ANSWER[0] = {"user": LANCE}
		with hooks(routing.HOOK, [f"{HERE}.provider"]):
			kept = _file(_raw("Quick Taker <quick-taker@example.org>", SALES))
			doctype, name = mail._lead_or_its_deal(kept.reference_name) if kept.reference_doctype == "CRM Lead" \
				else (kept.reference_doctype, kept.reference_name)
			frappe.db.set_value(doctype, name, mail.OWNER_FIELD[doctype], TOM)
			self.assertEqual(self.run_jobs(), [None])
		self.assertEqual(self.owner_of(kept), TOM)

	def test_a_disabled_employee_is_not_offered(self):
		self.table()
		frappe.db.set_value("User", TOM, "enabled", 0)
		self.assertEqual([h["user"] for h in routing.handlers()], [LANCE])

	def test_one_employee_listed_twice_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			_settings(crm_mail_handlers=[{"user": LANCE, "handles": "a"}, {"user": LANCE, "handles": "b"}])
