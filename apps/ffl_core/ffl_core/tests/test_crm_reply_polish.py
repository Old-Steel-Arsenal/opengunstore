"""Fix grammar on a CRM Lead or Deal (ffl_core.crm.reply_polish).

Real records on the test site; the only stand-in is the provider, a function of this module registered as the
two hooks, which records what it was given. Every test runs inside the savepoint CRMTestCase rolls back."""
from __future__ import annotations

import json
from contextlib import contextmanager

import frappe

from ffl_core.api import crm as api
from ffl_core.crm import reply_polish, setup
from ffl_core.crm.sell_requests import SELL
from ffl_core.tests.crm_support import CLERK, CRMTestCase
from ffl_core.tests.test_crm_deal_pos import OWNER
from ffl_core.tests.test_crm_reply_draft import ReplyCase, _deal
from ffl_core.tests.test_extension_hooks import hooks

HERE = "ffl_core.tests.test_crm_reply_polish"
ASKED: list = []
ANSWER: list = []
READY: list = [True]


def ready():
	return READY[0]


def provider(context):
	ASKED.append(context)
	answer = ANSWER[0]
	if callable(answer):
		return answer(context)
	return answer


def _fix(context):
	"""A provider that corrects "has" to "have" and "gun " to "guns " everywhere."""
	return {"paragraphs": [p.replace(" has ", " have ").replace(" gun ", " guns ") for p in context["paragraphs"]]}


@contextmanager
def polishing(answer=_fix, ready_answer=True):
	ASKED.clear()
	ANSWER[:] = [answer]
	READY[0] = ready_answer
	with hooks(reply_polish.READY_HOOK, [f"{HERE}.ready"]), hooks(reply_polish.POLISH_HOOK, [f"{HERE}.provider"]):
		yield


def _p(text, plain=True):
	return {"text": text, "plain": plain}


def _polish(deal, *paragraphs):
	return api.polish_reply("CRM Deal", deal.name, json.dumps(list(paragraphs)))


class TestFacts(CRMTestCase):
	def test_words_may_change_numbers_may_not(self):
		before = "We has the P365 in 9mm for $599.99, email me at sam@example.com or see https://x.test/a."
		self.assertEqual(reply_polish.fact_problems(before,
			"We have the P365 in 9mm for $599.99. Email me at sam@example.com or see https://x.test/a"), [])
		self.assertEqual(reply_polish.fact_problems(before, before.replace("$599.99", "$599")),
			["these were changed or left out: $599.99", "these are not in what the employee wrote: $599"])
		self.assertTrue(reply_polish.fact_problems(before, before.replace(" in 9mm", "")))
		self.assertTrue(reply_polish.fact_problems(before, before.replace("sam@", "sam1@")))
		self.assertTrue(reply_polish.fact_problems("It ships today.", "It ships in 2 days."))

	def test_the_dollar_sign_may_move_to_the_front(self):
		for before, after in {"It is 20$.": "It is $20.", "Value 120-150$": "Value $120-$150", "1,250.50$ shipped": "$1,250.50 shipped"}.items():
			self.assertEqual(reply_polish.fact_problems(before, after), [], before)
		for before, after in {"It is 20$.": "It is $25.", "It is 20.": "It is $20.", "Value 120-150$": "Value $120-$160"}.items():
			self.assertTrue(reply_polish.fact_problems(before, after), before)

	def test_a_repeated_number_counts(self):
		self.assertTrue(reply_polish.fact_problems("2 boxes and 2 mags", "2 boxes and mags"))

	def test_numbers_in_words_and_bare_links(self):
		self.assertTrue(reply_polish.fact_problems("We has two left.", "We have three left."))
		self.assertTrue(reply_polish.fact_problems("Five hundred each.", "Six hundred each."))
		self.assertEqual(reply_polish.fact_problems("We has Two left.", "We have two left."), [])
		self.assertTrue(reply_polish.fact_problems("See store.com/used for photo.", "See store.com/guns for photos."))
		self.assertEqual(reply_polish.fact_problems("See store.com/used for photo.", "See store.com/used for photos."), [])


