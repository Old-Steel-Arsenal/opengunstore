"""The new-arrivals email: a Marketing Campaign whose content is products from New arrivals
(``ffl_core.marketing.arrivals``), announced to the subscribed contacts tagged ``new-arrivals``.

It is made as a draft (:func:`draft`) from the products staff picked, at most :data:`MAX_LISTED`, with
the website's answer about each of them at that moment as the campaign's variables. From there it is a
campaign like any other (preview, confirmation code, tick, pause), of the content kind :data:`KEY`
(``campaigns.Content``), which adds:

* **it is sent now or not at all**: a send time is refused, because what it shows is checked with the
  website as it is sent (:func:`problem`);
* **only while the New arrivals email is Live** (Marketing Settings › Automatic emails; Off on a new
  site and after an upgrade). In a Dry run a draft can be made and previewed, sending is refused, and
  making the draft logs a ``Would send`` event for everyone the mail would reach (:func:`record_dry_run`);
* **every product in it must still wait in New arrivals** (``arrivals.waiting``: listed since the
  email was switched, in no campaign yet), and the website must answer about each of them exactly as
  the draft shows it: sold, unpublished, a changed name, picture or price, a coupon that changed or
  ran out, no answer or part of one all refuse the send, and the list stays as it is;
* **as the send is confirmed** (:func:`started`, the transaction that makes the campaign ``Sending``):
  the products it announces leave the list (``Sent``), and so do those waiting that can no longer be
  announced (``Dropped``). The rows are locked first, so two campaigns never announce the same ones;
* **the model alert version goes first** (``ffl_core.marketing.model_alerts``): in that same
  transaction, under the campaign's key, to the subscribed contacts who asked about a model one of the
  products belongs to; the campaign then leaves them out, so nobody gets two;
* **its links go straight to the website** (the campaign's ``direct_links``), with the campaign's
  ``utm_*`` and, per tile, ``utm_content`` (the product) and ``utm_term`` (its place).

A campaign sent again to those who did not open one of these (``not_opened``) is of the same kind: it
may show only products that campaign announced, they must still be for sale and unchanged, and nothing
leaves the list for it.

Which products count toward "N new arrivals" in the mail: when staff keep the picks the page offers
(the first :data:`MAX_LISTED` that can be announced), everything that waits and can be announced, the
rest being "more on the floor"; when they pick others, only what they picked.
"""
from __future__ import annotations

import hashlib
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, get_system_timezone, now_datetime

from ffl_core.marketing import arrivals, automations, campaigns, contacts, mailer, tags, templating
from ffl_core.marketing.arrivals import KEY, LISTABLE
from ffl_core.marketing.track import with_utm

MAX_LISTED = 8   # products with a tile in one mail
HEADLINE = "Just in."   # the headline when staff type none
HEADLINE_CAP, TITLE_CAP = 140, 140   # the headline, and the campaign's name (its field's length)
CTA = "cta-shop-new-arrivals"   # the Shop New Arrivals button's utm_content
# lazy: a dry run's Would send events are written in the request that makes the draft (a list of a few
# thousand takes seconds); upgrade path: a background job.
DRY_RUN_CAP = 100_000

