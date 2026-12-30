"""Frappe CRM on the POS — install / migrate plumbing.

Owns: the custom fields (``CUSTOM_FIELDS``), the Lead Mail Settings default, the team mail
setup (``crm.team.apply``: staff Reply-To, team mailboxes in User Emails), the same-site
ERPNext CRM Settings (on, this site, ``sync_products`` off), CRM's currency, the deal stages, moving CRM's own
"create lead from incoming email" switch to ours, the Contact page's Email button, the Deal page's customer card and
Open order and Add want buttons and its Hold gun menu (:func:`apply_pos_link`, following Lead Mail Settings ›
crm_pos_link and crm_deal_holds), and the one-off backfill that makes every Item a CRM Product.

Runs at ffl_core's after_install and after_migrate, and when ``crm`` is installed on a site that
already has ffl_core (after_app_install): an existing store gets Frappe CRM with the release that
brought this package (``bench install-app crm`` in deploy/prod/auto_deploy.sh). Without CRM on the
site it does nothing.

Custom fields: ``create_custom_fields`` (module None, not the fixture) — the route setup/custody.py
documents; a fixture would also fail on a site where CRM's DocTypes do not exist yet.

ERPNext CRM Settings is written field by field, not saved: its save (CRM's controller) also
grants Sales User and Sales Manager write / create / delete on Item, which the POS does not
give its counter. The three setup steps of that save we need (CRM's custom fields, the
Quotation "to" option, CRM's Create Quotation script) are called directly.
"""
from __future__ import annotations

import json
import os

import frappe
from frappe.utils import cint

from ffl_core.crm import TITLE, installed, pos_link_on, team, version
from ffl_core.crm.customer import CARD_FIELD
from ffl_core.crm.deal import SERIAL_FIELD
from ffl_core.crm.deals import DEAL, DONE, DONE_TYPE, STATUS
from ffl_core.crm.gunbroker import MORE_MSGIDS_FIELD, MSGID_FIELD
from ffl_core.crm.inquiries import EVENT_FIELD
from ffl_core.crm.mail import AUTO_LEAD, CATEGORY, CATEGORY_FIELD, LEAD, OTHER_MAIL, SETTINGS
from ffl_core.crm import memory
from ffl_core.crm import arrival_draft
from ffl_core.crm import matches
from ffl_core.crm import my_note
from ffl_core.crm import notes
from ffl_core.crm.orders import DEAL_FIELD
from ffl_core.crm import sell_requests
from ffl_core.crm import unread
from ffl_core.crm.web_orders import ORDER as WEB_ORDER, WON_BY

CRM_SETTINGS = "ERPNext CRM Settings"
FCRM_SETTINGS = "FCRM Settings"
SEEDED_FLAG = "ffl_crm_settings_seeded"
BACKFILL_FLAG = "ffl_crm_backfill_done"
DEAL_STAGES_FLAG = "ffl_crm_deal_stages_done"
# CRM's stock deal stages and what they become. A stage dropped hands its deals to the one named.
RENAMED_STAGES = {"Qualification": "New", "Demo/Making": "Talking", "Proposal/Quotation": "Quoted"}
DROPPED_STAGES = {"Negotiation": "Talking", "Ready to Close": "Quoted"}
DEAL_STAGES = ("New", "Talking", "Quoted", "Done", "Won", "Lost")   # Done: ensure_done_status
MAIL_CATEGORIES = ("Automated", "Blocked", "Distributor", "Dealer", "GunBroker", "Marketing", "Notification",
	"Our store", "Vendor", "Other")
CATEGORY_RULES = {"gunbroker.com": "GunBroker", "rsrgroup.com": "Distributor"}
LEAD_SOURCES = ("Website", "GunBroker")
MAIL_SETUP_FLAG = "ffl_crm_other_mail_seeded"
VIEWS_FLAG = "ffl_crm_views_seeded"
SELL_VIEW_FLAG = "ffl_crm_sell_view_seeded"
SELL_VIEW = "Sell requests"
FOLLOW_UPS_FLAG = "ffl_crm_follow_ups_seeded"
# CRM's switches that keep a lead's / deal's communication status: answered mail Replied, new mail Open.
# Inbox (ensure_sidebar_views) lists the Open ones, so it needs both.
FOLLOW_UP_SWITCHES = ("auto_mark_replied_on_response", "auto_reopen_on_new_communication")
FOLLOW_UPS = "My follow-ups"   # an earlier version's shared Deals view
# The shared views staff work from (ensure_sidebar_views).
INBOX = "Inbox"
MY_CONVERSATIONS = "My conversations"
NEW_CUSTOMERS = "New customers"   # an earlier version's shared Leads view
SIDEBAR_FLAG = "ffl_crm_sidebar_seeded"
# My conversations: every conversation assigned to me. CRM makes the latest assignee the owner, so a
# clerk who adds a colleague stops owning it but is still on it. Earlier versions filtered on the owner.
# Operators as CRM's filter panel names them (LIKE, not like): one it does not know shows as a greyed-out Equals.
MINE = {"_assign": ["LIKE", "%@me%"]}
MINE_BEFORE = ({"deal_owner": "@me"}, {"_assign": ["like", "%@me%"]})   # by owner; by assignment, lowercase
DONE_FLAG = "ffl_crm_done_status_seeded"
WAITING = "awaiting_reply_since"   # CRM's own (16.5): when the customer's unanswered mail came in
# CRM's own morning email (FCRM Settings › enable_morning_digest, on by default since CRM 16.5): off once
# per site, because crm.digest is the store's daily mail and redacts what it carries; CRM's does not.
MORNING_DIGEST = "enable_morning_digest"
MORNING_DIGEST_FLAG = "ffl_crm_morning_digest_off"
# CRM 16.9 writes, on every migrate, a public OAuth Client for Frappe Cloud's AI gateway with every scope
# and no consent screen (crm.api.connector.ensure_gateway_client). The store's AI clients sign in through
# its own MCP server; this one goes as soon as it is saved (hooks: OAuth Client on_update), whichever
# app's after_migrate runs first, and on every migrate.
GATEWAY_CLIENT = "mcp-gateway"
# A deal is titled, listed first and searched by the person's name (lead_name, which crm.deals fills),
# as a lead is; CRM's own Deal title is the organization, empty for a person. Kept on every migrate.
DEAL_PROPERTIES = (
	(None, "title_field", "lead_name", "Data"),
	("lead_name", "label", "Full Name", "Data"),
)
NAME_COLUMN = {"label": "Full Name", "type": "Data", "key": "lead_name", "width": "12rem"}
DEAL_COLUMNS_FLAG = "ffl_crm_deal_name_columns_done"
DEAL_FILTER_FLAG = "ffl_crm_deal_name_filter_done"
BACKFILL_JOB = "ffl_crm_product_backfill"
# CRM's own per-page customization (a CRM Form Script record): the Email button on a Contact page.
CONTACT_SCRIPT = "OpenGunstore: Email a contact"
CONTACT_SCRIPT_JS = """function setupForm({ doc, call, router }) {
	return {
		actions: [{
			label: __("Email"),
			onClick: async () => {
				const deal = await call("ffl_core.api.crm.open_deal", { contact: doc.name })
				router.push({ name: "Deal", params: { dealId: deal }, hash: "#emails" })
			},
		}],
	}
}
"""
# The Deal page's customer card, Open order and Add want buttons, and Hold gun in its "..." menu while
# Lead Mail Settings › Hold guns for deals is on (crm/holds.py): a CRM Form Script, on while the switch is.
DEAL_SCRIPT = "OpenGunstore: Deal to POS"
_DEAL_SCRIPT_TEMPLATE = """class CRMDeal {
	onLoad() {
		if (this.doc.__newDocument) return
		if (this.doc.%(sell)s) {
			// A gun offered to the store (crm/sell_requests.py): buying it, not selling.
			if (!this.doc.%(acquisition)s && !this.doc.%(receipt)s) {
				this.actions.push({ label: __("Make offer"), onClick: () => this.fflMakeOffer() })
				this.actions.push({ label: __("Seller accepted"), onClick: () => this.fflSellerAccepted() })
				this.actions.push({ label: __("Receive gun"), onClick: () => this.fflReceiveGun() })
			}
		} else {
			this.actions.push({ label: __("Open order"), onClick: () => this.fflOpenOrder() })
			this.actions.push({ label: __("Add want"), onClick: () => this.fflAddWant() })
%(hold_menu)s		}
		this.fflLoadCard()
	}
	fflError(e) {
		toast.error(e.messages?.[0] || e.message || __("Something went wrong."))
	}
	fflLoadCard() {
		call("ffl_core.api.crm.deal_customer_summary", { deal: this.doc.name })
			.then((summary) => this.setFieldHtml("%(card)s", summary.html))
			.catch((e) => this.fflError(e))
		if (this.doc.%(sell)s) this.fflShowSell(call("ffl_core.api.crm.sell_request_card", { deal: this.doc.name }))
	}
	fflShowSell(request) {
		return request.then((card) => { this.setFieldHtml("%(sell_card)s", card.html); return card })
			.catch((e) => this.fflError(e))
	}
	fflMakeOffer() {
		formDialog({
			title: __("Make offer"),
			fields: [{ fieldname: "amount", fieldtype: "Currency", label: __("Offer"), reqd: 1 }],
			defaults: { amount: this.doc.%(offer)s || undefined },
			submitLabel: __("Save offer"),
			onSubmit: async (data) => {
				try {
					const card = await call("ffl_core.api.crm.make_sell_offer", { deal: this.doc.name, amount: data.amount })
					this.setFieldHtml("%(sell_card)s", card.html)
				} catch (e) {
					throw new Error(e.messages?.[0] || e.message)
				}
			},
		})
	}
	fflSellerAccepted() {
		this.fflShowSell(call("ffl_core.api.crm.sell_offer_accepted", { deal: this.doc.name }))
	}
	fflReceiveGun() {
		return this.fflWithCustomer(async () => {
			await call("ffl_core.api.crm.sell_gun_intake", { deal: this.doc.name })
			window.location.href = "/app/point-of-sale?ffl_crm_deal=" + encodeURIComponent(this.doc.name)
		}, __("Who is the seller?"))
	}
	async fflWithCustomer(next, title) {
		try {
			const linked = await call("ffl_core.api.crm.ensure_deal_customer", { deal: this.doc.name })
			if (linked.customer) return await next()
			const choose = (args) => async (close) => {
				close()
				try {
					await call("ffl_core.api.crm.ensure_deal_customer", { deal: this.doc.name, ...args })
					this.fflLoadCard()
					await next()
				} catch (e) {
					this.fflError(e)
				}
			}
			createDialog({
				title: title || __("Who is the buyer?"),
				html: linked.html,
				actions: [
					...linked.matches.map((m) => ({
						label: m.banned ? __("Use {0} (Banned)", [m.customer_name]) : __("Use {0}", [m.customer_name]),
						variant: "solid",
						theme: m.banned ? "red" : undefined,
						onClick: choose({ customer: m.name }),
					})),
					{
						label: __("Create customer"),
						variant: linked.matches.length ? "outline" : "solid",
						onClick: choose({ create: 1 }),
					},
				],
			})
		} catch (e) {
			this.fflError(e)
		}
	}
	fflOpenOrder() {
		return this.fflWithCustomer(() => this.fflGoToOrder())
	}
	fflAddWant() {
		formDialog({
			title: __("Add want"),
			fields: [
				{ fieldname: "keywords", fieldtype: "Data", label: __("Keywords"), placeholder: __("P228, Mosin 91/30") },
				{ fieldname: "item", fieldtype: "Link", options: "Item", label: __("Item (optional)") },
				{ fieldname: "budget", fieldtype: "Currency", label: __("Budget") },
				{ fieldname: "notes", fieldtype: "Small Text", label: __("Notes") },
			],
			submitLabel: __("Add want"),
			onSubmit: async (data) => {
				if (!data.keywords && !data.item) throw new Error(__("Fill in keywords or an item."))
				try {
					await call("ffl_core.api.crm.add_want", { deal: this.doc.name, ...data })
				} catch (e) {
					throw new Error(e.messages?.[0] || e.message)
				}
				toast.success(__("Added. You get a task when something that fits arrives."))
			},
		})
	}
	fflEsc(s) {
		return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c])
	}
	async fflManager(info) {
		if (info.self_approves) return {}
		const people = info.approvers || []
		const data = await formDialog({
			title: __("Manager approval"),
			fields: [
				{ fieldname: "approver", fieldtype: "Select", label: __("Manager"), reqd: 1,
					options: people.map((p) => ({ label: p.full_name, value: p.user })) },
				{ fieldname: "secret", fieldtype: "Password", label: __("PIN or password"), reqd: 1 },
			],
			submitLabel: __("Approve"),
		})
		if (!data || !data.approver || !data.secret) return null
		const p = people.find((x) => x.user === data.approver) || {}
		return p.has_pin && !p.pin_off ? { approver: data.approver, pin: data.secret } : { approver: data.approver, password: data.secret }
	}
	fflHoldGun() {
		return this.fflWithCustomer(() => this.fflHoldDialog())
	}
	async fflHoldDialog() {
		let info
		try {
			info = await call("ffl_core.api.crm.deal_holds", { deal: this.doc.name })
		} catch (e) {
			return this.fflError(e)
		}
		if (!info.guns.length && !info.enabled) return toast.error(__("Holding guns for deals is off. A manager can turn it on in Lead Mail Settings."))
		const esc = (s) => this.fflEsc(s)
		const fields = [], defaults = {}, free = [], mine = []
		info.guns.forEach((g, i) => {
			const label = g.item_name + " · " + g.serial
			const key = "ffl_gun_" + i
			if (g.hold) {
				mine.push(g)
				fields.push({ fieldname: key, fieldtype: "HTML", options: "<div>" + esc(label) + "</div><div class='text-ink-gray-5'>"
					+ esc(__("Held until {0}", [g.hold.expires_label])) + "</div>" })
			} else if (g.blocked || !info.enabled) {
				fields.push({ fieldname: key, fieldtype: "HTML", options: "<div>" + esc(label) + "</div><div class='text-ink-gray-5'>"
					+ esc(g.blocked || __("Holding guns for deals is off. A manager can turn it on in Lead Mail Settings.")) + "</div>" })
			} else {
				free.push([g, key])
				fields.push({ fieldname: key, fieldtype: "Check", label: label })
				defaults[key] = 1
			}
		})
		// A gun not on the deal yet is picked here: holding it puts it on a product line too.
		// First the ones in stock that fit what the customer wants (crm/matches.py), one tick each.
		const matched = []
		if (info.enabled) {
			const card = await call("ffl_core.api.crm.matches_card", { doctype: "CRM Deal", name: this.doc.name }).catch(() => ({ guns: [] }))
			card.guns.filter((m) => !info.guns.some((g) => g.serial === m.serial)).forEach((m, i) => {
				matched.push([m.serial, "ffl_match_" + i])
				fields.push({ fieldname: "ffl_match_" + i, fieldtype: "Check", label: m.label })
			})
		}
		if (info.enabled) fields.push({ fieldname: "ffl_new_gun", fieldtype: "Link", options: "Serial No",
			label: info.guns.length || matched.length ? __("Another gun") : __("Gun"), filters: { status: "Active" } })
		if (free.length || info.enabled) {
			fields.push({ fieldname: "ffl_hours", fieldtype: "Select", label: __("For"), options: [
				{ label: __("24 hours"), value: "24" }, { label: __("48 hours"), value: "48" },
				{ label: __("3 days"), value: "72" }, { label: __("7 days"), value: "168" }] })
			defaults.ffl_hours = "48"
		}
		const run = (fn) => async (ctx) => {
			try {
				await fn(ctx)
			} catch (e) {
				this.fflError(e)
			}
		}
		const actions = []
		if (free.length || info.enabled) {
			actions.push({ label: __("Hold"), variant: "solid", onClick: run(async ({ data, close }) => {
				const picked = free.filter(([, key]) => data[key]).map(([g]) => g)
				const added = matched.filter(([, key]) => data[key]).map(([serial]) => serial)
				if (data.ffl_new_gun && !added.includes(data.ffl_new_gun) && !info.guns.some((g) => g.serial === data.ffl_new_gun)) added.push(data.ffl_new_gun)
				if (!picked.length && !added.length) return toast.error(__("Pick a gun to hold."))
				const auth = picked.some((g) => g.needs_manager) ? await this.fflManager(info) : {}
				if (!auth) return
				const serials = picked.map((g) => g.serial).concat(added)
				const hours = data.ffl_hours || "48"
				let res = await call("ffl_core.api.crm.hold_guns", { deal: this.doc.name, serials, hours, ...auth })
				// A gun picked here may need a manager too; the page only learns it from the refusal.
				const needs = res.refused.filter((r) => r.needs_manager)
				if (needs.length && !auth.approver && !info.self_approves) {
					const manager = await this.fflManager(info)
					if (manager) {
						const again = await call("ffl_core.api.crm.hold_guns", { deal: this.doc.name, serials: needs.map((r) => r.serial), hours, ...manager })
						res = { held: res.held.concat(again.held), refused: res.refused.filter((r) => !r.needs_manager).concat(again.refused) }
					}
				}
				close()
				res.refused.forEach((r) => toast.error(r.reason))
				if (res.held.length) toast.success(__("Held until {0}.", [res.held[0].expires_label]))
				// Only a gun that was held is on a new product line; a reload would wipe a refusal's reason.
				if (res.held.some((h) => added.includes(h.serial))) return window.location.reload()
				this.fflLoadCard()
				window.fflLoadMatches?.()
			}) })
		}
		mine.forEach((g) => {
			const which = info.guns.length > 1 ? " " + g.serial : ""
			actions.push({ label: __("Extend") + which, onClick: run(async ({ close }) => {
				const auth = g.hold.extend_needs_manager ? await this.fflManager(info) : {}
				if (!auth) return
				const hold = await call("ffl_core.api.crm.extend_hold", { hold: g.hold.name, ...auth })
				close()
				toast.success(__("Hold extended to {0}.", [hold.expires_label]))
				this.fflLoadCard()
			}) })
			actions.push({ label: __("Release") + which, theme: "red", onClick: run(async ({ close }) => {
				const auth = g.hold.release_needs_manager ? await this.fflManager(info) : {}
				if (!auth) return
				await call("ffl_core.api.crm.release_hold", { hold: g.hold.name, ...auth })
				close()
				toast.success(__("Hold released."))
				this.fflLoadCard()
			}) })
		})
		formDialog({ title: __("Hold guns"), fields, defaults, actions, cancelLabel: __("Close") })
	}
	async fflGoToOrder() {
		const order = await call("ffl_core.api.crm.open_deal_order", { deal: this.doc.name })
		window.location.href = order.route
	}
}
"""
_HOLD_MENU = """			this.actions.push({ group: __("More"), hideLabel: true, items: [{ label: __("Hold gun"), onClick: () => this.fflHoldGun() }] })
"""


