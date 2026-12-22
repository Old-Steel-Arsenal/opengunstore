"""Fix grammar on a CRM Lead or Deal: an extension corrects the English of what the employee wrote in CRM's
mail composer, and the employee applies or drops the changes.

The core writes nothing itself. An extension registers ``gunshop_crm_reply_polish_ready`` (the button shows)
and ``gunshop_crm_reply_polish`` (the corrected paragraphs; docs/extensions/hooks.md). The page sends the
plain paragraphs above the quote; the user's signature at their end, a paragraph that holds something
``crm.sensitive`` blanks, and an empty one are not sent and stay as they are. A corrected paragraph is kept
only when every number, amount, email address and link in it is the same as in what the employee wrote
(:func:`fact_problems`); any other comes back unchanged. Nothing is saved and nothing is sent.
"""
from __future__ import annotations

import re
from collections import Counter

import frappe
from frappe import _

from ffl_core.crm import installed, sensitive
from ffl_core.crm.reply_draft import record, signature_html
from ffl_core.utils import html_to_plain_text

READY_HOOK = "gunshop_crm_reply_polish_ready"
POLISH_HOOK = "gunshop_crm_reply_polish"
PARAGRAPH_LIMIT, TEXT_LIMIT = 40, 6000
FAILED = "Couldn't check the grammar. Send it as written or edit it by hand."

# A word with a digit in it ("$1,299.99", "P365", "9mm", "#22717", "12/15"), an email address, a link (with or
# without http) or a number written as a word ("two", "five hundred", "a dozen").
_NUMBER_WORDS = ("zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
	"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
	"million|dozen|half|once|twice")
_FACT = re.compile(r"https?://\S+|\S+@\S+\.\S+|\S*\d\S*"
	r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|us|gov|edu|io|co|info|biz|shop|store)\b(?:/\S*)?"
	rf"|\b(?:{_NUMBER_WORDS})\b", re.I)
# "20$" and "120-150$", as some write them, are "$20" and "$120-$150".
_DOLLARS = re.compile(r"\$?([\d,.]*\d)(?:\$?([-–])\$?([\d,.]*\d))?\$?")
_EDGES = ".,;:!?()[]{}\"'“”‘’…"


def facts(text: str) -> Counter:
	"""The numbers, amounts, email addresses and links in *text*, as written, without the punctuation around
	them and with the dollar sign in front."""
	found = (_dollar_first(t.strip(_EDGES)) for t in _FACT.findall(text or ""))
	return Counter(t.lower() if t.isalpha() else t for t in found if t)


def _dollar_first(word: str) -> str:
	amount = _DOLLARS.fullmatch(word) if "$" in word else None
	return "$" + amount[1] + (f"-${amount[3]}" if amount[3] else "") if amount else word


def fact_problems(before: str, after: str) -> list[str]:
	"""What a correction changed that it must not, in words for the model on a retry (empty when it is fine)."""
	out = []
	was, now = facts(before), facts(after)
	if was - now:
		out.append("these were changed or left out: " + ", ".join(sorted((was - now).elements())))
	if now - was:
		out.append("these are not in what the employee wrote: " + ", ".join(sorted((now - was).elements())))
	return out


def ready() -> bool:
	"""Whether any provider has Fix grammar on (no network call)."""
	if not installed():
		return False
	for hook in frappe.get_hooks(READY_HOOK):
		try:
			if frappe.get_attr(hook)():
				return True
		except Exception:
			frappe.log_error(title=f"{READY_HOOK} provider failed: {hook}")
	return False


def _squash(text: str) -> str:
	return re.sub(r"\s+", "", text or "")


def _signature_start(texts: list[str]) -> int:
	"""Where the user's signature starts in *texts* (their count when it is not at their end)."""
	sig = _squash(html_to_plain_text(signature_html()))
	if not sig:
		return len(texts)
	tail = ""
	for i in range(len(texts) - 1, -1, -1):
		tail = _squash(texts[i]) + tail
		if tail == sig:
			return i
		if len(tail) > len(sig):
			break
	return len(texts)


def _ask(texts: list[str]) -> list[str]:
	"""The first provider's corrected paragraphs, one per paragraph given; a refusal is raised as given."""
	for hook in frappe.get_hooks(POLISH_HOOK):
		try:
			answer = frappe.get_attr(hook)({"paragraphs": texts})
		except Exception:
			frappe.log_error(title=f"{POLISH_HOOK} provider failed: {hook}")
			continue
		if not isinstance(answer, dict):
			continue
		if answer.get("refused"):
			frappe.throw(str(answer["refused"]), title=_("Fix grammar"))
		got = answer.get("paragraphs")
		if isinstance(got, list) and len(got) == len(texts) and all(isinstance(p, str) for p in got):
			return got
	frappe.throw(_(FAILED), title=_("Fix grammar"))


def polish(doctype: str, name: str, paragraphs: list) -> dict:
	"""The Fix grammar button: ``{"changes": [{"index", "before", "after"}], "dropped"}``, one change per
	paragraph the provider corrected; ``dropped`` counts corrections left out because they changed a fact. *paragraphs* are the composer's paragraphs above the quote, in order, each
	``{"text", "plain"}``: only a plain one (text and line breaks, nothing else) may be sent."""
	record(doctype, name, "write")
	if not ready():
		frappe.throw(_(FAILED), title=_("Fix grammar"))
	if not isinstance(paragraphs, list) or len(paragraphs) > PARAGRAPH_LIMIT \
			or not all(isinstance(p, dict) and isinstance(p.get("text"), str) for p in paragraphs) \
			or sum(len(p["text"]) for p in paragraphs) > TEXT_LIMIT:
		frappe.throw(_("This reply is too long to check."), title=_("Fix grammar"))
	texts = [p["text"] for p in paragraphs]
	end = _signature_start(texts)
	sent = [i for i in range(end)
		if paragraphs[i].get("plain") and texts[i].strip() and not _sensitive(texts[i])]
	# A number split over two paragraphs is still one number: with one, nothing is sent.
	if not sent or _sensitive(" ".join(texts[i] for i in sent)):
		return {"changes": [], "dropped": 0}
	fixed = _ask([texts[i] for i in sent])
	changes, dropped = [], 0
	for i, after in zip(sent, fixed):
		before, after = texts[i], after.strip()
		if not after or after == before.strip():
			continue
		if fact_problems(before, after):
			dropped += 1
			continue
		# the line breaks around the text (a blank line before the signature) stay as they were
		lead, trail = before[:len(before) - len(before.lstrip())], before[len(before.rstrip()):]
		changes.append({"index": i, "before": before, "after": lead + after + trail})
	return {"changes": changes, "dropped": dropped}


def _sensitive(text: str) -> bool:
	return sensitive.has_sensitive(re.sub(r"\s+", " ", text))