BODY = """<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
<tr><td style="padding:0 0 4px 0;">
<p style="margin:0 0 6px 0;font-size:11px;letter-spacing:.22em;text-transform:uppercase;color:{{ brand.accent_text }};">First look</p>
<p style="margin:0 0 18px 0;font-family:Georgia,'Times New Roman',serif;font-size:26px;line-height:1.2;font-weight:bold;color:#1c1c1c;">{{ headline }}</p>
<p style="margin:0 0 24px 0;font-size:16px;line-height:1.6;color:#3a382f;">Thanks for being with us{% if contact.first_name %}, {{ contact.first_name }}{% endif %} &#8212; here&#8217;s what just landed.{% if alert %} You asked us to tell you when we list more {{ alert.labels|join(" / ") }} &#8212; {% if alert.pinned == 1 %}it&#8217;s{% else %}they&#8217;re{% endif %} first below.{% endif %}{% if coupon %} There&#8217;s {{ coupon.label }} on it below, but not for long.{% endif %}</p>
</td></tr>
<tr><td align="center" style="padding:0;font-size:0;text-align:center;">
<!--[if mso]><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><![endif]-->
{% for card in cards %}<!--[if mso]><td width="{{ 100 if cards|length == 1 else 50 }}%" valign="top"><![endif]-->
<div style="display:inline-block;width:100%;max-width:{{ 492 if cards|length == 1 else 246 }}px;vertical-align:top;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td style="padding:0 8px 22px 8px;text-align:left;font-size:14px;">
<a href="{{ track(card.url) }}" style="text-decoration:none;color:#1c1c1c;">
<img src="{{ card.image }}" width="{{ 476 if cards|length == 1 else 230 }}" alt="" style="display:block;width:100%;height:auto;border:1px solid #d8d5cd;">
<span style="display:block;padding:9px 0 3px 0;font-size:14px;line-height:1.35;font-weight:bold;color:#1c1c1c;">{{ card.name }}</span>
<span style="display:block;font-size:14px;line-height:1.35;color:{{ brand.accent_text }};">{{ card.price }}</span>
</a></td></tr></table>
</div>
<!--[if mso]></td>{% if loop.index is even and not loop.last %}</tr><tr>{% endif %}<![endif]-->{% endfor %}
<!--[if mso]></tr></table><![endif]-->
</td></tr>
{% if more %}<tr><td style="padding:0 8px 16px 8px;font-size:13px;line-height:1.5;color:#6b6759;">&#8230;plus {{ more }} more new arrival{% if more != 1 %}s{% endif %} on the floor.</td></tr>
{% endif %}{% if coupon %}<tr><td style="padding:4px 8px 22px 8px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:2px dashed {{ brand.accent }};background-color:#fbf8f1;">
<tr><td align="center" style="padding:18px 18px 16px 18px;">
<p style="margin:0 0 8px 0;font-size:11px;letter-spacing:3px;text-transform:uppercase;color:{{ brand.accent_text }};">Limited time</p>
<p style="margin:0 0 10px 0;font-size:22px;line-height:1.25;font-weight:bold;color:#1c1c1c;">{{ coupon.label }} your order{% if coupon.minimum %} on orders over ${{ coupon.minimum }}{% endif %}</p>
<p style="margin:0 0 6px 0;font-size:13px;color:#3a382f;">Use code</p>
<p style="margin:0 0 10px 0;font-family:Courier,monospace;font-size:26px;line-height:1.1;font-weight:bold;letter-spacing:2px;color:#1c1c1c;">{{ coupon.code }}</p>
{% if coupon.expires %}<p style="margin:0;font-size:13px;color:#6b6759;">Expires {{ coupon.expires }}</p>{% endif %}
{% if coupon.excluded %}<p style="margin:6px 0 0 0;font-size:13px;color:#6b6759;">Not valid on every item above.</p>{% endif %}
</td></tr></table>
</td></tr>
{% endif %}<tr><td align="center" style="padding:4px 8px 8px 8px;">
<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr><td align="center" style="background-color:{{ brand.accent_text }};">
<a href="{{ track(shop_url) }}" style="display:inline-block;padding:15px 34px;font-size:16px;font-weight:bold;letter-spacing:1px;color:#ffffff;text-decoration:none;text-transform:uppercase;">Shop New Arrivals</a>
</td></tr></table>
</td></tr>
</table>"""

automation = automations.register(automations.Automation(
	key=KEY, label="Featured products", template=KEY, category=mailer.MARKETING,
	default=templating.Stored(
		subject=("{% if alert %}{{ alert.subject }}{% elif subject is defined and subject %}{{ subject }}"
			"{% elif total == 1 %}New arrival: {{ cards[0].name }}"
			"{% else %}{{ total }} new arrivals just hit the floor{% endif %}"),
		preheader="A first look at what just landed at {{ brand.name }}.",
		body=BODY),
	sample={
		"headline": HEADLINE, "subject": "",
		"cards": [
			{"id": 101, "name": "Example Rifle, walnut stock", "price": "$1,295.00",
				"url": "https://example.com/product/example-rifle/?utm_content=101&utm_term=tile01",
				"image": "https://example.com/wp-content/uploads/example-rifle.jpg"},
			{"id": 102, "name": "Example Pistol", "price": "Add to cart to see price",
				"url": "https://example.com/product/example-pistol/?utm_content=102&utm_term=tile02",
				"image": "https://example.com/wp-content/uploads/example-pistol.jpg"},
		],
		"total": 3, "more": 1, "counted": [101, 102, 103],
		"shop_url": "https://example.com/shop/?orderby=date&utm_content=cta-shop-new-arrivals",
		"coupon": {"code": "EXAMPLE20", "label": "$20 off", "minimum": "100", "expires": "Saturday, Dec 12 at 11:59pm PST",
			"excluded": True},
		"alert": None,
	},
))