def deal_script_js(holds: bool) -> str:
	"""The Deal page's script, with Hold gun in its "..." menu when *holds*."""
	return _DEAL_SCRIPT_TEMPLATE % {"card": CARD_FIELD, "hold_menu": _HOLD_MENU if holds else "",
		"sell": sell_requests.SELL, "sell_card": sell_requests.CARD, "offer": sell_requests.OFFER,
		"acquisition": sell_requests.ACQUISITION, "receipt": sell_requests.RECEIPT}


DEAL_SCRIPT_JS = deal_script_js(False)
# Draft reply and Insert price on the Lead and Deal pages (crm/reply_draft.py, crm/price_insert.py): one
# script per doctype, always on; the page asks reply_draft_ready which buttons to show. The draft goes into
# CRM's own composer above the quote when it is open on the mail being answered (TipTap keeps its editor on
# the editable element: el.editor), else into the dialog below, which sends through the endpoint CRM's
# composer calls. docs/versions.md lists what a CRM upgrade must check.
LEAD_SCRIPT = "OpenGunstore: Lead"
DEAL_REPLY_SCRIPT = "OpenGunstore: Deal reply"
# The draft takes the place of what is typed above the quote (draft_text.js, shared with the store's own CRM pages).
with open(os.path.join(os.path.dirname(__file__), "draft_text.js"), encoding="utf-8") as _f:
	_DRAFT_TEXT_JS = _f.read().replace("\nexport ", "\n")
