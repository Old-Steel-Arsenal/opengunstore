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

# A word with a digit in it ("$1,299.99", "P365", "9mm", "#22717", "12/15"), an email address or a link.
_FACT = re.compile(r"https?://\S+|\S+@\S+\.\S+|\S*\d\S*")
_EDGES = ".,;:!?()[]{}\"'“”‘’…"


def facts(text: str) -> Counter:
	"""The numbers, amounts, email addresses and links in *text*, as written, without the punctuation around
	them."""
	return Counter(t.strip(_EDGES) for t in _FACT.findall(text or "") if t.strip(_EDGES))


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
	"""The Fix grammar button: ``{"changes": [{"index", "before", "after"}]}``, one per paragraph the
	provider corrected. *paragraphs* are the composer's paragraphs above the quote, in order, each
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
		if paragraphs[i].get("plain") and texts[i].strip() and not sensitive.has_sensitive(texts[i])]
	if not sent:
		return {"changes": []}
	fixed = _ask([texts[i] for i in sent])
	changes = []
	for i, after in zip(sent, fixed):
		before, after = texts[i], after.strip()
		if after and after != before.strip() and not fact_problems(before, after):
			# the line breaks around the text (a blank line before the signature) stay as they were
			lead, trail = before[:len(before) - len(before.lstrip())], before[len(before.rstrip()):]
			changes.append({"index": i, "before": before, "after": lead + after + trail})
	return {"changes": changes}