# ── what the mail shows ───────────────────────────────────────────────────────────────────────────────


def tile(card: dict, slot: int, term: str = "tile") -> dict:
	"""One product as the template prints it, from the website's card: its page with ``utm_content``
	(the product) and ``utm_term`` (*term* and its place), its picture, its name, and the price label
	the website gave (never a price of the POS's own)."""
	return {"id": card["id"], "name": card["name"], "price": card["price_label"], "image": card["image"],
		"url": with_utm(card["url"], {"utm_content": str(card["id"]), "utm_term": f"{term}{slot:02d}"})}


def coupon_of(coupon: dict | None, shown: list[int] | tuple = ()) -> dict | None:
	"""The website's coupon as the template prints it: ``minimum`` is "" when there is none, ``expires``
	the moment it stops working, in words, or "", ``excluded`` True when it does not apply to one of the
	products *shown* (their ids)."""
	if not coupon:
		return None
	minimum, expires = flt(coupon["minimum"]), ""
	if coupon["expires_at"]:
		# lazy: printed in the POS's time zone, which is the website's for one store; upgrade path: the
		# website's zone in its answer.
		expires = deadline(get_datetime(coupon["expires_at"]).astimezone(ZoneInfo(get_system_timezone())))
	return {"code": coupon["code"], "label": coupon["label"], "minimum": f"{minimum:,.0f}" if minimum > 0 else "",
		"expires": expires, "excluded": bool(set(shown) & set(coupon["excluded_ids"]))}


def deadline(at) -> str:
	"""A moment in words, as the coupon panel prints it: ``Friday, Jan 1 at 11:59pm PST``."""
	return f"{at:%A, %b} {at.day} at {at.hour % 12 or 12}:{at:%M}{'am' if at.hour < 12 else 'pm'} {at:%Z}"


def values_of(universe: list[dict], listed: list[dict], answer: dict, headline: str = "", subject: str = "") -> dict:
	"""The campaign's variables: *listed* (cards, in the order they are shown) of *universe* (every
	card that counts toward "N new arrivals", kept as ``counted``), with the shop's address and the
	coupon of *answer*; *headline* and *subject* as staff typed them (empty: :data:`HEADLINE`, and the
	template's own subject)."""
	return {"headline": contacts.plain_text(headline, HEADLINE_CAP) or HEADLINE,
		"subject": contacts.plain_text(subject, templating.SUBJECT_CAP), "cards": [tile(card, slot) for slot, card in enumerate(listed, start=1)],
		"total": len(universe), "more": len(universe) - len(listed), "counted": [card["id"] for card in universe],
		"shop_url": with_utm(answer["shop_url"], {"orderby": "date", "utm_content": CTA}),
		"coupon": coupon_of(answer["coupon"], [card["id"] for card in listed]), "alert": None}


def pick(cards: list[dict], product_ids: list[int] | None = None) -> tuple[list[dict], list[dict]]:
	"""(universe, listed) for a mail that shows *product_ids* of *cards* (the waiting products'
	cards, first listed first). The picks the page offers, also when none are named: the first
	:data:`MAX_LISTED` that can be announced, and everything that can be announced counts. Other
	picks: only they count. *listed* is cheapest first."""
	listable = [card for card in cards if card["state"] == LISTABLE]
	offered = [card["id"] for card in listable[:MAX_LISTED]]
	wanted = list(dict.fromkeys(product_ids)) if product_ids is not None else offered
	chosen = [card for card in listable if card["id"] in wanted]
	universe = listable if sorted(wanted) == sorted(offered) else chosen
	return universe, arrivals.by_price(chosen)


# ── making the draft ──────────────────────────────────────────────────────────────────────────────────