_REPLY_SCRIPT_TEMPLATE = """%(draft_text)s
class %(cls)s {
	onLoad() {
		if (this.doc.__newDocument) return
		// This page at once: until its answer comes, the composer shows none of the buttons.
		this.fflDraftOn = this.fflPriceOn = this.fflPolishOn = false
		this.fflWatchComposer()
		this.fflRefreshShown().catch((e) => console.warn("[OpenGunstore] reply buttons", e))
		this.fflLoadMemory()
		// The deal script's Hold gun asks for it again after a hold (one page, two scripts).
		window.fflLoadMatches = () => this.fflLoadMatches()
		this.fflLoadMatches()
		this.fflLoadNotes()
		this.fflLoadMyNote()
	}
	fflLoadMyNote() {
		call("ffl_core.api.crm.my_note_card", { doctype: "%(dt)s", name: this.doc.name })
			.then((card) => this.setFieldHtml("%(my_note)s", card.html))
			.catch((e) => console.warn("[OpenGunstore] my note card", e))
		window.fflMyNotePage = this
		if (window.fflMyNoteWatched) return
		window.fflMyNoteWatched = true
		window.document.addEventListener("click", async (ev) => {
			const button = ev.target.closest && ev.target.closest("[data-ffl-my-note-save]")
			if (!button || button.disabled) return
			ev.preventDefault()
			const { fflMyNoteDoctype: doctype, fflMyNoteName: name } = button.dataset
			const holder = button.closest(".html-control")
			const text = holder?.querySelector("[data-ffl-my-note-text]")?.value || ""
			button.disabled = true
			try {
				const saved = await call("ffl_core.api.crm.my_note_save", { doctype, name, text })
				const page = window.fflMyNotePage
				if (page?.doc?.name === name) page.setFieldHtml("%(my_note)s", saved.html)
				else if (holder) holder.innerHTML = saved.html   // escaped by the server
				toast.success(__("Saved"))
			} catch (e) {
				toast.error(e?.messages?.[0] || e?.message || __("Something went wrong."))
			} finally {
				button.disabled = false
			}
		}, true)
	}
	fflLoadNotes() {
		call("ffl_core.api.crm.notes_card", { doctype: "%(dt)s", name: this.doc.name })
			.then((card) => this.setFieldHtml("%(notes)s", card.html))
			.catch((e) => console.warn("[OpenGunstore] notes card", e))
		// One listener for the page's life: each Add note button carries its own record.
		window.fflNotesPage = this
		if (window.fflNotesWatched) return
		window.fflNotesWatched = true
		window.document.addEventListener("click", async (ev) => {
			const button = ev.target.closest && ev.target.closest("[data-ffl-note-add]")
			if (!button || button.disabled) return
			ev.preventDefault()
			const { fflNoteDoctype: doctype, fflNoteName: name } = button.dataset
			const holder = button.closest(".html-control")
			const box = holder?.querySelector("[data-ffl-note-text]")
			const text = (box?.value || "").trim()
			if (!text) return box?.focus()
			button.disabled = true
			try {
				const card = await call("ffl_core.api.crm.notes_add", { doctype, name, text })
				const page = window.fflNotesPage
				if (page?.doc?.name === name) page.setFieldHtml("%(notes)s", card.html)
				else if (holder) holder.innerHTML = card.html   // escaped by the server
			} catch (e) {
				toast.error(e?.messages?.[0] || e?.message || __("Something went wrong."))
			} finally {
				button.disabled = false
			}
		}, true)
	}
	fflLoadMatches() {
		call("ffl_core.api.crm.matches_card", { doctype: "%(dt)s", name: this.doc.name })
			.then((card) => {
				this.setFieldProperty("%(matches)s", "hidden", !card.shown)
				if (card.shown) this.setFieldHtml("%(matches)s", card.html)
			})
			.catch((e) => console.warn("[OpenGunstore] matches card", e))
	}
	fflLoadMemory() {
		call("ffl_core.api.crm.memory_card", { doctype: "%(dt)s", name: this.doc.name })
			.then((card) => this.fflShowMemory(card))
			.catch((e) => console.warn("[OpenGunstore] memory card", e))
	}
	fflShowMemory(card) {
		if (this.fflMemory) this.fflLoadMatches()   // the memory changed: so may what fits it
		this.fflMemory = card
		const at = this.actions.findIndex((a) => a.fflMemory)
		if (at > -1) this.actions.splice(at, 1)
		this.setFieldProperty("%(card)s", "hidden", !card.shown)
		if (!card.shown) return
		this.setFieldHtml("%(card)s", card.html)
		this.fflWatchSources()
		if (!card.can_edit) return
		const items = [{ label: __("Edit memory"), onClick: () => this.fflEditMemory() }]
		if (card.ready) items.push({ label: __("Update memory"), onClick: () => this.fflUpdateMemory() })
		if (card.has_content) items.push({ label: __("Clear memory"), onClick: () => this.fflClearMemory() })
		this.actions.push({ group: __("More"), hideLabel: true, fflMemory: true, items })
	}
	fflEsc(s) {
		return String(s ?? "").replace(/[&<>"'{}]/g, (c) => "&#" + c.charCodeAt(0) + ";")
	}
	fflWatchSources() {
		// One listener for the page's life: each "said" link on a card carries its own record.
		if (window.fflMemorySources) return
		window.fflMemorySources = true
		window.document.addEventListener("click", (ev) => {
			const link = ev.target.closest && ev.target.closest("[data-ffl-memory-source]")
			if (!link) return
			ev.preventDefault()
			call("ffl_core.api.crm.memory_source", { doctype: link.dataset.fflMemoryDoctype,
				name: link.dataset.fflMemoryName, row: link.dataset.fflMemorySource })
				.then((m) => createDialog({ title: m.subject || __("Message"),
					html: "<div class='text-ink-gray-5'>" + this.fflEsc(m.at) + "</div>"
						+ "<div class='text-ink-gray-8' style='white-space:pre-wrap;margin-top:8px'>" + this.fflEsc(m.text) + "</div>" }))
				.catch((e) => toast.error(this.fflMessage(e)))
		}, true)
	}
	fflEditMemory() {
		formDialog({
			title: __("Edit memory"),
			fields: [
				{ fieldname: "want", fieldtype: "Small Text", label: __("Wants") },
				{ fieldname: "budget", fieldtype: "Currency", label: __("Budget") },
				{ fieldname: "state", fieldtype: "Data", label: __("State") },
				{ fieldname: "trade_in", fieldtype: "Small Text", label: __("Trade-in") },
				{ fieldname: "preference", fieldtype: "Small Text", label: __("Prefers") },
				{ fieldname: "question", fieldtype: "Small Text", label: __("Open") },
				{ fieldname: "auto_update", fieldtype: "Check", label: __("Update with AI") },
			],
			defaults: { ...this.fflMemory.values },
			submitLabel: __("Save"),
			onSubmit: async (data) => {
				try {
					this.fflShowMemory(await call("ffl_core.api.crm.memory_save", {
						doctype: "%(dt)s", name: this.doc.name, values: JSON.stringify(data) }))
				} catch (e) {
					throw new Error(this.fflMessage(e))
				}
			},
		})
	}
	async fflUpdateMemory() {
		if (this.fflUpdating) return
		this.fflUpdating = true
		const waiting = toast.loading(__("Updating…"))
		try {
			this.fflShowMemory(await call("ffl_core.api.crm.memory_update_now", { doctype: "%(dt)s", name: this.doc.name }))
			toast.dismiss(waiting)
			toast.success(__("Memory updated."))
		} catch (e) {
			toast.dismiss(waiting)
			toast.error(e?.messages?.[0] || __("Couldn't update memory."))
		} finally {
			this.fflUpdating = false
		}
	}
	fflClearMemory() {
		createDialog({
			title: __("Clear memory?"),
			actions: [{ label: __("Clear"), variant: "solid", theme: "red", onClick: async (close) => {
				close()
				try {
					const card = await call("ffl_core.api.crm.memory_clear", { doctype: "%(dt)s", name: this.doc.name })
					this.fflShowMemory(card)
					if (card.summaries_kept) toast(__("{0} summaries on records you can't change were kept.", [card.summaries_kept]))
				} catch (e) {
					toast.error(this.fflMessage(e))
				}
			} }],
		})
	}
	fflMessage(e) {
		return e?.messages?.[0] || e?.message || __("Something went wrong.")
	}
	fflComposer({ quiet = false } = {}) {
		try {
			const found = [...window.document.querySelectorAll(".ProseMirror")].filter((el) => {
				const editor = el.editor
				return editor && editor.isEditable && el.offsetParent !== null
					&& "class" in (editor.schema.nodes.paragraph?.spec?.attrs || {})
			})
			if (found.length === 1) return found[0].editor
		} catch (e) {
			// fall through: the dialog takes the draft
		}
		if (!quiet) console.warn("[OpenGunstore] composer not found")
		return null
	}
	async fflOpenReply(name) {
		// CRM's Reply on that mail (its timeline entry carries the Communication's name as its id; Reply is the
		// entry's first button). It keeps what is typed above the quote. Off the mail tabs, Emails shows it.
		let entry = window.document.getElementById(name)
		if (!entry) {
			// CRM's tabs switch on mousedown, not click.
			const tab = [...window.document.querySelectorAll("button[role=tab]")].find((b) => b.textContent.trim() === __("Emails"))
			tab?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }))
			entry = await this.fflWaitFor(() => window.document.getElementById(name))
		}
		const reply = entry?.querySelector("button")
		if (!reply) return false
		reply.click()
		return true
	}
	fflWaitComposer() {
		return this.fflWaitFor(() => this.fflComposer({ quiet: true }))
	}
	async fflWaitFor(find) {
		for (let i = 0; i < 30; i++) {
			const found = find()
			if (found) return found
			await new Promise((resolve) => setTimeout(resolve, 50))
		}
		return null
	}
	fflQuoteAt(editor) {
		let at = null
		editor.state.doc.forEach((node, offset) => {
			if (at === null && node.type.name === "blockquote") at = { pos: offset, text: node.textContent }
		})
		return at
	}
	async fflRefreshShown() {
		const shown = await call("ffl_core.api.crm.reply_draft_ready", { doctype: "%(dt)s", name: this.doc.name })
		this.fflDraftOn = !!shown.ready
		this.fflPriceOn = !!shown.insert_price
		this.fflDraftReady = !!shown.draft_ready   // one written when the mail arrived: Write with the box empty takes it
		this.fflAsked = shown.asked || []
		this.fflPolishOn = !!shown.polish
		// Insert price stays at the top of the page; Draft reply sits in the composer.
		const at = this.actions.findIndex((a) => a.fflPrice)
		if (at > -1) this.actions.splice(at, 1)
		if (this.fflPriceOn) this.actions.unshift({ label: __("Insert price"), fflPrice: true, onClick: () => this.fflInsertPrice() })
		window.fflPlaceComposerButtons?.()
	}
	fflWatchComposer() {
		// Draft reply and Fix grammar sit in CRM's mail composer, left of Discard. The composer comes and
		// goes, so one observer for the tab's life puts them in each time. They act on the page last opened,
		// and only while the address bar is still on it.
		window.fflDraftPage = this
		const place = () => {
			let page = window.fflDraftPage
			if (page && decodeURIComponent(window.location.pathname).split("/").pop() !== page.doc.name) page = null
			const want = [page?.fflDraftOn && ["draft", page.fflDraftReady ? __("Draft ready") : __("Draft reply"), () => window.fflDraftPage?.fflAskPoints()],
				page?.fflPolishOn && ["polish", __("Fix grammar"), () => window.fflDraftPage?.fflPolish()]].filter(Boolean)
			const kinds = want.map((w) => w[1]).join("|")
			window.document.querySelectorAll("[data-ffl-composer]").forEach((b) => { if (b.dataset.fflComposer !== kinds) b.remove() })
			if (!want.length || !window.document.querySelector(".ProseMirror")) return
			for (const discard of window.document.querySelectorAll("button")) {
				if (discard.textContent.trim() !== __("Discard") || discard.parentElement.querySelector("[data-ffl-composer]")) continue
				if (!page.fflIsMailEditor(discard)) continue
				// CRM's button group may shrink, and our buttons would then run over the format bar: it keeps its
				// width and the format bar (which scrolls) gives way.
				discard.parentElement.style.flexShrink = "0"
				for (const [kind, label, onClick] of want) {
					const button = window.document.createElement("button")
					button.type = "button"
					button.className = discard.className
					button.style.whiteSpace = "nowrap"
					button.dataset.fflComposer = kinds
					button.dataset.fflAction = kind
					button.textContent = label
					button.addEventListener("click", (ev) => { ev.preventDefault(); onClick() })
					discard.before(button)
				}
			}
		}
		window.fflPlaceComposerButtons = place
		place()
		if (window.fflComposerWatched) return
		window.fflComposerWatched = true
		let queued = false
		new MutationObserver(() => {
			if (queued) return
			queued = true
			requestAnimationFrame(() => { queued = false; place() })
		}).observe(window.document.body, { childList: true, subtree: true })
	}
	fflIsMailEditor(discard) {
		// The mail composer, not the comment box: its editor's paragraphs take a class (as fflComposer).
		let box = discard.parentElement
		while (box && !box.querySelector(".ProseMirror")) box = box.parentElement
		const editor = box?.querySelector(".ProseMirror")?.editor
		return !!(editor && "class" in (editor.schema.nodes.paragraph?.spec?.attrs || {}))
	}
	async fflAskPoints() {
		// A draft that arrived, or one that no longer holds, since the page opened; else asked with what the page has.
		const [signature] = await Promise.all([this.fflSignature(), this.fflRefreshShown().catch(() => {})])
		const editor = this.fflComposer()
		const seen = editor ? draftTyped(this.fflAbove(editor, signature)) : ""
		const fields = [{ fieldname: "points", fieldtype: "Small Text", label: "" }]
		if (this.fflAsked?.length) fields.unshift({ fieldname: "ffl_asked", fieldtype: "HTML",
			options: "<div class='text-sm text-ink-gray-5'>" + this.fflEsc(__("Customer asked")) + "</div>"
				+ "<ul class='text-base text-ink-gray-7' style='list-style:disc;padding-left:20px;margin-top:4px'>"
				+ this.fflAsked.map((q) => "<li>" + this.fflEsc(q) + "</li>").join("") + "</ul>" })
		this.fflAskNo = (this.fflAskNo || 0) + 1
		formDialog({
			title: __("Draft reply"),
			fields,
			defaults: { points: draftPoints(seen, this.fflLastDraft(seen)) },
			submitLabel: __("Write"),
			onCancel: () => { this.fflAskNo++ },   // a draft still being written is dropped
			onSubmit: async (data) => {
				const points = (data.points || "").trim()
				if (!points && !this.fflDraftReady) throw new Error(__("Write what you want to say."))
				try {
					await this.fflDraftReply(points, seen, signature)
				} catch (e) {
					throw new Error(this.fflMessage(e))
				}
			},
		})
	}
	fflAbove(editor, signature) {
		return draftBlocks(editor.state.doc, this.fflQuoteAt(editor)?.pos ?? editor.state.doc.content.size, signature)
	}
	async fflSignature() {
		// The text of what CRM's composer signs with.
		try {
			const html = (await call("crm.api.get_user_signature")) || ""
			return new DOMParser().parseFromString(html, "text/html").body.textContent
		} catch (e) {
			return ""
		}
	}
	fflLastDraft(seen) {
		// The last draft put in this record's composer, whose text CRM keeps in this browser too. Gone once the
		// composer is empty.
		const key = "ffl-last-draft:%(dt)s:" + this.doc.name
		try {
			if (!seen) window.localStorage.removeItem(key)
			return JSON.parse(window.localStorage.getItem(key))
		} catch (e) {
			return null
		}
	}
	fflKeepLastDraft(draft) {
		try {
			window.localStorage.setItem("ffl-last-draft:%(dt)s:" + this.doc.name, JSON.stringify(draft))
		} catch (e) {
			// no room or not allowed: the next Draft reply starts from what is typed
		}
	}
	async fflDraftReply(points, seen, signature) {
		if (this.fflDrafting) throw new Error(__("Already drafting."))
		this.fflDrafting = true
		const asked = this.fflAskNo
		try {
			const open = this.fflComposer()
			const quote = open && this.fflQuoteAt(open)
			const draft = await call("ffl_core.api.crm.draft_reply", {
				doctype: "%(dt)s", name: this.doc.name, composer: open ? 1 : 0, points,
				quote_text: quote ? quote.text.replace(/\\s+/g, " ").trim().slice(0, 1000) : "",
			})
			if (asked !== this.fflAskNo) return
			// A mail needs its own To, subject and thread: CRM's Reply on it sets them in the composer.
			const placed = draft.native_ok || (draft.in_reply_to && await this.fflOpenReply(draft.in_reply_to))
			const editor = placed && await this.fflWaitComposer()
			if (editor) {
				const at = this.fflQuoteAt(editor)
				const end = at ? at.pos : editor.state.doc.content.size
				draftPlace(editor, end, this.fflAbove(editor, signature), draft.content_html, seen)
					.setTextSelection(1).focus().scrollIntoView().run()
				this.fflKeepLastDraft({ text: draftTyped(this.fflAbove(editor, signature)), points })
				if (draft.handoff) toast.error(__("Needs a person: {0}", [draft.handoff]), { duration: Infinity })
				else toast.success(__("Draft added."))
			} else {
				this.fflReplyDialog(draft)
			}
		} finally {
			this.fflDrafting = false
			this.fflRefreshShown().catch(() => {})
		}
	}
	fflReplyDialog(draft) {
		const esc = (s) => this.fflEsc(s)
		const fields = [{ fieldname: "ffl_envelope", fieldtype: "HTML",
			options: "<div class='text-ink-gray-7'>" + esc(draft.to) + " · " + esc(draft.subject) + "</div>" }]
		if (draft.handoff) fields.push({ fieldname: "ffl_handoff", fieldtype: "HTML",
			options: "<div class='text-ink-red-4'>" + esc(__("Needs a person: {0}", [draft.handoff])) + "</div>" })
		fields.push({ fieldname: "content", fieldtype: "Text Editor", label: "" })
		formDialog({
			title: __("Reply to {0}", [this.doc.first_name || draft.to]),
			fields,
			defaults: { content: draft.content_html + (draft.signature_html || "") },
			actions: [
				{ label: __("Send"), variant: "solid", onClick: async ({ data, close }) => {
					try {
						await call("frappe.core.doctype.communication.email.make", {
							recipients: draft.to, cc: "", bcc: "", subject: draft.subject, content: data.content,
							doctype: "%(dt)s", name: this.doc.name, send_email: 1, sender: draft.sender || undefined,
							sender_full_name: draft.sender_name || undefined, attachments: [], in_reply_to: draft.in_reply_to || undefined,
						})
					} catch (e) {
						toast.error(this.fflMessage(e))
						return
					}
					close()
					toast.success(__("Sent."))
				} },
				{ label: __("Close"), onClick: ({ close }) => close() },
			],
		})
	}
	fflPolishBlocks(editor) {
		// What the employee wrote: the top-level nodes above the quote. A paragraph of text and line breaks only is
		// plain; anything else (a list, a link, bold) is not sent and stays as it is.
		const out = []
		let quoted = false
		editor.state.doc.forEach((node, offset) => {
			quoted ||= node.type.name === "blockquote"
			if (quoted) return
			let plain = node.type.name === "paragraph"
			let text = ""
			node.forEach((child) => {
				if (child.type.name === "hardBreak") text += "\\n"
				else if (child.isText && !child.marks.length) text += child.text
				else plain = false
			})
			out.push({ pos: offset, size: node.nodeSize, text: plain ? text : node.textContent, plain })
		})
		return out
	}
	async fflPolish() {
		if (this.fflPolishing) return
		const editor = this.fflComposer()
		if (!editor) return
		const blocks = this.fflPolishBlocks(editor)
		if (!blocks.some((b) => b.plain && b.text.trim())) return toast(__("Write the reply first."))
		this.fflPolishing = true
		const waiting = toast.loading(__("Checking…"))
		try {
			const found = await call("ffl_core.api.crm.polish_reply", { doctype: "%(dt)s", name: this.doc.name,
				paragraphs: JSON.stringify(blocks.map((b) => ({ text: b.text, plain: b.plain }))) })
			toast.dismiss(waiting)
			if (found.changes.length) this.fflPolishDialog(found.changes)
			else if (!found.dropped) toast.success(__("No changes."))
			if (found.dropped) toast(__("Corrections that changed a number, price or link were left out."))
		} catch (e) {
			toast.dismiss(waiting)
			toast.error(this.fflMessage(e))
		} finally {
			this.fflPolishing = false
		}
	}
	fflWordDiff(before, after) {
		// Word by word: what goes struck through in red, what comes in green.
		const a = before.split(/(\\s+)/), b = after.split(/(\\s+)/)
		const n = a.length, m = b.length
		const t = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0))
		for (let i = n - 1; i >= 0; i--) {
			for (let j = m - 1; j >= 0; j--) t[i][j] = a[i] === b[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1])
		}
		let i = 0, j = 0, html = ""
		while (i < n || j < m) {
			if (i < n && j < m && a[i] === b[j]) {
				html += this.fflEsc(a[i++]); j++
			} else if (i < n && (j >= m || t[i + 1][j] >= t[i][j + 1])) {
				html += "<s class='text-ink-red-4 bg-surface-red-2'>" + this.fflEsc(a[i++]) + "</s>"
			} else {
				html += "<span class='text-ink-green-4 bg-surface-green-2'>" + this.fflEsc(b[j++]) + "</span>"
			}
		}
		return html
	}
	fflPolishDialog(changes) {
		const html = changes.map((c) => "<div class='text-ink-gray-8' style='white-space:pre-wrap;margin-bottom:12px'>"
			+ this.fflWordDiff(c.before, c.after) + "</div>").join("")
		createDialog({
			title: __("Fix grammar"),
			html,
			actions: [{ label: __("Apply"), variant: "solid", onClick: (close) => {
				close()
				this.fflApplyPolish(changes)
			} }],
		})
	}
	fflApplyPolish(changes) {
		// The composer open now (it may have been closed or opened anew while the dialog was up). Each paragraph is
		// replaced only while it still reads as it did when it was sent; the last first, so the places of the
		// others hold.
		const editor = this.fflComposer()
		if (!editor) return toast.error(__("The reply was closed. Run Fix grammar again."))
		const now = this.fflPolishBlocks(editor)
		const { schema } = editor.state
		let tr = editor.state.tr
		let skipped = 0
		for (const c of [...changes].sort((x, y) => y.index - x.index)) {
			const block = now[c.index]
			if (!block || !block.plain || block.text !== c.before) {
				skipped++
				continue
			}
			const nodes = []
			c.after.split("\\n").forEach((line, k) => {
				if (k && schema.nodes.hardBreak) nodes.push(schema.nodes.hardBreak.create())
				if (line) nodes.push(schema.text(line))
			})
			tr = tr.replaceWith(block.pos + 1, block.pos + block.size - 1, nodes)
		}
		editor.view.dispatch(tr)
		editor.commands.focus()
		if (skipped) toast.error(__("The reply changed while it was checked. Run Fix grammar again."))
	}
	async fflInsertPrice() {
		try {
			const found = await call("ffl_core.api.crm.price_options", { doctype: "%(dt)s", name: this.doc.name })
			const picked = found.options.length === 1 ? found.options[0] : await this.fflPickPrice(found)
			if (!picked) return
			const line = await call("ffl_core.api.crm.price_text", {
				doctype: "%(dt)s", name: this.doc.name, item_code: picked.item_code, serial_no: picked.serial_no || undefined })
			const editor = this.fflComposer()
			if (editor) {
				editor.chain().focus().insertContent({ type: "text", text: line.text }).run()
			} else if (navigator.clipboard) {
				navigator.clipboard.writeText(line.text).then(
					() => toast.success(__("Copied: {0}", [line.text])), () => toast(line.text))
			} else {
				toast(line.text)
			}
		} catch (e) {
			toast.error(this.fflMessage(e))
		}
	}
	fflPickPrice(found) {
		const fields = []
		if (found.options.length) fields.push({ fieldname: "choice", fieldtype: "Select", label: "",
			options: found.options.map((o, i) => ({ label: o.label, value: String(i) })) })
		fields.push({ fieldname: "other_item", fieldtype: "Link", options: "Item", label: __("Other item") })
		return new Promise((resolve) => {
			formDialog({
				title: __("Insert price"),
				fields,
				defaults: found.options.length ? { choice: String(found.default || 0) } : {},
				actions: [{ label: __("Insert"), variant: "solid", onClick: ({ data, close }) => {
					const picked = data.other_item ? { item_code: data.other_item }
						: found.options[Number(data.choice ?? found.default ?? 0)]
					close()
					resolve(picked || null)
				} }],
				onCancel: () => resolve(null),
			})
		})
	}
}
"""


