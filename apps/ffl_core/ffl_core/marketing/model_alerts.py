"""The model alert version of the new-arrivals email: the same mail with the recipient's models first.

**Who.** A contact with an ``Open`` Model alert request (Marketing Request; its ``model_key`` is the
website's model page) whose model one of the announced products belongs to, and who is ``Subscribed``.
Being on the new-arrivals list is not required: someone who only asked about a model gets this version
when that model is listed, and no new-arrivals mail otherwise. The campaign's exclude tags keep a
contact out of it as they keep them out of the campaign.

**What.** Their models' products first (the first :data:`~arrivals_campaign.MAX_LISTED` listed,
cheapest first), drawn from every product the mail counts and not only from those it shows; then the
mail's usual products fill what is left. The subject names the product, or the model, and how much
else there is (:func:`subject`). One version per set of models: everyone who watches the same of the
announced models gets the same mail.

**When.** As the campaign's send is confirmed, in that transaction, under the campaign's own key
(``arrivals_campaign.started``): so each of them has their one mail of this campaign before its
audience is queued, and the campaign leaves them out. The request stays ``Open`` (a model alert
stands until it is closed); ``notified_at`` keeps when it last was answered.
"""
from __future__ import annotations

import re

import frappe
from frappe.utils import now_datetime

from ffl_core.marketing import CONTACT, REQUEST, arrivals, campaigns, mailer, requests
from ffl_core.marketing.contacts import SUBSCRIBED

NAME_CAP = 60   # of a product's name in a subject
_SPACE = re.compile(r"\s+")


def models_of(cards: list[dict]) -> dict[str, str]:
	"""{model key: label} of every model a product among *cards* belongs to."""
	return {hub["slug"]: hub["label"] for card in cards for hub in card.get("hubs") or []}


def watchers(keys, exclude_tags: list[str] | None = None) -> dict[str, list[dict]]:
	"""{email: its Open Model alert requests for one of the models *keys*} of the ``Subscribed``
	contacts, without those carrying one of *exclude_tags*. Each request is ``{name, model_key}``."""
	keys = sorted(set(keys))
	if not keys:
		return {}
	request, contact = frappe.qb.DocType(REQUEST), frappe.qb.DocType(CONTACT)
	query = (frappe.qb.from_(request).join(contact).on(contact.name == request.contact)
		.select(request.name, request.contact, request.model_key)
		.where((request.kind == requests.MODEL_ALERT) & (request.status == requests.OPEN) & request.model_key.isin(keys)
			& (contact.status == SUBSCRIBED))
		.orderby(request.contact).orderby(request.model_key))
	if exclude_tags:
		link = frappe.qb.DocType("Tag Link")
		query = query.where(request.contact.notin(frappe.qb.from_(link).select(link.document_name)
			.where((link.document_type == CONTACT) & link.tag.isin(list(exclude_tags)))))
	out: dict[str, list[dict]] = {}
	for row in query.run(as_dict=True):
		out.setdefault(row.contact, []).append({"name": row.name, "model_key": row.model_key})
	return out


def watching(cards: list[dict]) -> list[dict]:
	"""For the New arrivals page: ``[{model_key, label, people}]``, one row per model among *cards*
	that someone who would get the model alert version watches, by label."""
	labels = models_of(cards)
	people: dict[str, int] = {}
	for found in watchers(labels).values():
		for key in {request["model_key"] for request in found}:
			people[key] = people.get(key, 0) + 1
	return sorted(({"model_key": key, "label": labels[key], "people": count} for key, count in people.items()),
		key=lambda row: (row["label"].lower(), row["model_key"]))


def short(name: str, cap: int = NAME_CAP) -> str:
	"""A product's name short enough for a subject line, cut at a word."""
	name = _SPACE.sub(" ", str(name)).strip()
	if len(name) <= cap:
		return name
	cut = name[:cap]
	space = cut.rfind(" ")
	return (cut[:space] if space > cap / 2 else cut).rstrip(" ,-") + "…"


def subject(pinned: list[dict], labels: list[str], total: int) -> str:
	"""The version's subject: the product when one is pinned, else its model or two models, and how
	many more products the mail counts (``New Example Carbine just listed + 5 more``)."""
	if len(pinned) == 1:
		head = f"New {short(pinned[0]['name'])} just listed"
	elif len(labels) == 1:
		head = f"{len(pinned)} new {labels[0]} just listed"
	elif len(labels) == 2:
		head = f"New {labels[0]} & {labels[1]} just listed"
	else:
		head = "New pieces for your model alerts"
	more = max(0, total - len(pinned))
	return head + (f" + {more} more" if more else "")


def version(universe: list[dict], keys: list[str], base: dict) -> dict:
	"""The mail's variables for someone who watches the models *keys* (sorted; each is the model of at
	least one of *universe*, the cards the mail counts, first listed first): *base* (the campaign's
	variables) with their models' products first."""
	from ffl_core.marketing.arrivals_campaign import MAX_LISTED, tile

	labels = models_of(universe)
	mine = [card for card in universe if {hub["slug"] for hub in card["hubs"]} & set(keys)]
	pinned = arrivals.by_price(mine[:MAX_LISTED])
	pinned_ids = {card["id"] for card in pinned}
	rest = [card for card in universe[:MAX_LISTED] if card["id"] not in pinned_ids]
	listed = pinned + arrivals.by_price(rest[:max(0, MAX_LISTED - len(pinned))])
	shown = [labels[key] for key in keys if any(key in {hub["slug"] for hub in card["hubs"]} for card in pinned)]
	return {**base,
		"cards": [tile(card, slot, "alert" if slot <= len(pinned) else "tile") for slot, card in enumerate(listed, start=1)],
		"more": len(universe) - len(listed),
		"alert": {"subject": subject(pinned, shown, len(universe)), "labels": shown, "pinned": len(pinned)}}


def versions(doc, universe: list[dict], base: dict) -> list[tuple[str, dict, list[str]]]:
	"""(email, variables, the requests answered) for everyone who gets the model alert version of the
	campaign *doc*, in address order. *universe*: the cards the mail counts, first listed first;
	*base*: the campaign's variables."""
	made: dict[tuple, dict] = {}
	out = []
	for email, found in watchers(models_of(universe), campaigns.tag_list(doc.exclude_tags)).items():
		keys = tuple(sorted({request["model_key"] for request in found}))
		if keys not in made:
			made[keys] = version(universe, list(keys), base)
		out.append((email, made[keys], [request["name"] for request in found]))
	return out


def send(doc, universe: list[dict], base: dict) -> int:
	"""Queue the model alert version of *doc* (just confirmed, ``Sending``) for everyone it is for,
	under the campaign's key; how many were queued. A request whose mail was queued gets its
	``notified_at`` and stays ``Open``. Raises what ``mailer.send`` raises: the caller's transaction,
	which is the send's confirmation, is then rolled back with everything in it."""
	content, utm, now = campaigns.content_of(doc), campaigns.utm_of(doc), now_datetime()
	queued = 0
	for email, values, answered in versions(doc, universe, base):
		if mailer.send(email, doc.template, None, content, values, category=mailer.MARKETING, campaign=doc.name, utm=utm,
				direct_links=campaigns.direct_links(doc)):
			queued += 1
			frappe.db.set_value(REQUEST, {"name": ("in", answered)}, "notified_at", now)
	return queued