def draft(product_ids: list[int], coupon: str = "", title: str = "", subject: str = "", headline: str = ""):
	"""A draft Marketing Campaign that announces *product_ids* (1 to :data:`MAX_LISTED` products that
	wait in New arrivals and can be announced), featuring *coupon* when one is named. Sends nothing.
	*title*, *subject* and *headline* are the campaign's name, the mail's subject and its headline as
	staff typed them; each left empty gets its default (:func:`default_title`, the template's subject,
	:data:`HEADLINE`).

	The website is asked now, and its answer is what the draft shows; refused when it does not answer
	whole, when it refuses the coupon, when a pick cannot be announced, and while the New arrivals
	email is Off. In a Dry run it also logs who the mail would reach (:func:`record_dry_run`)."""
	mode = automations.active_mode(KEY)
	if mode == automations.OFF:
		frappe.throw(off_reason(mode), title=_("Not created"))
	wanted = list(dict.fromkeys(product_ids or []))
	if not wanted or len(wanted) > MAX_LISTED or any(type(pid) is not int for pid in wanted):
		frappe.throw(_("Choose 1 to {0} products from Featured products.").format(MAX_LISTED), title=_("Not created"))
	try:
		answer = arrivals.check(coupon)
	except arrivals.WebsiteError:
		frappe.throw(website_down(), title=_("Not created"))
	except arrivals.CouponError as refused:
		frappe.throw(frappe.utils.escape_html(coupon_reason(refused.code, coupon)), title=_("Not created"))
	cards = [answer["cards"][int(row.web_product_id)] for row in arrivals.waiting() if int(row.web_product_id) in answer["cards"]]
	universe, listed = pick(cards, wanted)
	gone = sorted(set(wanted) - {card["id"] for card in listed})
	if gone:
		frappe.throw(_("Not in Featured products, or no longer for sale on the website: {0}.").format(
			frappe.utils.escape_html(names(gone))), title=_("Not created"))
	values = values_of(universe, listed, answer, headline, subject)
	templating.check(templating.stored(automation.template), values)
	today = now_datetime()
	doc = frappe.get_doc({"doctype": campaigns.CAMPAIGN, "key": free_key(today),
		"title": contacts.plain_text(title, TITLE_CAP) or default_title(today), "template": automation.template,
		"variables": frappe.as_json(values), "include_tags": tags.NEW_ARRIVALS, "utm_campaign": f"{KEY}-{today:%Y%m%d}"})
	doc.flags.origin = {"content": KEY, "direct_links": 1}
	doc.insert()
	if mode == automations.DRY_RUN:
		record_dry_run(doc, values)
	return doc


def default_title(today=None) -> str:
	"""The name a campaign gets when staff leave it empty: ``Featured products Dec 12``."""
	today = today or now_datetime()
	return _("Featured products {0}").format(f"{today:%b} {today.day}")


def default_subject(universe: list[dict], listed: list[dict]) -> str:
	"""The subject the template gives a mail of *listed* of *universe* when staff type none, or "" when
	it does not render without the website's answer."""
	values = {**automation.sample, "subject": "", "alert": None, "total": len(universe),
		"more": len(universe) - len(listed), "cards": [tile(card, slot) for slot, card in enumerate(listed, start=1)]}
	try:
		content = templating.stored(automation.template)
		return templating.render(templating.Stored(content.subject, "", ""), values,
			contact=templating.SAMPLE_CONTACT, brand=mailer.mail_brand(), track=lambda url: url).subject
	except (templating.TemplateError, frappe.DoesNotExistError):
		frappe.clear_last_message()
		return ""


def free_key(today) -> str:
	"""``new-arrivals-<date>``, or the first ``-2``, ``-3``… that no campaign and no mail has used."""
	return campaigns.free_key(f"{KEY}-{today:%Y-%m-%d}")


def website_down() -> str:
	return _("The website did not answer.")


def coupon_reason(code: str, coupon: str) -> str:
	named = contacts.plain_text(coupon, 60).upper()
	if code == "coupon_expired":
		return _("The coupon {0} has expired.").format(named)
	return _("The website has no coupon {0}.").format(named)


def off_reason(mode: str) -> str | None:
	"""Why nothing is sent in *mode*, or None when it is Live."""
	if mode == automations.LIVE:
		return None
	if mode == automations.DRY_RUN:
		return _("Featured products is in Dry run: nothing is sent (Marketing Settings › Automatic emails).")
	return _("Featured products is Off (Marketing Settings › Automatic emails).")


def names(product_ids) -> str:
	"""Products named for staff: the name each was last seen with, else its website id."""
	seen = dict(frappe.get_all(arrivals.ARRIVAL, filters={"name": ("in", [str(pid) for pid in product_ids])},
		fields=["name", "title"], as_list=True)) if product_ids else {}
	return ", ".join(seen.get(str(pid)) or f"#{pid}" for pid in product_ids)