def reply_script_js(doctype: str) -> str:
	"""The Draft reply / Insert price script of the Lead or Deal page, with its Memory card and the card's
	Edit memory / Update memory / Clear memory in the "..." menu (crm/memory.py)."""
	return _REPLY_SCRIPT_TEMPLATE % {"draft_text": _DRAFT_TEXT_JS, "cls": doctype.replace(" ", ""), "dt": doctype, "card": memory.CARD_FIELD,
		"matches": matches.CARD_FIELD, "notes": notes.CARD_FIELD, "my_note": my_note.CARD_FIELD}


# Close on the Deal page: the conversation is finished (stage Done, crm.deals.DONE) until the customer writes again.
# Someone who shares it chooses between that and leaving it to the others.
DEAL_CLOSE_SCRIPT = "OpenGunstore: Deal close"
_DEAL_CLOSE_JS = """class CRMDeal {
	onLoad() {
		if (this.doc.__newDocument || ["%(done)s", "Won", "Lost"].includes(this.doc.status)) return
		this.actions.push({ label: __("Close"), onClick: () => this.fflClose() })
	}
	async fflClose() {
		const failed = (e) => toast.error(e.messages?.[0] || e.message || __("Something went wrong."))
		const send = (only_me) => call("ffl_core.api.crm.close_deal", { deal: this.doc.name, only_me })
			.then((stage) => {
				// Off it, the record may no longer be theirs to read
				if (stage === "%(done)s") window.location.reload()
				else window.location.href = "/crm/deals"
			}).catch(failed)
		try {
			// Asked now: the page does not follow who is assigned
			const now = await call("frappe.client.get_value", { doctype: "CRM Deal", filters: this.doc.name, fieldname: "_assign" })
			const on = JSON.parse(now._assign || "[]")
			const me = decodeURIComponent((window.document.cookie.match(/(?:^|; )user_id=([^;]*)/) || [])[1] || "")
			if (on.length < 2 || !on.includes(me)) return send(false)
			createDialog({
				title: __("Close conversation"),
				actions: [
					{ label: __("Close for everyone"), variant: "solid", onClick: (close) => { close(); send(false) } },
					{ label: __("Only remove me"), onClick: (close) => { close(); send(true) } },
				],
			})
		} catch (e) {
			failed(e)
		}
	}
}""" % {"done": DONE}
# Close on the selected rows of a deal list (Conversations, Inbox, My conversations): close_deals.
DEAL_LIST_CLOSE_SCRIPT = "OpenGunstore: Deal list close"
_DEAL_LIST_CLOSE_JS = """function setupList() {
	return { bulk_actions: [{ label: __("Close"), onClick: async ({ list, selections, unselectAll, call, toast }) => {
		try {
			const done = await call("ffl_core.api.crm.close_deals", { names: Array.from(selections) })
			unselectAll()
			list?.reload()
			if (done.skipped.length) toast.warning(__("{0} closed, {1} not: {2}", [done.closed, done.skipped.length,
				done.skipped.map((s) => s.reason).join(" ")]))
			else toast.success(__("{0} closed", [done.closed]))
		} catch (e) {
			toast.error(e?.messages?.[0] || e?.message || __("Something went wrong."))
		}
	} }] }
}"""
# A click on a Leads or Deals list's My note cell opens the clerk's own note to change, instead of the record
# (crm.my_note). CRM's list scripts add buttons only, so the cell is found on the page: the row's link names
# the record, the header cell above it says My note. lazy: tied to CRM's list markup (a row is a link around
# a grid, the header a grid outside any link); if CRM changes it the click opens the record, where the side
# panel's My note card still works. Check the cell by hand after a CRM upgrade.
DEAL_LIST_MY_NOTE_SCRIPT = "OpenGunstore: Deal list my note"
LEAD_LIST_MY_NOTE_SCRIPT = "OpenGunstore: Lead list my note"
_LIST_MY_NOTE_JS = """function setupList({ list, call, toast }) {
	window.fflMyNoteList = { list, call, toast }
	if (window.fflMyNoteCells) return {}
	window.fflMyNoteCells = true
	window.addEventListener("click", (ev) => {
		if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return
		const link = ev.target.closest && ev.target.closest("a[href]")
		const path = link && new URL(link.href, window.location.href).pathname.match(/\\/crm\\/(deals|leads)\\/([^/]+)\\/?$/)
		if (!path) return
		// The header cell that says My note, and the row's cell under it: an empty cell has no height, so
		// the click is placed by its x.
		const label = __("%(label)s")
		const header = Array.from(window.document.querySelectorAll(".grid")).find((g) => !g.closest("a[href]")
			&& Array.from(g.children).some((c) => c.textContent.trim() === label))
		if (!header) return
		const at = Array.from(header.children).findIndex((c) => c.textContent.trim() === label)
		const row = Array.from(link.querySelectorAll(".grid")).find((g) => g.children.length === header.children.length)
		const box = row && row.children[at].getBoundingClientRect()
		if (!box || ev.clientX < box.left || ev.clientX > box.right) return
		ev.preventDefault()
		ev.stopImmediatePropagation()
		fflMyNoteDialog(path[1] === "deals" ? "CRM Deal" : "CRM Lead", decodeURIComponent(path[2]), label)
	}, true)
	function fflMyNoteDialog(doctype, name, label) {
		const { list, call, toast } = window.fflMyNoteList
		const shade = window.document.createElement("div")
		shade.style.cssText = "position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.3);display:flex;"
			+ "align-items:flex-start;justify-content:center;padding-top:15vh"
		shade.innerHTML = '<div class="bg-surface-modal rounded-xl shadow-2xl p-4" style="width:28rem;max-width:92vw">'
			+ '<div data-title class="text-lg font-semibold text-ink-gray-9" style="margin-bottom:12px"></div>'
			+ '<textarea rows="5" maxlength="%(limit)s" disabled class="form-textarea w-full rounded text-base"'
			+ ' style="resize:vertical;min-height:7rem"></textarea>'
			+ '<div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">'
			+ '<button data-cancel type="button" class="inline-flex items-center rounded px-2 h-7 text-base'
			+ ' bg-surface-gray-2 text-ink-gray-8 hover:bg-surface-gray-3"></button>'
			+ '<button data-save type="button" class="inline-flex items-center rounded px-2 h-7 text-base'
			+ ' bg-surface-gray-7 text-ink-white hover:bg-surface-gray-6"></button></div></div>'
		shade.querySelector("[data-title]").textContent = label
		shade.querySelector("[data-cancel]").textContent = __("Cancel")
		const save = shade.querySelector("[data-save]")
		save.textContent = __("Save")
		save.disabled = true   // until the note is in the box: an early Save would clear it
		const box = shade.querySelector("textarea")
		const close = () => shade.remove()
		const done = async () => {
			if (save.disabled) return
			save.disabled = true
			try {
				const saved = await call("ffl_core.api.crm.my_note_save", { doctype, name, text: box.value })
				const row = (Array.isArray(list?.data?.data) ? list.data.data : []).find((r) => r.name === name)
				if (row) row.%(key)s = saved.text
				else list?.reload()
				close()
			} catch (e) {
				save.disabled = false
				toast.error(e?.messages?.[0] || e?.message || __("Something went wrong."))
			}
		}
		shade.addEventListener("click", (e) => { if (e.target === shade) close() })
		shade.querySelector("[data-cancel]").addEventListener("click", close)
		save.addEventListener("click", done)
		shade.addEventListener("keydown", (e) => {
			if (e.key === "Escape") close()
			else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) done()
		})
		window.document.body.appendChild(shade)
		call("ffl_core.api.crm.my_note", { doctype, name })
			.then((note) => { box.value = note.text; box.disabled = save.disabled = false; box.focus() })
			.catch((e) => { close(); toast.error(e?.messages?.[0] || e?.message || __("Something went wrong.")) })
	}
	return {}
}""" % {"label": my_note.LABEL, "limit": my_note.TEXT_LIMIT, "key": my_note.KEY}
REPLY_SCRIPTS = {LEAD_SCRIPT: (LEAD, reply_script_js(LEAD)), DEAL_REPLY_SCRIPT: (DEAL, reply_script_js(DEAL)),
	DEAL_CLOSE_SCRIPT: (DEAL, _DEAL_CLOSE_JS), DEAL_LIST_CLOSE_SCRIPT: (DEAL, _DEAL_LIST_CLOSE_JS, "List"),
	DEAL_LIST_MY_NOTE_SCRIPT: (DEAL, _LIST_MY_NOTE_JS, "List"), LEAD_LIST_MY_NOTE_SCRIPT: (LEAD, _LIST_MY_NOTE_JS, "List")}
