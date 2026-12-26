"""Team mail that is not a customer inquiry: other mail, its place in the lists, the spam folder, and
the shared views."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe

from ffl_core.api.crm import crm_list_data
from ffl_core.crm import mail, setup
from ffl_core.tests.crm_support import CLERK, user
from ffl_core.tests.test_crm_team_mail import INFO, SALES, TeamMailCase, _customer_contact, _pull, _raw, _settings, _stored
from ffl_core.tests.test_extension_hooks import hooks

OTHER_CLERK = "crm-other-clerk@example.com"

HERE = "ffl_core.tests.test_crm_other_mail"
ANSWERS: list = []
ASKED: list = []


def provider(mail_data):
	ASKED.append(mail_data)
	return ANSWERS[0] if ANSWERS else None


def _answer(category: str | None):
	ANSWERS.clear()
	ASKED.clear()
	if category:
		ANSWERS.append({"customer": category == "customer", "category": category, "reason": "Because."})


def _lead(email: str) -> dict | None:
	return frappe.db.get_value("CRM Lead", {"email": email}, ["name", "status", mail.CATEGORY_FIELD], as_dict=True)


class FakeIMAP:
	"""An IMAP folder: uid → raw mail. Records whether anything but a read-only look happened."""

	def __init__(self, mails: dict[int, bytes], validity: str = "7"):
		self.mails, self.validity, self.readonly, self.fetches = mails, validity, None, []

	def select(self, folder, readonly=False):
		self.readonly = readonly
		return "OK", [b"1"]

	def status(self, folder, what):
		return "OK", [f'"{folder}" (UIDVALIDITY {self.validity} UIDNEXT {max(self.mails or [0]) + 1})'.encode()]

	def uid(self, command, *args):
		if command == "search":
			first = int(args[1].split()[1].split(":")[0])
			newest = max(self.mails or [0])
			found = [u for u in sorted(self.mails) if u >= first] or ([newest] if newest else [])
			return "OK", [" ".join(map(str, found)).encode()]
		self.fetches.append(args[1])
		return "OK", [(b"header", self.mails[int(args[0])]), b")"]


def _server(imap: FakeIMAP):
	from frappe.email.receive import EmailServer

	server = MagicMock()
	server.imap = imap
	server.parse_imap_response = lambda cmd, response: EmailServer.parse_imap_response(None, cmd, response)
	return server


def _check(imap: FakeIMAP) -> None:
	with patch("frappe.email.doctype.email_account.email_account.EmailAccount.get_incoming_server",
			return_value=_server(imap)) as connect, patch.object(mail, "commit"), \
			hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]):
		mail.check_spam_folder(INFO)
	# Frappe hands back a logged-out connection unless it is asked for one to receive with.
	connect.assert_called_once_with(in_receive=True)


class TestOtherMail(TeamMailCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_settings(category_rules=[{"domain": "gunbroker.com", "category": "GunBroker"}])

	def test_mail_that_is_not_an_inquiry_is_kept_under_its_sender(self):
		for i, (sender, category) in enumerate((("deals@spam.example.net", "Blocked"), ("colleague@example.com", "Our store"),
				("no-reply@example.org", "Automated"), ("alerts@gunbroker.com", "GunBroker"))):
			raw = _raw(sender, SALES)
			_pull(INFO, (raw, 20 + i))
			lead = _lead(sender)
			self.assertEqual((lead.status, lead.get(mail.CATEGORY_FIELD)), (mail.OTHER_MAIL, category), sender)
			self.assertEqual(_stored(raw)[0].reference_name, lead.name)
		self.assertNoPullErrors()

	def test_a_sender_has_one_lead(self):
		_pull(INFO, (_raw("no-reply@example.org", SALES), 20))
		_pull(INFO, (_raw("no-reply@example.org", SALES), 21))
		self.assertEqual(frappe.db.count("CRM Lead", {"email": "no-reply@example.org"}), 1)

	def test_a_staff_mailbox_still_leaves_it_out(self):
		from ffl_core.tests.test_crm_team_mail import STAFF_A

		raw = _raw("no-reply@example.org", "ffltm-staff-a@example.com")
		_pull(STAFF_A, (raw, 20))
		self.assertFalse(_stored(raw))
		self.assertFalse(_lead("no-reply@example.org"))

	def test_a_customer_at_a_listed_domain_stays_a_customer(self):
		_customer_contact("buyer@gunbroker.com")
		raw = _raw("buyer@gunbroker.com", SALES)
		_pull(INFO, (raw, 20))
		self.assertEqual(_stored(raw)[0].reference_doctype, "CRM Deal")
		self.assertFalse(_lead("buyer@gunbroker.com"))

	def test_changing_the_status_makes_an_ordinary_lead(self):
		_pull(INFO, (_raw("no-reply@example.org", SALES), 20))
		lead = frappe.get_doc("CRM Lead", _lead("no-reply@example.org").name)
		lead.status = "New"
		lead.save(ignore_permissions=True)
		self.assertFalse(lead.get(mail.CATEGORY_FIELD))
		_pull(INFO, (_raw("no-reply@example.org", SALES), 21))
		self.assertEqual(frappe.db.get_value("CRM Lead", lead.name, ["status", "converted"])[1], 1,
			"the next mail does not put it back: a customer's lead, it becomes a deal")

	def test_only_managers_see_it_until_it_is_an_ordinary_lead(self):
		from ffl_core.tests.crm_support import MANAGER
		from ffl_core.tests.test_crm_team_mail import _can_read

		user(CLERK, "Sales User")
		user(MANAGER, "Sales Manager")
		_pull(INFO, (_raw("no-reply@example.org", SALES), 20))
		name = _lead("no-reply@example.org").name
		self.assertFalse(_can_read(CLERK, "CRM Lead", name))
		self.assertTrue(_can_read(MANAGER, "CRM Lead", name))
		lead = frappe.get_doc("CRM Lead", name)
		lead.status = "New"
		lead.save(ignore_permissions=True)
		self.assertTrue(_can_read(CLERK, "CRM Lead", name))

	def test_a_known_lead_at_a_rule_domain_keeps_direct_mail(self):
		from ffl_core.tests.test_crm_team_mail import STAFF_A

		lead = mail._new_lead("rep@gunbroker.com", "A Rep")
		raw = _raw("rep@gunbroker.com", "ffltm-staff-a@example.com")
		_pull(STAFF_A, (raw, 20))
		self.assertEqual(_stored(raw)[0].reference_name, lead)

	def test_the_ai_verdict_makes_other_mail_with_its_category(self):
		_answer("notification")
		raw = _raw("orders@carrier.example.org", SALES)
		with hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]), patch("frappe.enqueue"):
			_pull(INFO, (raw, 20))
			self.assertFalse(_lead("orders@carrier.example.org"), "not before the verdict")
			mail.screen_new_sender(_stored(raw)[0].name)
		lead = _lead("orders@carrier.example.org")
		self.assertEqual((lead.status, lead.get(mail.CATEGORY_FIELD)), (mail.OTHER_MAIL, "Notification"))
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": _stored(raw)[0].name,
			"content": ["like", mail.NOT_A_CUSTOMER + "%"]}))

	def test_the_verdict_takes_the_stores_spelling_of_a_category(self):
		mail._ensure_category("FFL")
		_answer("ffl")
		raw = _raw("transfers@dealer.example.org", SALES)
		with hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]), patch("frappe.enqueue"):
			_pull(INFO, (raw, 20))
			mail.screen_new_sender(_stored(raw)[0].name)
		self.assertEqual(_lead("transfers@dealer.example.org").get(mail.CATEGORY_FIELD), "FFL")

	def test_a_lost_race_for_the_lead_number_keeps_the_verdict(self):
		# Another sender's job took the lead number first: the database drops our transaction (1020).
		_answer("notification")
		raw = _raw("orders@shop.example.org", SALES)
		real_route, calls = mail.route, []

		def route(*args, **kwargs):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("Record has changed since last read in table 'tabSeries'")
			return real_route(*args, **kwargs)

		with hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]), patch("frappe.enqueue"):
			_pull(INFO, (raw, 20))
			with patch.object(mail, "route", side_effect=route), patch.object(frappe.db, "rollback"):
				mail.screen_new_sender(_stored(raw)[0].name)
		lead = _lead("orders@shop.example.org")
		self.assertEqual((lead.status, lead.get(mail.CATEGORY_FIELD)), (mail.OTHER_MAIL, "Notification"))
		self.assertEqual(len(calls), 2)

	def test_our_own_store_notice_is_not_filed_under_the_customer(self):
		from email.message import EmailMessage
		from email.utils import format_datetime

		from frappe.utils import now_datetime

		company = frappe.get_all("Company", pluck="company_name", limit=1)[0]
		buyer = "web-buyer@example.org"
		_customer_contact(buyer)
		msg = EmailMessage()
		msg["From"] = f"{company} <shop@mailer.example.net>"
		msg["Reply-To"] = buyer
		msg["To"] = SALES
		msg["Subject"] = "New order: #1001"
		msg["Date"] = format_datetime(now_datetime().astimezone())
		msg["Message-ID"] = f"<ffl-test-{frappe.generate_hash(length=12)}@example.org>"
		msg.set_content("You've got a new order.")
		raw = msg.as_bytes()
		_pull(INFO, (raw, 20))
		self.assertFalse(_stored(raw), "not on the buyer's deal")
		self.assertFalse(_lead(buyer))
		self.assertNoPullErrors()

	def test_no_ai_verdict_makes_an_ordinary_lead(self):
		_answer(None)
		raw = _raw("buyer@example.org", SALES)
		with hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]), patch("frappe.enqueue"):
			_pull(INFO, (raw, 20))
			mail.screen_new_sender(_stored(raw)[0].name)
		self.assertEqual(frappe.db.get_value("CRM Lead", _lead("buyer@example.org").name, "converted"), 1, "a deal")


class TestLists(TeamMailCase):
	def _names(self, **kwargs) -> list[str]:
		rows = {"columns": json.dumps([{"key": "name"}]), "rows": json.dumps(["name"]), "page_length": 200,
			"page_length_count": 200, "order_by": "modified desc", "view_type": "list", **kwargs}
		return [row["name"] for row in crm_list_data(**rows)["data"]]

	def setUp(self):
		super().setUp()
		_pull(INFO, (_raw("no-reply@example.org", SALES), 20))
		self.other = _lead("no-reply@example.org").name
		self.ordinary = mail._new_lead("buyer@example.org", "Buyer")   # a lead from before leads became deals
		frappe.db.set_global(setup.SIDEBAR_FLAG, "")
		setup.ensure_sidebar_views()

	def test_the_leads_list_leaves_other_mail_out(self):
		names = self._names(doctype="CRM Lead", default_filters=json.dumps({"converted": 0}))
		self.assertIn(self.ordinary, names)
		self.assertNotIn(self.other, names)

	def test_the_other_mail_view_shows_only_it(self):
		names = self._names(doctype="CRM Lead", filters=json.dumps({"status": mail.OTHER_MAIL}))
		self.assertIn(self.other, names)
		self.assertNotIn(self.ordinary, names)

	def _view(self, label: str):
		return frappe.get_doc("CRM View Settings", {"dt": "CRM Deal", "label": label, "public": 1})

	def _deal(self, owner: str | None, waiting: bool = True, status: str = "New") -> str:
		doc = frappe.new_doc("CRM Deal")
		doc.status, doc.deal_owner = status, owner
		doc.append("contacts", {"contact": _customer_contact(f"{frappe.generate_hash(length=8)}@example.org"), "is_primary": 1})
		name = doc.insert(ignore_permissions=True).name
		frappe.db.set_value("CRM Deal", name, {"status": status, "communication_status": "Open" if waiting else "Replied"})
		return name

	def test_the_inbox_is_nobodys_waiting_and_my_conversations_mine(self):
		user(CLERK, "Sales User", "Sales Manager")
		user(OTHER_CLERK, "Sales User")
		setup.ensure_done_status()
		nobodys, done = self._deal(None), self._deal(None, status="Done")
		mine, mine_answered, theirs = self._deal(CLERK), self._deal(CLERK, waiting=False), self._deal(OTHER_CLERK)
		inbox, my = self._view(setup.INBOX), self._view(setup.MY_CONVERSATIONS)
		frappe.set_user(CLERK)
		try:
			in_inbox = self._names(doctype="CRM Deal", filters=inbox.filters)
			in_mine = self._names(doctype="CRM Deal", filters=my.filters, order_by=my.order_by)
		finally:
			frappe.set_user("Administrator")
		self.assertIn(nobodys, in_inbox)
		for name in (done, mine, theirs):
			self.assertNotIn(name, in_inbox, "claimed or closed leaves the Inbox")
		self.assertEqual([n for n in in_mine if n in (mine, mine_answered, theirs)], [mine, mine_answered], "waiting first")
		self.assertEqual(json.loads(my.filters)["_assign"], setup.MINE["_assign"])
		self.assertEqual(inbox.order_by, f"{setup.WAITING} asc")
		self.assertEqual([c["key"] for c in json.loads(inbox.columns)][:3], ["lead_name", "deal_owner", setup.WAITING])
		self.assertFalse(inbox.is_default)

	def test_my_conversations_keeps_one_after_a_colleague_is_added(self):
		from frappe.desk.form import assign_to

		user(CLERK, "Sales User", "Sales Manager")
		user(OTHER_CLERK, "Sales User")
		shared = self._deal(CLERK)
		assign_to.add({"assign_to": [OTHER_CLERK], "doctype": "CRM Deal", "name": shared})
		self.assertEqual(frappe.db.get_value("CRM Deal", shared, "deal_owner"), OTHER_CLERK, "CRM: the latest assignee owns it")
		my = self._view(setup.MY_CONVERSATIONS)
		for clerk in (CLERK, OTHER_CLERK):
			frappe.set_user(clerk)
			try:
				self.assertIn(shared, self._names(doctype="CRM Deal", filters=my.filters), clerk)
			finally:
				frappe.set_user("Administrator")

	def test_an_earlier_my_conversations_moves_to_the_assignment_once(self):
		my = self._view(setup.MY_CONVERSATIONS)
		status = json.loads(my.filters)["status"]
		for before in setup.MINE_BEFORE:   # on the owner; on the assignment with a lowercase like
			frappe.db.set_value("CRM View Settings", my.name, "filters", json.dumps({**before, "status": status}))
			self.assertTrue(setup.ensure_my_conversations_by_assignment(), before)
			self.assertEqual(json.loads(frappe.db.get_value("CRM View Settings", my.name, "filters")),
				{**setup.MINE, "status": status})
			self.assertFalse(setup.ensure_my_conversations_by_assignment())
		changed = {**setup.MINE_BEFORE[0], "status": status, "probability": [">", 10]}
		frappe.db.set_value("CRM View Settings", my.name, "filters", json.dumps(changed))
		self.assertFalse(setup.ensure_my_conversations_by_assignment(), "a manager's view stays as it is")

	def test_the_shared_views_use_operators_crms_filter_panel_shows(self):
		# CRM 16.5 frontend/src/components/Filter.vue oppositeOperatorMap: any other operator shows as a
		# greyed-out Equals. Use the spelling on the left (LIKE, not like).
		shown = {"is", "=", "!=", "equals", "is not", "LIKE", "NOT LIKE", "in", "not in", ">", "<", ">=", "<=",
			"between", "timespan", "descendants of (inclusive)"}
		for _doctype, _route, label, spec in setup.sidebar_views():
			for field, value in spec["filters"].items():
				if isinstance(value, list):
					self.assertIn(value[0], shown, f"{label}: {field}")

	def test_the_shared_views_are_in_sidebar_order(self):
		from crm.api.views import get_views

		user(CLERK, "Sales User")
		frappe.set_user(CLERK)
		try:
			labels = [v.label for v in get_views("") if v.public]
		finally:
			frappe.set_user("Administrator")
		order = [setup.INBOX, setup.MY_CONVERSATIONS, setup.SELL_VIEW, mail.OTHER_MAIL]
		self.assertEqual([label for label in labels if label in order], order)
		self.assertNotIn(setup.NEW_CUSTOMERS, labels)

	def test_earlier_views_go_once_and_a_managers_views_stay_as_they_are(self):
		frappe.db.delete("CRM View Settings", {"label": ["in", [setup.FOLLOW_UPS, setup.NEW_CUSTOMERS]]})
		setup._ensure_view("CRM Deal", "Deals", setup.FOLLOW_UPS, {"deal_owner": ["in", ["@me", ""]]})
		setup._ensure_view("CRM Lead", "Leads", setup.NEW_CUSTOMERS, {"converted": 0})
		other = frappe.get_doc("CRM View Settings", {"dt": "CRM Lead", "label": mail.OTHER_MAIL, "public": 1})
		frappe.db.set_value("CRM View Settings", other.name, {"type": "group_by", "group_by_field": "status",
			"filters": json.dumps({"status": mail.OTHER_MAIL, "email": ["like", "%x%"]})})
		frappe.db.delete("CRM View Settings", {"label": setup.SELL_VIEW})
		frappe.db.set_global(setup.SIDEBAR_FLAG, "")
		self.assertEqual(setup.ensure_sidebar_views(), [setup.INBOX, setup.MY_CONVERSATIONS, mail.OTHER_MAIL],
			"a deleted Sell requests stays deleted")
		for label in (setup.FOLLOW_UPS, setup.NEW_CUSTOMERS):
			self.assertFalse(frappe.db.exists("CRM View Settings", {"label": label}), label)
		kept = frappe.db.get_value("CRM View Settings", {"label": mail.OTHER_MAIL}, ["filters", "type", "group_by_field"], as_dict=True)
		self.assertEqual((kept.type, kept.group_by_field), ("group_by", "status"), "as the manager left it")
		self.assertIn("email", json.loads(kept.filters))
		self.assertEqual(frappe.db.count("CRM View Settings", {"label": setup.INBOX, "public": 1}), 1)
		frappe.db.delete("CRM View Settings", {"label": setup.INBOX})
		self.assertEqual(setup.ensure_sidebar_views(), [], "once")


class TestSpamFolder(TeamMailCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_settings(spam_folder="[Gmail]/Spam")

	def setUp(self):
		super().setUp()
		frappe.db.set_global(mail.SPAM_PLACE + INFO, "")
		self.addCleanup(frappe.db.set_global, mail.SPAM_PLACE + INFO, "")

	def test_spam_leaves_no_record_and_the_folder_is_only_read(self):
		_answer("spam")
		raw = _raw("winner@lottery.example.org", SALES)
		imap = FakeIMAP({5: raw})
		_check(imap)
		self.assertTrue(imap.readonly)
		self.assertFalse(_stored(raw))
		self.assertFalse(_lead("winner@lottery.example.org"))
		self.assertFalse(frappe.db.exists("Contact", {"email_id": "winner@lottery.example.org"}))
		self.assertEqual(frappe.db.get_global(mail.SPAM_PLACE + INFO), "7:5")

	def test_a_customer_inquiry_comes_back_as_a_lead(self):
		_answer("customer")
		raw = _raw("buyer@example.org", SALES)
		_check(FakeIMAP({5: raw}))
		stored = _stored(raw)
		self.assertEqual(stored[0].reference_name, _lead("buyer@example.org").name)
		self.assertEqual(frappe.db.get_value("CRM Lead", stored[0].reference_name, "converted"), 1, "a deal")
		self.assertEqual(frappe.db.get_value("Communication", stored[0].name, "uid"), -1,
			"a spam uid must not move the mailbox's own place")
		self.assertTrue(frappe.db.exists("Comment", {"reference_name": stored[0].name, "content": "Found in the spam folder."}))

	def test_other_mail_keeps_its_category(self):
		_answer("marketing")
		raw = _raw("sale@brand.example.org", SALES)
		_check(FakeIMAP({5: raw}))
		lead = _lead("sale@brand.example.org")
		self.assertEqual((lead.status, lead.get(mail.CATEGORY_FIELD)), (mail.OTHER_MAIL, "Marketing"))

	def test_a_known_customer_needs_no_opinion(self):
		_answer("spam")
		_customer_contact("known@example.org")
		raw = _raw("known@example.org", SALES)
		_check(FakeIMAP({5: raw}))
		self.assertFalse(ASKED)
		self.assertEqual(_stored(raw)[0].reference_doctype, "CRM Deal")

	def test_no_opinion_keeps_the_mail_for_the_next_run(self):
		_answer(None)
		first, second = _raw("a@example.org", SALES), _raw("b@example.org", SALES)
		_check(FakeIMAP({5: first, 6: second}))
		self.assertEqual(len(ASKED), 1, "stops at the first mail with no answer")
		self.assertFalse(_stored(first))
		_answer("customer")
		_check(FakeIMAP({5: first, 6: second}))
		self.assertTrue(_stored(first))
		self.assertTrue(_stored(second))

	def test_a_lost_race_keeps_the_mail_for_the_next_run(self):
		_answer("customer")
		raw = _raw("racer@example.org", SALES)
		real_rollback = frappe.db.rollback

		def rollback(*, save_point=None, chain=False):
			# The database dropped the transaction; here that is the mail's own savepoint.
			return real_rollback(save_point=save_point or "ffl_crm_spam")

		with patch.object(mail, "route", side_effect=frappe.QueryDeadlockError("tabSeries")), \
				patch.object(frappe.db, "rollback", side_effect=rollback):
			_check(FakeIMAP({5: raw}))
		self.assertFalse(_stored(raw))
		self.assertNotEqual(frappe.db.get_global(mail.SPAM_PLACE + INFO), "7:5", "not passed over")
		_check(FakeIMAP({5: raw}))
		self.assertEqual(_stored(raw)[0].reference_name, _lead("racer@example.org").name)

	def test_a_mail_that_cannot_be_kept_does_not_stop_the_rest(self):
		_answer("customer")
		first, second = _raw("a@example.org", SALES), _raw("b@example.org", SALES)
		real = mail.InboundMail.process

		def fail_first(inbound):
			if inbound.from_email == "a@example.org":
				raise RuntimeError("bad attachment")
			return real(inbound)

		with patch.object(mail.InboundMail, "process", fail_first):
			_check(FakeIMAP({5: first, 6: second}))
		self.assertFalse(_stored(first))
		self.assertTrue(_stored(second))
		self.assertEqual(frappe.db.get_global(mail.SPAM_PLACE + INFO), "7:6")

	def test_a_mail_that_cannot_be_read_does_not_stop_the_rest(self):
		_answer("customer")
		second = _raw("b@example.org", SALES)
		with patch.object(mail, "InboundMail", side_effect=[ValueError("unreadable"), mail.InboundMail(second, frappe.get_doc("Email Account", INFO))]):
			_check(FakeIMAP({5: b"junk", 6: second}))
		self.assertTrue(_stored(second))

	def test_an_empty_fetch_is_tried_again(self):
		_answer("spam")
		imap = FakeIMAP({5: _raw("a@example.org", SALES)})
		with patch.object(imap, "uid", side_effect=[("OK", [b"5"]), ("OK", [None])]):
			_check(imap)
		self.assertFalse(frappe.db.get_global(mail.SPAM_PLACE + INFO))

	def test_each_run_starts_where_the_last_stopped(self):
		_answer("spam")
		imap = FakeIMAP({5: _raw("a@example.org", SALES)})
		_check(imap)
		_check(imap)
		self.assertEqual(imap.fetches, ["(BODY.PEEK[])"], "the newest mail is not read twice")

	def test_a_mail_also_in_the_inbox_is_not_kept_twice(self):
		_answer("customer")
		raw = _raw("buyer@example.org", SALES)
		_pull(INFO, (raw, 900))
		_check(FakeIMAP({5: raw}))
		self.assertEqual(len(_stored(raw)), 1)
		self.assertEqual(frappe.db.get_value("Communication", _stored(raw)[0].name, "uid"), 900)

	def test_nothing_runs_with_no_folder_or_no_provider(self):
		with patch.object(mail, "enqueue") as enqueue, hooks(mail.SCREEN_HOOK, []):
			mail.check_spam_folders()
		enqueue.assert_not_called()
		_settings(spam_folder="")
		with patch.object(mail, "enqueue") as enqueue, hooks(mail.SCREEN_HOOK, [f"{HERE}.provider"]):
			mail.check_spam_folders()
		enqueue.assert_not_called()