# ── a dry run ─────────────────────────────────────────────────────────────────────────────────────────


def issue_of(values: dict) -> str:
	"""What stands for "this mail" in a dry run: the products it shows. Two drafts of the same products
	are one issue, so making a draft again counts nobody twice."""
	ids = ",".join(str(pid) for pid in sorted(card["id"] for card in values["cards"]))
	return f"{KEY}:{hashlib.sha256(ids.encode()).hexdigest()[:10]}"


def record_dry_run(doc, values: dict) -> int:
	"""Log a ``Would send`` event for everyone *doc* would reach if it were sent now, keyed
	``dry:sent:<issue>:<email>`` (:func:`issue_of`); how many were new. Nothing is queued, and the
	``dry:`` keys never take a live key."""
	issue = issue_of(values)
	logged = 0
	for email, version in would_reach(doc, values):
		logged += bool(contacts.log_event(email, automations.WOULD_SEND, mail=KEY, campaign=f"{automations.DRY}{issue}",
			dedupe_key=f"{automations.DRY}sent:{issue}:{email}",
			detail=contacts.event_detail(category=mailer.MARKETING, draft=doc.name, version=version)))
	return logged


def would_reach(doc, values: dict) -> list[tuple[str, str]]:
	"""(email, version) for everyone *doc* would mail if it were sent now: those who would get the
	model alert version (version: the models pinned for them), then the rest of its audience
	(version ``""``)."""
	from ffl_core.marketing import model_alerts

	alerted = [(email, ", ".join(version["alert"]["labels"]))
		for email, version, _answered in model_alerts.versions(doc, counted_cards(values), values)]
	return alerted + [(email, "") for email in campaigns.pending(doc, DRY_RUN_CAP, skip=tuple(email for email, _v in alerted))]


def counted_cards(values: dict, answer: dict | None = None) -> list[dict]:
	"""The cards the mail with the variables *values* counts, first listed first: from the website's
	*answer*, else from its last answer on file."""
	ids = values["counted"]
	if answer:
		return [answer["cards"][pid] for pid in ids]
	rows = {int(row.web_product_id): row for row in frappe.get_all(arrivals.ARRIVAL,
		filters={"name": ("in", [str(pid) for pid in ids])}, fields=list(arrivals.FIELDS))}
	return [arrivals.card_of(rows[pid]) for pid in ids if pid in rows]


# ── the campaign's content kind ───────────────────────────────────────────────────────────────────────


def shown(doc) -> tuple[list[dict], list[int]] | None:
	"""(the tiles, the ids of every product counted) in *doc*'s variables, or None when they are not
	what :func:`draft` writes."""
	try:
		values = templating.variables(doc.variables)
	except templating.TemplateError:
		frappe.clear_last_message()
		return None
	cards, counted = values.get("cards"), values.get("counted")
	if not isinstance(cards, list) or not cards or len(cards) > MAX_LISTED or not isinstance(counted, list):
		return None
	ids = [card.get("id") if isinstance(card, dict) else None for card in cards]
	if any(type(pid) is not int for pid in [*ids, *counted]) or len(set(ids)) != len(ids) or len(set(counted)) != len(counted):
		return None
	if not set(ids) <= set(counted) or values.get("total") != len(counted) or values.get("more") != len(counted) - len(ids):
		return None
	return cards, counted