# Where the card sits on the Deal page: after Contacts, as CRM places its own Lost Reason section.
SIDE_PANEL = f"{DEAL}-Side Panel"
CARD_SECTION = "ffl_customer_section"
SELL_SECTION = "ffl_sell_section"

# The customer memory's per-record fields (crm.memory). Same names on Lead and Deal: CRM's conversion
# copies a lead's onto its deal, the summary and the watermark with them.
MEMORY_FIELDS = [{
	# The side panel's Memory card: hidden until the page script has a card to show (crm.memory.card).
	"fieldname": memory.CARD_FIELD,
	"fieldtype": "HTML",
	"label": "Memory",
	"hidden": 1,
}, {
	"fieldname": memory.SUMMARY,
	"fieldtype": "Small Text",
	"label": "Summary",
	"read_only": 1,
	"hidden": 1,
	"no_copy": 1,
}, {
	"fieldname": memory.DUE,
	"fieldtype": "Datetime",
	"label": "Memory update due",
	"read_only": 1,
	"hidden": 1,
	"no_copy": 1,
	"search_index": 1,
}, {
	"fieldname": memory.SEEN,
	"fieldtype": "Datetime",
	"label": "Memory read up to",
	"read_only": 1,
	"hidden": 1,
	"no_copy": 1,
}, {
	"fieldname": memory.FAILING,
	"fieldtype": "Datetime",
	"label": "Memory update failing since",
	"read_only": 1,
	"hidden": 1,
	"no_copy": 1,
}]

# A reply drafted when the customer's mail arrived (crm.arrival_draft). Permission level 1, which no role
# has: the stored text is read only by the draft endpoints, never through the record's own reads. CRM's
# conversion copies these onto the deal; arrival_draft.deal_inserted drops the copied draft.
DRAFT_FIELDS = [{"read_only": 1, "hidden": 1, "no_copy": 1, "permlevel": 1, **field} for field in ({
	"fieldname": arrival_draft.DUE,
	"fieldtype": "Datetime",
	"label": "Draft due",
	"search_index": 1,
}, {
	"fieldname": arrival_draft.HTML,
	"fieldtype": "Long Text",
	"label": "Draft",
}, {
	"fieldname": arrival_draft.HANDOFF,
	"fieldtype": "Small Text",
	"label": "Draft handoff",
}, {
	"fieldname": arrival_draft.FOR,
	"fieldtype": "Data",
	"label": "Draft answers",
}, {
	"fieldname": arrival_draft.AT,
	"fieldtype": "Datetime",
	"label": "Draft written",
}, {
	"fieldname": arrival_draft.PRINT,
	"fieldtype": "Long Text",
	"label": "Draft fingerprint",
}, {
	"fieldname": arrival_draft.POINTS,
	"fieldtype": "Long Text",
	"label": "Customer asked",
})]

# The side panel's Matches card: hidden until the page script has something to show (crm.matches.card).
MATCHES_FIELD = {"fieldname": matches.CARD_FIELD, "fieldtype": "HTML", "label": "Matches", "hidden": 1}
# The side panel's Notes card (crm.notes): filled by the page script.
NOTES_FIELD = {"fieldname": notes.CARD_FIELD, "fieldtype": "HTML", "label": "Notes"}
# The side panel's My note card (crm.my_note): filled by the page script.
MY_NOTE_FIELD = {"fieldname": my_note.CARD_FIELD, "fieldtype": "HTML", "label": "My note"}