class TestPolish(ReplyCase):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("User", "Administrator", "email_signature", "Pat\nThe store", update_modified=False)

	def test_what_is_sent_and_what_comes_back(self):
		deal = _deal()
		with polishing():
			out = _polish(deal, _p("Hi Sam,"), _p("We has one gun in stock for $500."), _p(""),
				_p("See the list:", plain=False), _p("Your card 4111 1111 1111 1111 has a gun on hold."),
				_p("Pat\nThe store"))
		# the empty, the not plain, the card number and the signature stay out
		self.assertEqual(ASKED, [{"paragraphs": ["Hi Sam,", "We has one gun in stock for $500."]}])
		self.assertEqual(out, {"changes": [{"index": 1, "before": "We has one gun in stock for $500.",
			"after": "We have one guns in stock for $500."}], "dropped": 0})

	def test_line_breaks_around_the_text_stay(self):
		deal = _deal()
		answer = lambda ctx: {"paragraphs": ["We have it."]}  # noqa: E731
		with polishing(answer):
			out = _polish(deal, _p("\nWe has it.\n"))
		self.assertEqual(out["changes"], [{"index": 0, "before": "\nWe has it.\n", "after": "\nWe have it.\n"}])

	def test_a_correction_that_changes_a_number_is_dropped(self):
		deal = _deal()
		answer = lambda ctx: {"paragraphs": ["We have 2 guns.", "It costs $500."]}  # noqa: E731
		with polishing(answer):
			out = _polish(deal, _p("We has 3 gun."), _p("It cost $500."))
		self.assertEqual(out["changes"], [{"index": 1, "before": "It cost $500.", "after": "It costs $500."}])
		self.assertEqual(out["dropped"], 1)

	def test_a_number_split_over_paragraphs_sends_nothing(self):
		deal = _deal()
		with polishing():
			out = _polish(deal, _p("We has it. Card 4111 1111"), _p("1111 1111 is on file."))
		self.assertEqual(out, {"changes": [], "dropped": 0})
		self.assertEqual(ASKED, [])

	def test_a_signature_that_was_edited_is_sent(self):
		deal = _deal()
		with polishing():
			_polish(deal, _p("We has it."), _p("Pat"), _p("The shop"))
		self.assertEqual(ASKED[0]["paragraphs"], ["We has it.", "Pat", "The shop"])

	def test_only_the_signature(self):
		deal = _deal()
		with polishing():
			self.assertEqual(_polish(deal, _p("Pat"), _p("The store")), {"changes": [], "dropped": 0})
		self.assertEqual(ASKED, [])

	def test_refused_wrong_answers_and_no_provider(self):
		deal = _deal()
		with polishing({"refused": "Today's AI limit is used up."}):
			self.assertRaisesRegex(frappe.ValidationError, "limit is used up", _polish, deal, _p("We has it."))
		with polishing({"paragraphs": ["one", "two"]}):
			self.assertRaisesRegex(frappe.ValidationError, "Couldn't check", _polish, deal, _p("We has it."))
		with polishing(None):
			self.assertRaisesRegex(frappe.ValidationError, "Couldn't check", _polish, deal, _p("We has it."))
		with polishing(ready_answer=False):
			self.assertRaisesRegex(frappe.ValidationError, "Couldn't check", _polish, deal, _p("We has it."))
			self.assertEqual(ASKED, [])

	def test_limits(self):
		deal = _deal()
		with polishing():
			self.assertRaises(frappe.ValidationError, _polish, deal, *[_p("a")] * (reply_polish.PARAGRAPH_LIMIT + 1))
			self.assertRaises(frappe.ValidationError, _polish, deal, _p("a" * (reply_polish.TEXT_LIMIT + 1)))
			self.assertRaises(frappe.ValidationError, _polish, deal, {"plain": True})
		self.assertEqual(ASKED, [])

	def test_write_is_needed(self):
		deal = _deal(owner=OWNER)
		frappe.share.add_docshare("CRM Deal", deal.name, CLERK, read=1, write=0, flags={"ignore_share_permission": 1})
		frappe.set_user(CLERK)
		try:
			with polishing():
				self.assertFalse(api.reply_draft_ready("CRM Deal", deal.name)["polish"])
				self.assertRaises(frappe.PermissionError, _polish, deal, _p("We has it."))
		finally:
			frappe.set_user("Administrator")

	def test_the_button(self):
		deal = _deal()
		with polishing():
			self.assertTrue(api.reply_draft_ready("CRM Deal", deal.name)["polish"])
			self.assertTrue(api.reply_draft_ready("CRM Deal", _deal(**{SELL: 1}).name)["polish"])
		with polishing(ready_answer=False):
			self.assertFalse(api.reply_draft_ready("CRM Deal", deal.name)["polish"])
		with hooks(reply_polish.READY_HOOK, []):
			self.assertFalse(api.reply_draft_ready("CRM Deal", deal.name)["polish"])
		for needle in ("Fix grammar", "ffl_core.api.crm.polish_reply", "fflApplyPolish"):
			self.assertIn(needle, setup.reply_script_js("CRM Lead"))