def problem(doc) -> str | None:
	"""Why the new-arrivals campaign *doc* cannot be sent as it is right now, or None (module
	docstring). A ``Draft`` is checked in full, the website included; a campaign already confirmed
	only for the email still being Live; one that is over is not checked."""
	if doc.status in (campaigns.DONE, campaigns.CANCELLED):
		return None
	if doc.status == campaigns.DRAFT and doc.scheduled_at:
		return _("A Featured products campaign is sent now, not at a later time: what it shows is checked with the "
			"website as it is sent. Clear the send time.")
	off = off_reason(automations.active_mode(KEY))
	if off or doc.status != campaigns.DRAFT:
		return off
	again = _("Create the campaign again from Featured products.")
	content = shown(doc)
	if content is None:
		return _("This campaign does not show products from Featured products.") + " " + again
	cards, counted = content
	ids = [card["id"] for card in cards]
	asked = counted
	if doc.not_opened:   # sent again: what that campaign announced, and only what it shows is checked
		asked = counted = ids
		announced = frappe.get_all(arrivals.ARRIVAL, filters={"campaign": announcer(doc.not_opened), "status": arrivals.SENT},
			pluck="name")
		left = [pid for pid in ids if str(pid) not in announced]
	else:
		waiting = [int(row.web_product_id) for row in arrivals.waiting()]
		left = [pid for pid in counted if pid not in waiting]
		asked = list(dict.fromkeys([*counted, *waiting]))   # the others too: started() drops those no longer for sale
	if left:
		return _("Already in another campaign, or no longer in Featured products: {0}.").format(names(left)) + " " + again
	values = templating.variables(doc.variables)
	coupon = values.get("coupon") if isinstance(values.get("coupon"), dict) else None
	try:
		answer = arrivals.fetch_cards(asked, (coupon or {}).get("code") or "")
	except arrivals.WebsiteError:
		return website_down()
	except arrivals.CouponError as refused:
		return coupon_reason(refused.code, coupon["code"]) + " " + again
	gone = [pid for pid in counted if answer["cards"][pid]["state"] != LISTABLE]
	if gone:
		return _("No longer for sale on the website: {0}.").format(names(gone)) + " " + again
	changed = [card["id"] for slot, card in enumerate(cards, start=1) if not same(card, answer["cards"][card["id"]], slot)]
	if changed:
		return _("Changed on the website since this campaign was made: {0}.").format(names(changed)) + " " + again
	if values.get("coupon") != coupon_of(answer["coupon"], ids):
		return _("The coupon changed on the website since this campaign was made.") + " " + again
	if values.get("shop_url") != with_utm(answer["shop_url"], {"orderby": "date", "utm_content": CTA}):
		return _("The shop's address changed on the website since this campaign was made.") + " " + again
	doc.flags.arrivals_answer = answer   # for started(), which follows in the same request
	return None


def announcer(campaign: str) -> str:
	"""The campaign that announced what *campaign* shows: itself, or, for one sent again (and again),
	the first of the line, the only one the products' rows name."""
	for _step in range(20):   # a line of resends is a handful long; the bound only ends a loop in the data
		earlier = frappe.db.get_value(campaigns.CAMPAIGN, campaign, "not_opened")
		if not earlier or earlier == campaign:
			break
		campaign = earlier
	return campaign


def same(shown_card: dict, card: dict, slot: int) -> bool:
	"""True when the tile *shown_card* is what the website's *card* makes in a place *slot* (as a
	plain tile or as a pinned one)."""
	return any(all(shown_card.get(key) == value for key, value in tile(card, slot, term).items()) for term in ("tile", "alert"))


def started(doc) -> None:
	"""*doc* has just become ``Sending``, in this transaction: the products it shows leave New
	arrivals, with those waiting that can no longer be announced (by the website's answer to the check
	that came just before), after the model alert version has been queued for those it is for
	(``model_alerts.send``). The rows are locked first; when one
	of the campaign's products is no longer waiting (another campaign took it since the check), the
	send is refused and the request's rollback undoes it. Nothing leaves the list for a campaign sent
	again to who did not open another."""
	if doc.not_opened:
		return
	rows = {int(row.web_product_id): row for row in arrivals.waiting(for_update=True)}
	cards, counted = shown(doc) or ([], [])
	ids = [card["id"] for card in cards]
	taken = [pid for pid in counted if pid not in rows]
	if not ids or taken:
		frappe.throw(_("Already in another campaign, or no longer in Featured products: {0}.").format(
			frappe.utils.escape_html(names(taken))), title=_("Not sent"))
	arrivals.close([rows[pid].name for pid in ids], arrivals.SENT, doc.name)
	answer = doc.flags.get("arrivals_answer")
	if not answer:   # not reached through the check (problem), which always comes first
		frappe.throw(_("Preview this campaign again."), title=_("Not sent"))
	from ffl_core.marketing import model_alerts

	values = templating.variables(doc.variables)
	model_alerts.send(doc, counted_cards(values, answer), values)
	answered = answer["cards"]
	arrivals.close([row.name for pid, row in rows.items()
		if pid not in counted and pid in answered and answered[pid]["state"] != LISTABLE],
		arrivals.DROPPED, doc.name)


campaigns.register_content(KEY, campaigns.Content(problem=problem, started=started))