CUSTOM_FIELDS = {
	"CRM Deal": [*map(dict, MEMORY_FIELDS), {
		# Won since the last memory update: the next one is told what was bought.
		"fieldname": memory.WON,
		"fieldtype": "Check",
		"label": "Memory: won since last update",
		"read_only": 1,
		"hidden": 1,
		"no_copy": 1,
	}, {
		"fieldname": CARD_FIELD,
		"fieldtype": "HTML",
		"label": "Customer card",
		"insert_after": "lead_name",
	}, {
		# The paid web order that won the deal (crm.web_orders): its total is the deal's value.
		"fieldname": WON_BY,
		"fieldtype": "Link",
		"options": WEB_ORDER,
		"label": "Won by web order",
		"read_only": 1,
		"no_copy": 1,
		"search_index": 1,
		"insert_after": "lead",
	}, *sell_requests.DEAL_FIELDS, dict(MATCHES_FIELD), dict(NOTES_FIELD), dict(MY_NOTE_FIELD), *map(dict, DRAFT_FIELDS)],
	# The website event an inquiry note was filed for (crm.inquiries): a repeat of it files nothing.
	"FCRM Note": [{
		"fieldname": EVENT_FIELD,
		"fieldtype": "Data",
		"label": "Website event id",
		"read_only": 1,
		"hidden": 1,
		"no_copy": 1,
		"search_index": 1,
		"insert_after": "reference_docname",
	}],
	# Data, as CRM's own Quotation.crm_deal: a deal deleted later must never stop a credit note.
	# Not no_copy: a credit note and an amended invoice stay on the deal.
	"Sales Invoice": [{
		"fieldname": DEAL_FIELD,
		"fieldtype": "Data",
		"label": "CRM Deal",
		"read_only": 1,
		"print_hide": 1,
		"search_index": 1,
		"insert_after": "ffl_staff_note",
	}],
	"CRM Products": [{
		"fieldname": SERIAL_FIELD,
		"fieldtype": "Link",
		"options": "Serial No",
		"label": "Gun (serial number)",
		"description": "For a gun priced one by one: the gun this line is for. Blank quotes the cheapest one in stock.",
		"insert_after": "net_amount",
	}],
	"CRM Lead": [{
		"fieldname": CATEGORY_FIELD,
		"fieldtype": "Link",
		"options": CATEGORY,
		"label": "Mail category",
		"insert_after": "status",
		"in_standard_filter": 1,
	}, {
		# The MsgId of a GunBroker member's conversation: its mail all goes to the one lead (crm.gunbroker).
		"fieldname": MSGID_FIELD,
		"fieldtype": "Data",
		"label": "GunBroker message id",
		"read_only": 1,
		"no_copy": 1,
		"search_index": 1,
		"insert_after": CATEGORY_FIELD,
	}, {
		# The conversation's other MsgIds: a member's later question joined to it (crm.mail).
		"fieldname": MORE_MSGIDS_FIELD,
		"fieldtype": "Small Text",
		"label": "More GunBroker message ids",
		"read_only": 1,
		"hidden": 1,
		"no_copy": 1,
		"insert_after": MSGID_FIELD,
	}, *map(dict, MEMORY_FIELDS), dict(MATCHES_FIELD), dict(NOTES_FIELD), dict(MY_NOTE_FIELD), *map(dict, DRAFT_FIELDS)],
	"Email Account": [{
		"fieldname": AUTO_LEAD,
		"fieldtype": "Check",
		"default": "0",
		"label": "Sync business mail to CRM",
		"description": "A staff mailbox: a customer's mail goes on their open deal, a known lead's on the lead, and mail to a team address from someone new becomes a lead. Other mail is not brought in. Team addresses: Lead Mail Settings.",
		"insert_after": "create_lead_from_incoming_email",
	}],
}


def after_install() -> None:
	ensure()


def after_app_install(app: str) -> None:
	"""hooks after_app_install: Frappe CRM installed on a site that already runs the POS. The deploy
	migrates right after (deploy/prod/auto_deploy.sh), so the product backfill waits for that
	migrate's :func:`ensure`: it must not run against a site whose migrate is still going."""
	if app == "crm":
		ensure(backfill=False)


def ensure(backfill: bool = True) -> dict:
	"""after_install / after_migrate / CRM installed: idempotent. Never raises: a thrown hook aborts
	the whole migrate."""
	if not installed():
		return {"skipped": "crm not installed"}
	try:
		_as_administrator(ensure_mail_account_index)
	except Exception:
		frappe.log_error(title=f"[{TITLE}] Communication email_account index not made", message=frappe.get_traceback())
	try:
		_as_administrator(ensure_custom_fields)
		_as_administrator(ensure_settings)
		_as_administrator(ensure_crm_settings)
		_as_administrator(ensure_crm_currency)
		_as_administrator(ensure_deal_stages)
		_as_administrator(ensure_other_mail)
		_as_administrator(ensure_lead_sources)
		_as_administrator(ensure_deal_properties)
		_as_administrator(ensure_done_status)
		_as_administrator(ensure_sidebar_views)
		_as_administrator(ensure_my_conversations_by_assignment)
		_as_administrator(ensure_display_names)
		_as_administrator(ensure_deal_name_columns)
		_as_administrator(ensure_deal_name_filter)
		_as_administrator(ensure_follow_up_status)
		_as_administrator(ensure_morning_digest_off)
		_as_administrator(remove_gateway_client)
		_as_administrator(take_over_lead_flags)
		_as_administrator(ensure_contact_script)
		_as_administrator(ensure_reply_scripts)
		_as_administrator(apply_pos_link)
		_as_administrator(lambda: memory.refresh_layout(on_migrate=True))
		_as_administrator(notes.place)
		_as_administrator(my_note.place)
		_as_administrator(unread.start)
		_as_administrator(team.apply)
		_as_administrator(version.ensure_menu_item)
		if backfill:
			enqueue_backfill()
	except Exception:
		frappe.log_error(title=f"[{TITLE}] setup.ensure failed", message=frappe.get_traceback())
		return {"error": 1}
	return {"ok": 1}


def ensure_mail_account_index() -> bool:
	"""An index on ``Communication.email_account``. Frappe's IMAP pull sets every stored mail of an
	account to uid -1 on the account's first pull or a changed UIDVALIDITY (``check_imap_uidvalidity``),
	with ``WHERE communication_medium = 'Email' AND email_account = …``; with no index that statement
	scans, and under REPEATABLE READ locks, every Communication row and the gaps between them, and the
	pull keeps those locks while it fetches up to 100 mails from the server. Every other mail written
	meanwhile (another mailbox's pull, a sent mail) then waits and fails with a lock wait timeout. With
	the index it locks that account's rows only. Kept by a Property Setter (``search_index``), so
	Frappe's schema sync keeps the index instead of dropping it. Returns whether the index was made.

	lazy: the optimizer may still scan the table for an account holding a large share of all mail (a
	busy team mailbox), so its own first pull still locks wide; upgrade path: none on our side short of
	replacing Frappe's statement."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	if not cint(frappe.get_meta("Communication").get_field("email_account").get("search_index")):
		make_property_setter("Communication", "email_account", "search_index", "1", "Check",
			validate_fields_for_doctype=False)
		frappe.clear_cache(doctype="Communication")
	if frappe.db.get_column_index("tabCommunication", "email_account", unique=False):
		return False
	frappe.db.add_index("Communication", ["email_account"])   # DDL: commits, as every migrate step does
	return True


def ensure_custom_fields() -> None:
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(CUSTOM_FIELDS, ignore_validate=True)


def ensure_settings() -> bool:
	"""Once per site: our own domains from the site's Email Domain records. Remembered with a site
	global, so a manager who empties the list later keeps it empty. Waits for the migrate that
	creates the Single (CRM installed on a site still on the code before it)."""
	if frappe.db.get_global(SEEDED_FLAG) or not frappe.db.exists("DocType", SETTINGS):
		return False
	doc = frappe.get_doc(SETTINGS)
	if not (doc.own_domains or "").strip():
		doc.own_domains = "\n".join(sorted(set(frappe.get_all("Email Domain", pluck="domain_name"))))
	doc.save(ignore_permissions=True)  # our own Single, written by install/migrate as Administrator
	frappe.db.set_global(SEEDED_FLAG, "1")
	return True


def _default_company() -> str | None:
	return frappe.defaults.get_global_default("company") \
		or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]


def ensure_crm_settings() -> dict:
	"""ERPNext CRM Settings on for this site with CRM's own Product → Item push off
	(``sync_products`` 0: products come from Items; ``crm.product`` pushes the edits a
	manager may make). Returns the values it changed."""
	if not frappe.db.exists("DocType", CRM_SETTINGS):
		return {}
	settings = frappe.get_single(CRM_SETTINGS)
	want = {"enabled": 1, "is_erpnext_in_different_site": 0, "sync_products": 0}
	if not settings.erpnext_company:
		want["erpnext_company"] = _default_company()
	changed = {k: v for k, v in want.items() if v is not None and settings.get(k) != v}
	if changed:
		frappe.db.set_single_value(CRM_SETTINGS, dict(changed))   # it adds `modified` to the dict it gets
		settings = frappe.get_single(CRM_SETTINGS)
	# What CRM's save would set up for a same-site integration, minus the Item permission grant.
	settings.create_custom_fields()
	settings.add_quotation_to_option()
	settings.create_crm_form_script()
	frappe.clear_document_cache(CRM_SETTINGS, CRM_SETTINGS)
	return changed


def ensure_crm_currency() -> str | None:
	"""CRM's own currency is the store's. CRM saves its settings at install, so a site that gets CRM
	before its setup wizard keeps whatever Frappe's default was then. A deal in the store's currency
	then asks a public rate API on every insert (CRM Deal ``update_exchange_rate``); with that API
	unreachable CRM refuses the deal, and a customer's mail stays unrouted. Returns the currency set."""
	company = _default_company()
	currency = company and frappe.db.get_value("Company", company, "default_currency")
	if not currency or frappe.db.get_single_value(FCRM_SETTINGS, "currency") == currency:
		return None
	# Not a save: CRM makes the field read-only once set, and its save re-runs its own setup.
	frappe.db.set_single_value(FCRM_SETTINGS, "currency", currency)
	frappe.clear_document_cache(FCRM_SETTINGS, FCRM_SETTINGS)
	return currency


def ensure_deal_stages() -> bool:
	"""Once per site: CRM's stock deal stages become the ones a gun store uses. Remembered with a site
	global, so a stage a manager adds or renames later stays. A stage a site has already replaced is
	left alone."""
	if frappe.db.get_global(DEAL_STAGES_FLAG):
		return False
	moved = {}
	for old, new in RENAMED_STAGES.items():
		if frappe.db.exists(STATUS, old) and not frappe.db.exists(STATUS, new):
			frappe.rename_doc(STATUS, old, new, force=True)
			moved[old] = new
	for old, new in DROPPED_STAGES.items():
		if frappe.db.exists(STATUS, old) and frappe.db.exists(STATUS, new):
			frappe.db.set_value(DEAL, {"status": old}, "status", new)
			frappe.delete_doc(STATUS, old, ignore_permissions=True)
			moved[old] = new
	for position, stage in enumerate(DEAL_STAGES, 1):
		if frappe.db.exists(STATUS, stage):
			frappe.db.set_value(STATUS, stage, "position", position)
	_move_stages_in_saved_views(moved)
	frappe.db.set_global(DEAL_STAGES_FLAG, "1")
	return True


def _move_stages_in_saved_views(moved: dict) -> None:
	"""A saved Deal view keeps stage names as JSON, in its filter and its kanban columns, where a
	rename does not reach them."""
	def swap(value):
		return [swap(v) for v in value] if isinstance(value, list) else moved.get(value, value)

	views = frappe.get_all("CRM View Settings", filters={"dt": DEAL}, fields=["name", "filters", "kanban_columns"])
	for view in views:
		filters = json.loads(view.filters or "{}")
		if "status" in filters:
			filters["status"] = swap(filters["status"])
		columns = {}   # two old stages can land on one new stage: its column appears once
		for column in json.loads(view.kanban_columns or "[]"):
			column["name"] = swap(column.get("name"))
			columns.setdefault(column["name"], column)
		frappe.db.set_value("CRM View Settings", view.name, {"filters": json.dumps(filters),
			"kanban_columns": json.dumps(list(columns.values()))}, update_modified=False)


def ensure_other_mail() -> None:
	"""The Other mail status always (mail depends on it); the categories and first rules once per site,
	so a manager who removes one keeps it removed."""
	if not frappe.db.exists("CRM Lead Status", OTHER_MAIL):
		frappe.get_doc({"doctype": "CRM Lead Status", "lead_status": OTHER_MAIL, "type": "On Hold", "color": "gray",
			"position": 99}).insert(ignore_permissions=True)
	if frappe.db.get_global(MAIL_SETUP_FLAG) or not frappe.db.exists("DocType", CATEGORY):
		return
	for name in MAIL_CATEGORIES:
		if not frappe.db.exists(CATEGORY, name):
			frappe.get_doc({"doctype": CATEGORY, "category_name": name}).insert(ignore_permissions=True)
	settings = frappe.get_doc(SETTINGS)
	have = {rule.domain for rule in settings.get("category_rules") or []}
	for domain, category in CATEGORY_RULES.items():
		if domain not in have:
			settings.append("category_rules", {"domain": domain, "category": category})
	settings.save(ignore_permissions=True)   # our own Single, written by install/migrate as Administrator
	frappe.db.set_global(MAIL_SETUP_FLAG, "1")


def ensure_lead_sources() -> None:
	"""The sources a lead made by the system carries: the website's inquiry form and GunBroker's
	member questions. Each is made when missing, as a lead cannot name a source that is not there."""
	for source in LEAD_SOURCES:
		if not frappe.db.exists("CRM Lead Source", source):
			frappe.get_doc({"doctype": "CRM Lead Source", "source_name": source}).insert(ignore_permissions=True)


def _waiting_order(doctype: str) -> str:
	return f"{WAITING} asc" if frappe.get_meta(doctype).has_field(WAITING) else "modified asc"


def _inbox_columns() -> dict:
	"""The Inbox's columns: who, who owns it, since when, what about."""
	waiting = frappe.get_meta(DEAL).has_field(WAITING)
	columns = [dict(NAME_COLUMN, width="12rem"),
		{"label": "Owner", "type": "Link", "key": "deal_owner", "options": "User", "width": "10rem"},
		*([{"label": "Waiting since", "type": "Datetime", "key": WAITING, "width": "9rem"}] if waiting else []),
		{"label": "Summary", "type": "Data", "key": memory.SUMMARY, "width": "22rem"},
		{"label": "Status", "type": "Link", "key": "status", "options": STATUS, "width": "8rem"},
		{"label": "Email", "type": "Data", "key": "email", "width": "12rem"}]
	return {"columns": columns, "rows": ["name", "currency", "modified", "_assign", *(c["key"] for c in columns)]}


def _other_mail_view() -> dict:
	from crm.fcrm.doctype.crm_lead.crm_lead import CRMLead

	columns = CRMLead.default_list_data()
	return {"filters": {"status": OTHER_MAIL},
		"columns": [{"label": "Mail category", "type": "Link", "key": CATEGORY_FIELD, "options": CATEGORY, "width": "10rem"},
			*columns["columns"]], "rows": [*columns["rows"], CATEGORY_FIELD]}


def _sell_view() -> dict:
	field = sell_requests.FIELDS
	columns = [dict(NAME_COLUMN, width="16rem"),
		*({"label": label, "type": "Data", "key": field[label], "width": "9rem"}
			for label in ("Manufacturer", "Model", "Caliber", "Condition")),
		{"label": "Offer", "type": "Currency", "key": sell_requests.OFFER, "align": "right", "width": "8rem"},
		{"label": "Status", "type": "Link", "key": "status", "options": STATUS, "width": "9rem"},
		{"label": "Last Modified", "type": "Datetime", "key": "modified", "width": "8rem"}]
	return {"filters": {sell_requests.SELL: 1}, "columns": columns, "rows": ["name", "currency", *(c["key"] for c in columns)]}


def sidebar_views() -> list[tuple[str, str, str, dict]]:
	"""The shared views, in sidebar order: (doctype, route, label, spec)."""
	finished = [*frappe.get_all(STATUS, filters={"type": ["in", ["Won", "Lost"]]}, pluck="name"), DONE]
	waiting = _waiting_order(DEAL)
	inbox = dict(_inbox_columns(), order_by=waiting,
		filters={"deal_owner": ["is", "not set"], "communication_status": "Open", "status": ["not in", finished]})
	mine = dict(_inbox_columns(), order_by=f"communication_status asc,{waiting}",
		filters={**MINE, "status": ["not in", finished]})
	return [(DEAL, "Deals", INBOX, inbox), (DEAL, "Deals", MY_CONVERSATIONS, mine),
		(DEAL, "Deals", SELL_VIEW, _sell_view()), (LEAD, "Leads", OTHER_MAIL, _other_mail_view())]


def ensure_sidebar_views() -> list[str]:
	"""Once per site, the shared views in the sidebar, in this order: Inbox (nobody's conversations
	waiting for an answer, the longest wait first), My conversations (mine not finished, waiting ones
	first), Sell requests, Other mail. CRM lists shared views in the order they were made, so all four
	are made again: Sell requests and Other mail as they were (a manager's changes kept), and one a manager
	deleted (its earlier seed flag set) stays deleted. The views of earlier versions (My follow-ups, New
	customers) go. Returns the views made."""
	if frappe.db.get_global(SIDEBAR_FLAG):
		return []
	views = sidebar_views()
	gone = {SELL_VIEW: SELL_VIEW_FLAG, OTHER_MAIL: VIEWS_FLAG}
	old = {(v.dt, v.label): v for v in frappe.get_all("CRM View Settings", fields=["*"], order_by="creation asc",
		filters={"public": 1, "label": ["in", [FOLLOW_UPS, NEW_CUSTOMERS, *(v[2] for v in views)]]})}
	made = []
	frappe.db.savepoint("ffl_crm_sidebar")
	try:
		if old:
			frappe.db.delete("CRM View Settings", {"name": ["in", [v.name for v in old.values()]]})
		for doctype, route, label, spec in views:
			kept = old.get((doctype, label)) if label in gone else None
			if kept:   # made again as it was, so it comes after the ones above
				doc = frappe.get_doc({k: v for k, v in kept.items() if k not in ("name", "creation", "modified")}
					| {"doctype": "CRM View Settings"})
				doc.insert(ignore_permissions=True)
				frappe.db.set_value("CRM View Settings", doc.name, "user", kept.user or "")
			elif label in gone and frappe.db.get_global(gone[label]):
				continue   # a manager deleted it
			else:
				_ensure_view(doctype, route, label, **spec)
			made.append(label)
	except Exception:
		frappe.db.rollback(save_point="ffl_crm_sidebar")   # the views stay as they were; the next migrate tries again
		raise
	for flag in (SIDEBAR_FLAG, *gone.values()):
		frappe.db.set_global(flag, "1")
	return made


# What staff read instead of CRM's Deal and Lead (its pages show its words through Frappe's translations,
# English included): a customer's deal is a conversation; a lead only holds mail not sorted yet (crm.mail).
DISPLAY_NAMES = {
	"Deals": "Conversations", "Deal": "Conversation",
	"New Deal": "New conversation", "Create Deal": "Create conversation", "Convert to Deal": "Convert to conversation",
	"Leads": "Unsorted", "CRM Deal": "Conversation", "CRM Lead": "Unsorted",
}   # not "Lead" or "deal": Frappe translates every app's words, and ERPNext has its own Lead
DISPLAY_NAMES_FLAG = "ffl_crm_display_names_seeded"


def ensure_display_names() -> list[str]:
	"""Once per site: :data:`DISPLAY_NAMES` as Translation records, in English and the site's language,
	so CRM's sidebar, lists, pages and notices say Conversations and Unsorted. A source a site already
	translates is left alone; a manager may change or delete them later. Returns the sources added."""
	if frappe.db.get_global(DISPLAY_NAMES_FLAG):
		return []
	languages = {"en", frappe.db.get_single_value("System Settings", "language") or "en"}
	added = []
	for language in sorted(languages):
		for source, shown in DISPLAY_NAMES.items():
			if frappe.db.exists("Translation", {"language": language, "source_text": source}):
				continue
			frappe.get_doc({"doctype": "Translation", "language": language, "source_text": source,
				"translated_text": shown}).insert(ignore_permissions=True)
			added.append(source)
	frappe.db.set_global(DISPLAY_NAMES_FLAG, "1")
	return added


def ensure_done_status() -> bool:
	"""Once per site: the deal stage Done (:data:`crm.deals.DONE`), of type On Hold, after the ongoing
	stages: a conversation staff closed with no sale won or lost. Found by its name: not to be renamed."""
	if frappe.db.get_global(DONE_FLAG):
		return False
	made = False
	if not frappe.db.exists(STATUS, DONE):
		last = frappe.get_all(STATUS, filters={"type": ["in", ["Open", "Ongoing"]]}, fields=["position"],
			order_by="position desc", limit=1)
		after = (last[0].position or 0) if last else 0
		for later in frappe.get_all(STATUS, filters={"position": [">", after]}, fields=["name", "position"]):
			frappe.db.set_value(STATUS, later.name, "position", later.position + 1, update_modified=False)
		frappe.get_doc({"doctype": STATUS, "deal_status": DONE, "type": DONE_TYPE, "color": "gray",
			"position": after + 1}).insert(ignore_permissions=True)   # after the ongoing stages, before Won
		made = True
	frappe.db.set_global(DONE_FLAG, "1")
	return made


def ensure_deal_properties() -> list[str]:
	"""CRM Deal's title, quick filter and label as :data:`DEAL_PROPERTIES` say, by Property Setter (it
	outranks CRM's JSON on every upgrade). Only a property that differs is written. Returns those."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	meta = frappe.get_meta(DEAL)
	changed = []
	for field, prop, value, kind in DEAL_PROPERTIES:
		current = meta.get(prop) if field is None else meta.get_field(field).get(prop)
		if str(current if current is not None else "") != value:
			make_property_setter(DEAL, field, prop, value, kind, for_doctype=field is None)
			changed.append(prop if field is None else f"{field}.{prop}")
	if changed:
		frappe.clear_cache(doctype=DEAL)
	return changed


def deal_list_data() -> dict:
	"""The Deals list's columns and rows: CRM's own, the person's name first."""
	from crm.fcrm.doctype.crm_deal.crm_deal import CRMDeal

	data = CRMDeal.default_list_data()
	return {"columns": [dict(NAME_COLUMN), *data["columns"]], "rows": [*data["rows"], NAME_COLUMN["key"]]}


def _deal_columns_named(view, stock: list[str]) -> dict | None:
	"""The columns and rows that put the name first in a saved Deals list *view* showing CRM's own
	columns (*stock*, their keys; none saved counts as those): a user's standard view (CRM saves one
	on their first filter or sort change, from CRM's own columns) and the shared My follow-ups.
	None for any other view, and for one whose columns someone chose."""
	if view.get("dt") != DEAL or (view.get("type") or "list") != "list":
		return None
	if not (view.get("is_standard") or (view.get("public") and view.get("label") in (FOLLOW_UPS, INBOX))):
		return None
	if [c.get("key") for c in json.loads(view.get("columns") or "[]")] not in ([], stock):
		return None
	data = deal_list_data()
	rows = json.loads(view.get("rows") or "[]") or data["rows"]
	return {"columns": json.dumps(data["columns"]),
		"rows": json.dumps(rows if NAME_COLUMN["key"] in rows else [*rows, NAME_COLUMN["key"]])}


def _stock_deal_keys() -> list[str]:
	from crm.fcrm.doctype.crm_deal.crm_deal import CRMDeal

	return [c["key"] for c in CRMDeal.default_list_data()["columns"]]


def name_column_on_validate(doc, method=None) -> None:
	"""CRM View Settings validate: a Deals list view saved on CRM's own columns gets the name first,
	so a user's first filter change never drops it (see :func:`_deal_columns_named`)."""
	named = _deal_columns_named(doc, _stock_deal_keys())
	if named:
		doc.update(named)
		doc.load_default_columns = 0


def ensure_deal_name_columns() -> list[str]:
	"""Once per site: saved Deals list views made before :func:`name_column_on_validate` that show
	CRM's own columns get the name first (see :func:`_deal_columns_named`). A view whose columns
	someone chose, and every view a user made, is left alone. Returns the views changed."""
	if frappe.db.get_global(DEAL_COLUMNS_FLAG):
		return []
	stock = _stock_deal_keys()
	changed = []
	for view in frappe.get_all("CRM View Settings", filters={"dt": DEAL, "type": "list"},
			fields=["name", "dt", "type", "label", "public", "is_standard", "columns", "rows"]):
		named = _deal_columns_named(view, stock)
		if not named:
			continue
		frappe.db.set_value("CRM View Settings", view.name, {**named, "load_default_columns": 0},
			update_modified=False)
		changed.append(view.name)
	frappe.db.set_global(DEAL_COLUMNS_FLAG, "1")
	return changed


def ensure_deal_name_filter() -> bool:
	"""Once per site: the name is the Deals list's first quick filter, as on Leads (CRM keeps the
	site's quick filters in CRM Global Settings, made on its install; a manager may change them later).
	Through CRM's own call, which also marks the field a standard filter. Returns whether it was added."""
	if frappe.db.get_global(DEAL_FILTER_FLAG):
		return False
	from crm.api.doc import get_quick_filters, update_quick_filters

	current = [f["fieldname"] for f in get_quick_filters(DEAL, cached=False)]
	added = NAME_COLUMN["key"] not in current
	if added:
		update_quick_filters(json.dumps([NAME_COLUMN["key"], *current]), json.dumps(current), DEAL)
	frappe.db.set_global(DEAL_FILTER_FLAG, "1")
	return added


def ensure_morning_digest_off() -> bool:
	"""Once per site: CRM's morning digest off (:data:`MORNING_DIGEST`). It mails every sales user the
	titles of their records, tasks and waiting replies unredacted, beside the store's own daily mail
	(``crm.digest``, which puts them through ``crm.sensitive.redact``). Remembered with a site global, so
	a manager who turns it on later keeps it on. A CRM without the switch is left alone and asked again
	on the next migrate (CRM's own patch turns it on during the migrate that brings it, before this
	runs). Returns whether it turned the digest off."""
	if frappe.db.get_global(MORNING_DIGEST_FLAG) or not frappe.get_meta(FCRM_SETTINGS).has_field(MORNING_DIGEST):
		return False
	changed = bool(cint(frappe.db.get_single_value(FCRM_SETTINGS, MORNING_DIGEST)))
	if changed:
		frappe.db.set_single_value(FCRM_SETTINGS, MORNING_DIGEST, 0)
		frappe.clear_document_cache(FCRM_SETTINGS, FCRM_SETTINGS)
	frappe.db.set_global(MORNING_DIGEST_FLAG, "1")
	return changed


def remove_gateway_client() -> bool:
	"""CRM's OAuth Client for its AI gateway (:data:`GATEWAY_CLIENT`) gone, with any token or code issued
	to it. Only the gateway's own client: one whose redirect points elsewhere is somebody's and stays.
	Returns whether it removed one."""
	redirect = frappe.db.get_value("OAuth Client", GATEWAY_CLIENT, "default_redirect_uri")
	if not redirect:
		return False
	from crm.api.connector import is_gateway

	if not is_gateway(redirect):
		return False
	for doctype in ("OAuth Bearer Token", "OAuth Authorization Code"):
		frappe.db.delete(doctype, {"client": GATEWAY_CLIENT})
	frappe.db.delete("OAuth Client Role", {"parent": GATEWAY_CLIENT, "parenttype": "OAuth Client"})
	# Not delete_doc, which queues a dynamic-link sweep: nothing links to a client but the rows above.
	frappe.db.delete("OAuth Client", {"name": GATEWAY_CLIENT})
	frappe.clear_document_cache("OAuth Client", GATEWAY_CLIENT)
	return True


def drop_gateway_client(doc, method=None) -> None:
	"""OAuth Client on_update: CRM's gateway client goes the moment CRM writes it."""
	if doc.name == GATEWAY_CLIENT:
		remove_gateway_client()


def ensure_follow_up_status() -> list[str]:
	"""Once per site: CRM's two communication-status switches on (:data:`FOLLOW_UP_SWITCHES`), so a
	sent mail marks a record Replied and a new mail reopens it. Remembered with a site global: a manager
	who turns one off later keeps it off. A switch the installed CRM does not have is skipped. Returns
	the switches it turned on."""
	if frappe.db.get_global(FOLLOW_UPS_FLAG):
		return []
	meta = frappe.get_meta(FCRM_SETTINGS)
	changed = [f for f in FOLLOW_UP_SWITCHES if meta.has_field(f) and not frappe.db.get_single_value(FCRM_SETTINGS, f)]
	if changed:
		frappe.db.set_single_value(FCRM_SETTINGS, {f: 1 for f in changed})
		frappe.clear_document_cache(FCRM_SETTINGS, FCRM_SETTINGS)
	frappe.db.set_global(FOLLOW_UPS_FLAG, "1")
	return changed


def ensure_my_conversations_by_assignment() -> bool:
	"""The shared My conversations view as earlier versions made it (on the owner, or on the assignment with
	an operator CRM's filter panel does not show) filters on the assignment as :data:`MINE` says. A view a
	manager changed is left alone. Returns whether it changed."""
	name = frappe.db.get_value("CRM View Settings", {"dt": DEAL, "label": MY_CONVERSATIONS, "public": 1}, "name")
	if not name:
		return False
	filters = json.loads(frappe.db.get_value("CRM View Settings", name, "filters") or "{}")
	rest = {k: v for k, v in filters.items() if k != "status"}
	if rest not in MINE_BEFORE:
		return False
	for key in rest:
		filters.pop(key)
	frappe.db.set_value("CRM View Settings", name, "filters", json.dumps({**MINE, **filters}))
	return True


def _ensure_view(doctype: str, route: str, label: str, filters: dict, order_by: str = "modified desc",
		columns: list | None = None, rows: list | None = None) -> None:
	found = {"dt": doctype, "label": label, "public": 1}
	if frappe.db.exists("CRM View Settings", found):
		return
	view = frappe.get_doc({"doctype": "CRM View Settings", "dt": doctype, "label": label, "type": "list", "public": 1,
		"route_name": route, "filters": json.dumps(filters), "order_by": order_by,
		"load_default_columns": 0 if columns else 1, "columns": json.dumps(columns or []), "rows": json.dumps(rows or [])})
	view.insert(ignore_permissions=True)
	frappe.db.set_value("CRM View Settings", view.name, "user", "")   # shared views have this, not NULL (CRM's get_views)


def take_over_lead_flags() -> list[str]:
	"""Every Email Account with CRM's own lead switch on gets ours instead (CRM's would make a
	lead for a customer we already know)."""
	if not frappe.get_meta("Email Account").has_field("create_lead_from_incoming_email"):
		return []
	names = frappe.get_all("Email Account", filters={"create_lead_from_incoming_email": 1}, pluck="name")
	for name in names:
		frappe.db.set_value("Email Account", name, {AUTO_LEAD: 1, "create_lead_from_incoming_email": 0},
			update_modified=False)
	return names


def ensure_contact_script() -> None:
	"""The Contact page's Email button (CRM runs only enabled scripts)."""
	if not frappe.db.exists("DocType", "CRM Form Script"):
		return
	if not frappe.db.exists("CRM Form Script", CONTACT_SCRIPT):
		frappe.get_doc({"doctype": "CRM Form Script", "name": CONTACT_SCRIPT, "dt": "Contact", "view": "Form",
			"script": CONTACT_SCRIPT_JS, "enabled": 1}).insert(ignore_permissions=True)
		return
	current = frappe.db.get_value("CRM Form Script", CONTACT_SCRIPT, ["script", "enabled"], as_dict=True)
	if current.script != CONTACT_SCRIPT_JS or not current.enabled:
		frappe.db.set_value("CRM Form Script", CONTACT_SCRIPT, {"script": CONTACT_SCRIPT_JS, "enabled": 1})


def ensure_reply_scripts() -> None:
	"""The Lead and Deal pages' Draft reply and Insert price buttons: on always, each button shown by
	what ``reply_draft_ready`` answers (an extension drafting, the POS link on)."""
	if not frappe.db.exists("DocType", "CRM Form Script"):
		return
	for name, (doctype, script, *view) in REPLY_SCRIPTS.items():
		want = {"script": script, "enabled": 1}
		if not frappe.db.exists("CRM Form Script", name):
			frappe.get_doc({"doctype": "CRM Form Script", "name": name, "dt": doctype, "view": (view or ["Form"])[0], **want}
				).insert(ignore_permissions=True)
		elif frappe.db.get_value("CRM Form Script", name, list(want), as_dict=True) != want:
			frappe.db.set_value("CRM Form Script", name, want)


def apply_pos_link() -> None:
	"""The Deal page follows Lead Mail Settings › crm_pos_link: the script runs and the card's section
	shows only while it is on. Migrate and that page's save, by whoever may change the settings."""
	if not frappe.db.exists("DocType", "CRM Form Script"):
		return
	from ffl_core.crm.holds import holds_on

	on = pos_link_on()
	want = {"script": deal_script_js(holds_on()), "enabled": 1 if on else 0}
	if not frappe.db.exists("CRM Form Script", DEAL_SCRIPT):
		frappe.get_doc({"doctype": "CRM Form Script", "name": DEAL_SCRIPT, "dt": DEAL, "view": "Form", **want}
			).insert(ignore_permissions=True)
	elif frappe.db.get_value("CRM Form Script", DEAL_SCRIPT, list(want), as_dict=True) != want:
		frappe.db.set_value("CRM Form Script", DEAL_SCRIPT, want)
	_place_card_section(on)
	matches.place(on)


def _place_card_section(on: bool) -> None:
	if not frappe.db.exists("CRM Fields Layout", SIDE_PANEL):
		return
	layout = frappe.get_doc("CRM Fields Layout", SIDE_PANEL)
	sections = json.loads(layout.layout or "[]")
	before = json.dumps(sections)
	# The Gun offered card (shown on a sell request only, by its field's depends_on) above the customer's.
	for name, label, column, field in ((CARD_SECTION, "Customer", "ffl_customer_column", CARD_FIELD),
			(SELL_SECTION, "Gun offered", "ffl_sell_column", sell_requests.CARD)):
		present = any(section.get("name") == name for section in sections)
		if on and not present:
			at = 1 if sections and sections[0].get("name") == "contacts_section" else 0
			sections.insert(at, {"name": name, "label": label, "opened": True,
				"columns": [{"name": column, "fields": [field]}]})
		elif not on and present:
			sections = [section for section in sections if section.get("name") != name]
	if json.dumps(sections) == before:
		return
	layout.layout = json.dumps(sections)
	layout.save(ignore_permissions=True)


def enqueue_backfill() -> bool:
	"""Once per site, on the long queue: every Item becomes a CRM Product."""
	if frappe.db.get_global(BACKFILL_FLAG):
		return False
	frappe.enqueue("ffl_core.crm.item.backfill_products", queue="long", job_id=BACKFILL_JOB,
		deduplicate=True, enqueue_after_commit=True)
	return True


def _as_administrator(fn):
	prev = frappe.session.user
	frappe.set_user("Administrator")
	try:
		return fn()
	finally:
		frappe.set_user(prev)
