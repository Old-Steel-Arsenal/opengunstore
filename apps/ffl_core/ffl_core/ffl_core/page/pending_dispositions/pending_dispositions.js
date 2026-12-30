// Pending Order: every order that still owes something, from four sources drawn as one card.
//   Counter orders (a submitted Sales Invoice, ffl_core.api.manual_order): Dispose (bound book, stock,
//     FastBound) and Ship (ShipStation) are independent, in either order; neither waits on the other.
//     Mark Shipped / Picked Up is Ship's second action, and on the card only when Ship cannot be used.
//   Web orders (Woo Online Order): Dispose only; WooCommerce's own plugin buys the label.
//   GunBroker orders (ffl_integrations.gunbroker): Record Payment opens Dispose and Ship; no Edit or
//     Cancel, because the seller cannot undo the sale there.
//   Pre-orders (ffl_core.preorder): money is taken, used and paid back at the register.

// row.source → which of the three a card is. Anything unrecognised reads as a
// counter order, which is the conservative default: it is the only kind whose
// row shape this page has always been able to render.
const KIND = { woo: 'woo', gunbroker: 'gunbroker' };

// What each kind of order may do. A table, not a pile of `!isWeb` conditions:
// the negations are what made "not web" quietly mean "counter", and a third
// source turned every one of them into a wrong answer.
const CAPABILITIES = {
	counter: {
		// pickup: a counter pickup whose gun was ordered to the store is handed
		// over on a 4473 ticket (ffl_core.api.counter_pickup), like a web pickup.
		ship: true, markShipped: true, recordPayment: true,
		markPaymentReceived: false, edit: true, cancel: true, pickup: true,
		wcStatusBadge: false, gbStatusBadge: false, progressBadges: true,
		assignSerial: false, unitRefund: false,
	},
	woo: {
		// WooCommerce's own ShipStation plugin buys the web label, so POS never
		// pushes a web order; and a web order is paid before it reaches us.
		ship: false, markShipped: false, recordPayment: false,
		markPaymentReceived: false, edit: false, cancel: false, pickup: true,
		wcStatusBadge: true, gbStatusBadge: false, progressBadges: false,
		// A uniform-price product sells interchangeable guns: the card names a
		// gun for each unit (assign_units), as on WooCommerce's order screen.
		assignSerial: true, unitRefund: false,
	},
	gunbroker: {
		ship: true, markShipped: false, recordPayment: false,
		// pickup: the buyer named this store as the receiving dealer.
		markPaymentReceived: true, edit: false, cancel: false, pickup: true,
		wcStatusBadge: false, gbStatusBadge: true, progressBadges: true,
		// A model-level listing sells interchangeable guns: the card names a gun
		// for each unit sold (assign_units) before Dispose may run.
		assignSerial: true,
		// An oversold unit the buyer was refunded for on GunBroker needs no gun.
		unitRefund: true,
	},
};

// Dispose is one button over three different backends.
const DISPOSE_METHOD = {
	counter: 'ffl_core.api.manual_order.dispose_order',
	woo: 'ffl_woo_sync.woocommerce.fulfillment.dispose_web_order',
	gunbroker: 'ffl_integrations.gunbroker.fulfillment.dispose_gb_order',
};
const DISPOSE_ARG = {
	counter: 'sales_invoice',
	woo: 'woo_online_order',
	gunbroker: 'gunbroker_order',
};
// Pickup opens the counter ticket for the 4473; the order goes as DISPOSE_ARG.
const PICKUP_METHOD = {
	counter: 'ffl_core.api.counter_pickup.open_pickup_invoice',
	woo: 'ffl_woo_sync.woocommerce.pickup.pickup_web_order',
	gunbroker: 'ffl_integrations.gunbroker.pickup.pickup_gb_order',
};
// Naming the gun for a unit (assignSerial kinds only); the order goes as DISPOSE_ARG.
const ASSIGN_METHOD = {
	woo: 'ffl_woo_sync.woocommerce.unit_assign.assign_web_unit_serial',
	gunbroker: 'ffl_integrations.gunbroker.fulfillment.assign_gb_unit_serial',
};
// Web and GunBroker orders carry loose-stock lines (ammo, optics, parts): Dispose asks
// where in the store each came from. A counter order named it when it was rung up.
const PD_STOCK_LINES_METHOD = {
	woo: 'ffl_woo_sync.woocommerce.fulfillment.get_dispose_stock_lines',
	gunbroker: 'ffl_integrations.gunbroker.fulfillment.get_dispose_stock_lines',
};

// ---- Where the loose stock came from — PURE KERNEL ------------------------------
// One dropdown per stock line that is in a location; a line that is in no location
// (all unassigned) has nothing to pick and is left out. Blank = "not said": the units
// then show on the Storage Locations "Not placed" tab to be confirmed.
// Dialog labels and <option> text are written as HTML, and an item name is free text: escaped here.
function pdEscape(text) {
	return String(text === null || text === undefined ? '' : text)
		.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function pdLocationFields(lines) {
	return (lines || []).filter((l) => (l.locations || []).length).map((l, i) => ({
		fieldname: `stg_loc_${i}`,
		line: String(l.line),
		label: `${pdEscape(l.qty)} × ${pdEscape(l.item_name || l.item_code)}`,
		options: [{ value: '', label: '' }].concat(l.locations.map((o) => ({ value: o.location, label: `${pdEscape(o.label)} (${pdEscape(o.qty)})` }))),
		default: l.chosen || '',
	}));
}

// {line: location} for the dropdowns the clerk filled in.
function pdCollectLocations(fields, values) {
	const out = {};
	(fields || []).forEach((f) => {
		const v = (values || {})[f.fieldname];
		if (v) out[f.line] = v;
	});
	return out;
}

// ---- Model-level units — PURE KERNEL ------------------------------------------
// A unit still needs staff when it has no gun (or its gun was lost to a conflict)
// and was not refunded on GunBroker. Dispose stays disabled while any does.
function pdOpenUnits(units) {
	return (units || []).filter((u) => !u.refunded && (!u.serial || u.error)).length;
}

// The units a "Confirm all" press would assign: the ones holding a suggestion.
function pdSuggestedUnits(units) {
	return (units || []).filter((u) => !u.refunded && !u.serial && u.suggested);
}

// ---- Agreements — PURE KERNEL ----------------------------------------------------
// What a counter order's sale still needs signed (manual_order._agreement_rows),
// one row per agreement (per gun for an Each firearm sold one). The kind picks the
// label and colour; an unsigned one never blocks the card — Dispose may override.
function pdAgreementKind(a) {
	if (!a) return 'missing';
	if (a.signed) return 'signed';
	if (a.state === 'pending') return a.link_open ? 'sent' : 'link_expired';
	if (a.state === 'expired') return 'expired';
	return 'missing';
}

// "Used Item Agreement, Bill of Sale (SN1)" — the unsigned ones, for a message (escaped).
function pdAgreementNames(rows) {
	return (rows || []).map((a) => pdEscape(a.template) + (a.serial_no ? ` (${pdEscape(a.serial_no)})` : '')).join(', ');
}

// ---- Sections — PURE KERNEL, no DOM / frappe / __() ----
// The server stamps every row (counter, web, GunBroker) with `stage`; the page
// groups by it in this order, filters by source, searches, and sorts each
// section oldest-first. Unit-tested under Node in tests/js/pending_sections.test.js.
const PD_STAGE_ORDER = ['blocked', 'to_place', 'waiting', 'ready_ship', 'ready_pickup', 'disposing'];
// Which button is THE next action in each section; every other button on the
// card drops to secondary styling.
const PD_PRIMARY = {
	blocked: '.btn-fulfill-stock, .btn-resource, .btn-pay, .btn-gb-paid, .btn-preorder-refund',
	to_place: '.btn-release',
	waiting: '.btn-preorder-pay',
	ready_ship: '.btn-ship, .btn-mark-shipped, .btn-dispose, .btn-gb-invoice',
	ready_pickup: '.btn-pickup, .btn-pickup-open, .btn-preorder-pickup, .btn-mark-shipped, .btn-dispose, .btn-gb-invoice',
	disposing: '.btn-dispose',
};

// An extension's card button (gunstore.extensions pendingOrderActions) is the
// section's next action when its `stages` names the row's section.
function pdExtPrimary(action, row) {
	return Array.isArray(action && action.stages) && action.stages.includes(row && row.stage);
}

function pdMatchesFilter(row, filter) {
	if (!filter || filter === 'all') return true;
	if (filter === 'woo') return row.source === 'woo';
	if (filter === 'gunbroker') return row.source === 'gunbroker';
	// A pre-order (ffl_core.preorder) is a counter order too.
	return !row.source || row.source === 'sales_invoice' || row.source === 'preorder';
}

function pdMatchesQuery(row, query) {
	const q = String(query || '').trim().toLowerCase();
	if (!q) return true;
	const hay = [row.customer_name, row.customer, row.sales_invoice, row.sales_order, row.woo_order_id, row.gb_order_id,
		...(row.source === 'preorder' ? (row.items || []).flatMap((i) => (i ? [i.item_name || i.item_code, i.serial] : [])) : []),
		...(row.pending_serials || []).map((p) => p && p.serial),
		...(row.disposed_serials || []).map((p) => (p && p.serial) || p),
		// The DO and the house's web reference are what a distributor quotes on the phone.
		...((row.legs && row.legs.distributor_orders) || row.distributor_orders || [])
			.flatMap((d) => [d && d.name, d && d.web_ref])]
		.filter(Boolean).join(' ').toLowerCase();
	return hay.includes(q);
}

// A pre-order's gun button: 'change' once a gun is put by on every gun line, 'assign' while a gun line
// has none (a gun on the shelf can be put by for it by hand), null with no gun line or once closed.
function pdPreorderGunAction(row) {
	if (!row || row.cancelled || row.handed_over) return null;
	const guns = (row.items || []).filter((i) => i && i.kind === 'serial');
	if (!guns.length) return null;
	return guns.every((i) => i.serial) ? 'change' : 'assign';
}

function pdSections(rows, filter, query) {
	const kept = (rows || []).filter((r) => pdMatchesFilter(r, filter) && pdMatchesQuery(r, query));
	return PD_STAGE_ORDER.map((stage) => ({
		stage,
		// A row whose stage the page does not know (an older server, a channel's
		// own vocabulary) still has to show somewhere: it lands in ready_ship.
		rows: kept.filter((r) => (PD_STAGE_ORDER.includes(r.stage) ? r.stage : 'ready_ship') === stage)
			.sort((a, b) => (b.age_days || 0) - (a.age_days || 0)),
	})).filter((s) => s.rows.length);
}

// Place order: the distributor orders it confirms, in Draft or failed to place (Error). A counter row carries
// them under `legs` (and the server's `releasable` verdict); a web row carries
// them on the row and offers the button only while it sits in To place.
function pdDraftLegs(row) {
	const dos = (row && KIND[row.source] === 'woo') ? row.distributor_orders : ((row && row.legs) || {}).distributor_orders;
	return (dos || []).filter((d) => d && ['Draft', 'Error'].includes(d.status));
}

function pdCanPlace(row) {
	if (!row) return false;
	if (row.source === 'woo') return row.stage === 'to_place' && pdDraftLegs(row).length > 0;
	return !KIND[row.source] && !!(row.legs && row.legs.releasable);
}

if (typeof frappe !== 'undefined') {
frappe.pages['pending-dispositions'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __('Pending Order'),
		single_column: true,
	});
	wrapper.pending_dispositions_app = new PendingDispositionsApp(page);
};

// Reload on every visit — including returning here after saving an edit — so a
// cancelled-and-replaced invoice never lingers as a stale pending row.
frappe.pages['pending-dispositions'].on_page_show = function (wrapper) {
	wrapper.pending_dispositions_app?._load();
};
}


class PendingDispositionsApp {
	constructor(page) {
		this.page = page;
		this.$body = $(`
			<div class="ffl-pending ffl-pending-orders">
				<style>
					/* The doubled class outranks the .ffl-pending rules extension pages leave in the document. */
					.ffl-pending-orders { max-width: 960px; margin: 0 auto; padding: 8px 0 60px; }
					.ffl-pending-orders .pd-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
					.ffl-pending-orders #pd-search { width: 260px; }
					.ffl-pending-orders .pd-failed { margin-top: 16px; }
					.ffl-pending-orders .pd-failed .btn { margin-left: 8px; }
					.ffl-pending-orders .pd-section { margin: 24px 0 8px; font-size: 14px; font-weight: 600; }
					.ffl-pending-orders .pd-section span { margin-left: 4px; font-weight: 400; color: var(--text-muted); }
					.ffl-pending.ffl-pending-orders .card {
						display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 16px; align-items: start;
						background: var(--card-bg); border: 1px solid var(--border-color);
						border-radius: var(--border-radius-md); padding: 14px 16px; margin-bottom: 8px;
					}
					.ffl-pending-orders .who { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: center; font-weight: 600; color: var(--heading-color); }
					.ffl-pending-orders .meta { margin-top: 4px; font-size: 13px; color: var(--text-muted); }
					.ffl-pending-orders .facts { display: flex; flex-wrap: wrap; gap: 2px 16px; }
					.ffl-pending-orders .why { margin-top: 4px; font-size: 13px; color: var(--text-color); }
					.ffl-pending-orders .why .meta { margin: 0; color: inherit; }
					.ffl-pending.ffl-pending-orders .serials { display: flex; flex-wrap: wrap; gap: 2px 12px; margin-top: 4px; font-size: 13px; }
					.ffl-pending-orders .serials > .text-muted { min-width: 38px; }
					.ffl-pending.ffl-pending-orders .pill { position: static; display: inline; margin: 0; padding: 0; background: none; color: var(--text-color); font: inherit; font-weight: 500; }
					.ffl-pending.ffl-pending-orders .serials .pill.disposed { font-weight: 400; }
					.ffl-pending-orders .legs { margin-top: 4px; font-size: 13px; line-height: 1.7; }
					.ffl-pending-orders .legs .btn, .ffl-pending-orders .legs .leg-do + span { margin-left: 8px; }
					.ffl-pending-orders .pd-bad, .ffl-pending-orders .overdue { color: var(--text-on-red); }
					.ffl-pending-orders .pd-warn { color: var(--text-on-orange); }
					.ffl-pending-orders .pd-good { color: var(--text-on-green); }
					/* A fixed width lines the buttons up from card to card. */
					.ffl-pending.ffl-pending-orders .actions { display: flex; flex-flow: row wrap; gap: 6px; width: 230px; }
					.ffl-pending-orders .actions .btn { flex: 1 0 auto; }
					.ffl-pending-orders .actions .btn-primary { flex-basis: 100%; }
					.ffl-pending-orders .assign-units { margin-top: 10px; font-size: 13px; }
					.ffl-pending-orders .assign-unit { display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: center; margin-top: 8px; }
					.ffl-pending-orders .assign-unit .unit-label { flex-basis: 100%; color: var(--text-muted); }
					.ffl-pending-orders .assign-unit .assign-scan { width: 130px; }
					.ffl-pending-orders .assign-unit .assign-pick { width: 190px; }
					.ffl-pending-orders .empty { padding: 48px 0; text-align: center; color: var(--text-muted); }
					.ffl-dispose-summary { line-height: 1.7; margin-bottom: 10px; }
					.modal:has(.ffl-dispose-summary) .btn-danger:disabled { opacity: .5; }
					.ffl-dispose-summary > div + div { margin-top: 8px; }
					.ffl-dispose-summary ul { margin: 0; padding-left: 20px; }
					.ffl-dispose-cr .form-section + .form-section { border-top: 0; padding-top: 0; padding-bottom: 0; }
					.ffl-dispose-cr .form-section + .form-section .section-body { padding-top: 0; margin-top: 0; }
					@media (max-width: 767px) {
						.ffl-pending-orders { padding-inline: 15px; }
						.ffl-pending.ffl-pending-orders .card { grid-template-columns: minmax(0, 1fr); }
						.ffl-pending.ffl-pending-orders .actions, .ffl-pending-orders #pd-search { width: 100%; }
						/* Stacked C&R columns keep Frappe's gutters: City/State/ZIP would sit indented. */
						.ffl-dispose-cr .form-column { padding-inline: 0; }
					}
				</style>
				<div class="pd-toolbar">
					<div class="pd-tabs"></div>
					<input type="text" class="form-control input-sm" id="pd-search" placeholder="${__('Customer, order, serial…')}" aria-label="${__('Search orders')}">
				</div>
				<div id="list"><div class="empty">${__('Loading…')}</div></div>
			</div>
		`).appendTo(this.page.body);
		this.rows = [];
		this.failed = [];
		this.filter = 'all';
		this.query = '';
		const names = { all: __('All'), counter: __('Counter'), woo: __('Web'), gunbroker: __('GunBroker') };
		new frappe.ui.TabButtons({
			label: __('Order source'), value: this.filter,
			options: ['all', 'counter', 'woo', 'gunbroker'].map((f) => ({ label: names[f], value: f })),
			on_change: (f) => { this.filter = f; this._render(this.rows); },
		}).$el.appendTo(this.$body.find('.pd-tabs'));
		// Debounced: every keystroke would otherwise rebuild every card.
		let searchTimer = null;
		this.$body.find('#pd-search').on('input', (e) => {
			this.query = e.currentTarget.value || '';
			clearTimeout(searchTimer);
			searchTimer = setTimeout(() => this._render(this.rows), 150);
		});

		this.page.set_secondary_action(__('Refresh'), () => this._load(), 'refresh');
		// A customer signing (agreements.submit_signature / a paper copy) updates the
		// cards waiting on them; opening the page again reloads everything anyway.
		if (frappe.realtime) {
			frappe.realtime.doctype_subscribe('Customer Agreement');
			frappe.realtime.on('customer_agreement_signed', (msg) => this._onAgreementSigned(msg || {}));
		}
		this._load();
	}

	_onAgreementSigned(msg) {
		(this.rows || []).filter((r) => (KIND[r.source] || 'counter') === 'counter' && r.customer === msg.customer
			&& (r.agreements || []).length).forEach((r) => this._refreshAgreements(r).then(() => {
			frappe.show_alert({ message: __('{0} signed {1}.', [frappe.utils.escape_html(r.customer_name || r.customer),
				pdAgreementNames([{ template: msg.agreement, serial_no: msg.serial_no }])]), indicator: 'green' }, 7);
		}));
	}

	// Re-read one counter order's agreements and redraw just its card.
	_refreshAgreements(row, callOpts = {}) {
		return frappe.call({ method: 'ffl_core.api.manual_order.order_agreements',
			args: { sales_invoice: row.sales_invoice }, ...callOpts }).then((r) => {
			const m = r.message || {};
			row.agreements = m.rows || [];
			row.agreements_missing = row.agreements.filter((a) => !a.signed);
			row.agreement_email = m.email || '';
			this._redrawCard(row);
		});
	}

	_redrawCard(row) {
		if (!row._$card || !row._$card.closest('body').length) return;
		const $tmp = $('<div>');
		const $old = row._$card;
		this._renderCard(row, $tmp);
		$old.replaceWith($tmp.children());
	}

	_resendAgreement(row, a) {
		const d = new frappe.ui.Dialog({
			title: __('Resend link: {0}', [pdAgreementNames([a])]),
			fields: [
				{ fieldtype: 'Data', fieldname: 'email', options: 'Email', label: __('Email'), reqd: 1, default: row.agreement_email || '',
					description: __('The old link stops working.') },
			],
			primary_action_label: __('Send'),
			primary_action: (v) => frappe.call({
				method: 'ffl_core.api.manual_order.resend_order_agreement',
				args: { sales_invoice: row.sales_invoice, template: a.template, serial_no: a.serial_no || null,
					email: (v.email || '').trim() },
				freeze: true, freeze_message: __('Sending…'),
				callback: (r) => {
					if (!r.message) return;
					d.hide();
					frappe.show_alert({ message: __('Signing link sent to {0}.', [frappe.utils.escape_html(r.message.email)]), indicator: 'green' }, 7);
					this._refreshAgreements(row);
				},
			}),
		});
		d.show();
	}

	_load() {
		// A channel whose app this store has not installed has no list to ask for.
		const apps = frappe.boot.versions;
		const lists = [
			[__('counter orders'), 'ffl_core.api.manual_order.list_pending_dispositions'],
			[__('web orders'), 'ffl_woo_sync.woocommerce.fulfillment.list_pending_web_orders'],
			[__('GunBroker orders'), 'ffl_integrations.gunbroker.fulfillment.list_pending_gb_orders'],
			[__('pre-orders'), 'ffl_core.preorder.list_preorders'],
		].filter(([, method]) => !apps || apps[method.split('.')[0]]);
		// null: that list failed. The others still show, and the page names it.
		Promise.all(lists.map(([, method]) => frappe.call({ method })
			.then((r) => (r && r.message) || []).catch(() => null))).then((answers) => {
			this.failed = lists.filter((l, i) => !answers[i]).map(([name]) => name);
			// SI rows carry a date, channel rows a datetime — compare on the date
			// part so same-day rows from the three sources order consistently.
			const day = (r) => String(r.posting_date || '').slice(0, 10);
			const rows = answers.flatMap((a) => a || [])
				.sort((a, b) => day(a).localeCompare(day(b)));
			this.rows = rows;
			this._render(rows);
			this._markBanned(rows);
		});
	}

	// A Banned buyer's order gets a red badge (ffl_core.customer_flags.banned_order_rows):
	// web and GunBroker orders still come in (booked after the goods leave), so staff
	// decide here whether to ship or cancel. Re-renders only when something matched.
	_markBanned(rows) {
		const pick = (k) => rows.map((r) => r[k]).filter(Boolean);
		frappe.call({
			method: 'ffl_core.customer_flags.banned_order_rows',
			args: { woo_orders: pick('woo_online_order'), gb_orders: pick('gunbroker_order'),
				customers: rows.filter((r) => (KIND[r.source] || 'counter') === 'counter').map((r) => r.customer).filter(Boolean) },
		}).then((r) => {
			const hit = r.message || {};
			const woo = new Set(hit.woo || []), gb = new Set(hit.gb || []), cust = new Set(hit.customers || []);
			let any = false;
			rows.forEach((row) => {
				row.banned_customer = woo.has(row.woo_online_order) || gb.has(row.gunbroker_order)
					|| ((KIND[row.source] || 'counter') === 'counter' && cust.has(row.customer));
				any = any || row.banned_customer;
			});
			if (any && this.rows === rows) this._render(rows);
		}).catch(() => { /* the badge is a hint; the queue works without it */ });
	}

	_render(rows) {
		const $list = this.$body.find('#list').empty();
		if (this.failed.length) {
			$(`<div class="pd-failed pd-warn" role="alert">${__('Could not load: {0}.', [this.failed.join(', ')])}
				<button class="btn btn-xs btn-default">${__('Refresh')}</button></div>`)
				.appendTo($list).find('button').on('click', () => this._load());
		}
		const sections = pdSections(rows, this.filter, this.query);
		if (!sections.length) {
			// With a list missing, "none" is not known.
			if (!this.failed.length) {
				$list.append(`<div class="empty">${rows.length ? __('No orders match.') : __('No open orders.')}</div>`);
			}
			return;
		}
		const titles = {
			blocked: __('Needs attention'), to_place: __('To place with distributor'),
			waiting: __('Awaiting arrival'), ready_ship: __('Ready to ship'),
			ready_pickup: __('Ready for pickup'), disposing: __('Shipped, not disposed'),
		};
		sections.forEach((sec) => {
			$list.append(`<h2 class="pd-section">${titles[sec.stage] || sec.stage}<span>${sec.rows.length}</span></h2>`);
			sec.rows.forEach((row) => this._renderCard(row, $list));
		});
	}

	// The next action is the card's one primary button, first in its column.
	_setPrimary($card, $btn) {
		$card.find('.btn').removeClass('btn-primary').addClass('btn-default');
		$btn.removeClass('btn-default').addClass('btn-primary');
		$card.find('.actions').prepend($btn.filter('.actions > *'));
	}

	_markPrimary($card, row) {
		// PD_PRIMARY is in preference order, not DOM order; an extension's button that names this
		// section comes after the core's own, and a disabled button is never the next action.
		const sels = (PD_PRIMARY[row.stage] || '').split(',').map((x) => x.trim()).filter(Boolean)
			.concat('.btn-ext-primary');
		$card.find('.btn').removeClass('btn-primary').addClass('btn-default');
		for (const sel of sels) {
			const $btn = $card.find(sel).filter((i, el) => !el.disabled).first();
			if ($btn.length) return this._setPrimary($card, $btn);
		}
	}

	// The order date; channel rows carry a time as well.
	_day(row) {
		return frappe.datetime.str_to_user(String(row.posting_date || '').slice(0, 10));
	}

	_renderCard(row, $list) {
		if (row.source === 'preorder') return this._renderPreorderCard(row, $list);
		{
			const kind = KIND[row.source] || 'counter';
			const can = this._can(row);
			const esc = frappe.utils.escape_html;
			const isCounter = kind === 'counter';
			const isWeb = kind === 'woo';
			const isGb = kind === 'gunbroker';
			// A direct order (no destination FFL — accessories to the buyer, a
			// counter pickup, or a GunBroker order that is all antiques) has no
			// license to badge or expire.
			const isDirect = (isCounter && !row.destination_ffl) || row.ships_direct === true;
			// A web order with no transfer FFL: accessories to the buyer have none to
			// badge; a gun still waiting on one says so.
			const webNoFfl = isWeb && !row.destination_ffl;
			const webOwesFfl = isWeb && row.ffl_missing === true;
			const needsFfl = !isDirect && (!webNoFfl || webOwesFfl);
			const noFfl = needsFfl && (webOwesFfl || (isGb && !row.destination_ffl));
			const paid = row.paid;
			// A GunBroker order has no invoice until it is paid, so its outstanding
			// reads 0; only money we actually recorded makes it partly paid.
			const partly = !paid && row.grand_total && (row.source === 'gunbroker'
				? row.paid_total > 0.005
				: row.outstanding_amount < row.grand_total - 0.005);
			// Web orders are pre-paid; a counter individual can't ship until paid.
			const blockShipUnpaid = this._blockShipUnpaid(row);
			const awaiting = !isCounter && row.awaiting_serial;
			// A serial came from WooCommerce but was refused: the card says so, or the order stalls unseen.
			const serialErrors = !isCounter ? (row.serial_errors || []) : [];
			const serialTold = isWeb && serialErrors.some((e) => e.error);
			// No address to ship to: it clears through Mark Shipped / Picked Up.
			const noAddress = isDirect && !row.has_ship_address;
			// Ship-to-store goods not received yet: the parcel would go out short
			// (push_shipment refuses the same way).
			const awaitingGoods = !!(row.legs && row.legs.awaiting_goods);
			// In-store pickup: the buyer collects on a 4473 here. Dispose would book a transfer to ourselves, so
			// Pickup opens the counter order instead (`awaiting` can still be true on one of these).
			const isPickup = can.pickup && row.store_pickup === true;
			const pickupInvoice = isPickup ? (row.pickup_invoice || null) : null;
			// A counter pickup says server-side why its ticket cannot open yet
			// (gun not arrived, balance owed); a web pickup has no such key.
			const pickupBlock = isPickup && !pickupInvoice ? (row.pickup_block || '') : '';
			// A model-level unit with no gun yet: Dispose would ship one short.
			const openUnits = can.assignSerial ? pdOpenUnits(row.assign_units) : 0;
			// GunBroker: nothing disposes before Record Payment (the server's
			// _require_ready_to_dispose refuses it, same stage as shipDisabled below).
			// A web pre-order ships whole, once all of it has arrived (the server refuses earlier).
			const awaitingPreorder = !isCounter && !!row.awaiting_preorder;
			// GunBroker's Dispose looks again for a gun its line did not match, so there an error does not stop it.
			const disposeDisabled = row.ffl_expired || blockShipUnpaid || awaiting || openUnits > 0
				|| webOwesFfl || (isWeb && serialErrors.length > 0)
				|| awaitingPreorder || (isGb && row.channel_stage === 'awaiting_payment');
			// No `local` lane: the distributor names the serial, and one typed on WooCommerce would reserve our
			// own gun. A to_store unit that arrived without its serial is the exception.
			const waitLanes = row.awaiting_serial_lanes || [];
			const serialFromDistributor = awaiting && waitLanes.length > 0 && !waitLanes.includes('local');
			const disposeHint = row.ffl_expired ? __('Verify the FFL first.')
				: awaitingPreorder ? __('Pre-order. The goods have not arrived yet.')
				: (serialFromDistributor ? ((row.arrived && waitLanes.includes('to_store'))
					? __('Arrived. Assign the received serial on the WooCommerce order.')
					: __('The serial comes with the distributor order.'))
				: (openUnits ? __('Assign a gun to every unit first.')
				: (isGb && serialErrors.length ? (isPickup ? __('Clear the serial problem, then click Pickup.')
					: __('Clear the serial problem, then dispose.'))
				: (serialTold ? '' : (serialErrors.length ? __('Serial rejected. Correct it on the WooCommerce order.')
					: (awaiting ? __('Awaiting serial from WooCommerce.')
						: (blockShipUnpaid ? (noAddress ? __('Record payment before it is picked up.')
							: __('Record payment before shipping.'))
							: (awaitingGoods ? __('The goods ordered to the store have not arrived yet.') : ''))))))));
			// A direct row never disposes — there is no FFL transfer to book;
			// the server refuses it anyway (fail closed), so don't render it.
			const showDispose = isCounter
				? (row.needs_disposition && !isDirect)
				: ((row.needs_disposition || awaiting) && !isPickup);
			// Ship does not wait for Dispose but shares its gates. A pickup has nowhere to ship to, and a disposed
			// GunBroker order whose invoice did not post waits for Create Invoice.
			const needsGbInvoice = isGb && row.disposed && !row.sales_invoice_posted;
			const canShip = can.ship && row.shipstation_enabled && !row.ship_pushed && !noAddress
				&& !needsGbInvoice && !(isGb && isPickup);
			// GunBroker: nothing ships before Record Payment.
			const shipDisabled = row.ffl_expired || blockShipUnpaid || awaitingGoods || awaitingPreorder
				|| openUnits > 0 || serialErrors.length > 0
				|| (isGb && row.channel_stage === 'awaiting_payment');
			// On the card only when it can be pressed and Ship cannot: a usable Ship carries it in its dialog.
			// The server's own gate (can_mark_shipped) decides, whether ShipStation is on or off.
			const canMarkShipped = this._canMarkShipped(row)
				&& !blockShipUnpaid && !(canShip && !shipDisabled);
			// Red stops the order, orange needs a person; everything else about it is plain text.
			const badge = (label, theme, title) => frappe.ui.badge.html({ label, theme, title });
			const badges = [
				noFfl && badge(__('No FFL yet'), 'red'),
				needsFfl && !noFfl && row.ffl_expired && badge(__('FFL expired / unverified'), 'red'),
				row.banned_customer && badge(__('Banned customer'), 'red', __('This buyer is marked Banned. Decide whether to ship or cancel and refund.')),
				!paid && badge(partly ? __('Partly paid') : __('Unpaid'), 'amber'),
			];
			const dest = row.destination_ffl_name || row.destination_ffl
				|| (row.has_ship_address && (this._cityState(row.ship_to_preview) || __('shipping address')));
			const money = (v) => format_currency(v, row.currency || undefined);
			const facts = [
				isWeb ? `<a href="/app/woo-online-order/${encodeURIComponent(row.woo_online_order)}">${__('Web order #{0}', [esc(row.woo_order_id)])}</a>`
					: isGb ? `<a href="/app/gunbroker-order/${encodeURIComponent(row.gunbroker_order)}">${__('GunBroker #{0}', [esc(row.gb_order_id)])}</a>`
					: `<a href="/app/sales-invoice/${row.sales_invoice}">${row.sales_invoice}</a>`,
				isPickup ? __('In-store pickup')
					: dest ? __('to {0}', [esc(dest)]) + (needsFfl && !noFfl && !row.ffl_expired
						? `, ${row.ffl_checked === false ? __('FFL not checked') : `<span class="pd-good">${__('FFL valid')}</span>`}` : '')
					: !noFfl && __('Counter pickup'),
				isCounter && row.is_business && __('Business (FFL)'),
				`${this._day(row)}, <span class="${row.overdue ? 'overdue' : ''}">${row.age_days ? ffl.count(row.age_days, 'day', 'days') : __('today')}</span>`,
				(can.wcStatusBadge && row.woo_status) && __('WooCommerce: {0}', [esc(row.woo_status)]),
				(can.gbStatusBadge && row.gb_status_label && row.gb_status_label !== row.blocked_reason)
					&& __('GunBroker: {0}', [esc(row.gb_status_label)]),
				(can.progressBadges && row.disposed) && __('Disposed'),
				(can.progressBadges && row.ship_pushed) && (row.shipstation_order_id
					? __('ShipStation #{0}', [esc(row.shipstation_order_id)]) : __('Shipped')),
				row.outstanding_amount > 0 ? __('Owes {0}', [format_currency(row.outstanding_amount)]) : paid && !isWeb && __('Paid'),
				!isCounter && __('Total {0}', [money(row.order_total)]),
				!isCounter && row.shipping_total > 0 && __('Shipping {0}', [money(row.shipping_total)]),
			].filter(Boolean).map((x) => `<span>${x}</span>`).join('');
			// Serials still to dispose; once they are all out, the disposed ones, so the card still names its guns.
			const pendingSerials = row.pending_serials || [];
			const serials = pendingSerials.length
				? pendingSerials.map((s) => `<span class="pill">${esc(s.serial)}</span>`).join('')
				: (row.disposed_serials || []).map((s) => `<span class="pill disposed">${esc((s && s.serial) || s)}</span>`).join('');
			// Each agreement the gun waits for. Unsigned never blocks the card: Dispose may override it.
			const agreementRows = isCounter ? (row.agreements || []) : [];
			const agreementLabels = {
				signed: () => __('signed'), missing: () => __('not signed'), expired: () => __('signature expired'),
				link_expired: () => __('link expired'),
				sent: (a) => __('sent, link open until {0}', [frappe.datetime.str_to_user(String(a.token_expires).slice(0, 10))]),
			};
			const legLines = agreementRows.map((a, i) => {
				const kind = pdAgreementKind(a);
				return `${pdAgreementNames([a])}: <span class="${['signed', 'sent'].includes(kind) ? '' : 'pd-warn'}">${agreementLabels[kind](a)}</span>`
					+ (a.signed ? '' : `<button class="btn btn-xs btn-default btn-resend-agreement" data-i="${i}">${__('Resend link')}</button>`);
			});
			const serialErrorLines = serialErrors.map((e) => `<div class="pd-bad">${esc(e.error)}</div>`).join('');
			// The distributor orders behind the card, each with the reference to quote on the phone.
			const legs = (isCounter && row.legs) ? row.legs : null;
			const doLegs = legs ? (legs.distributor_orders || []) : (isWeb ? (row.distributor_orders || []) : []);
			const local = (legs && doLegs.length) ? [
				legs.local.pending_serials > 0 && __('{0} to dispose', [ffl.count(legs.local.pending_serials, 'gun', 'guns')]),
				legs.local.undelivered > 0 && __('{0} to ship', [ffl.count(legs.local.undelivered, 'line', 'lines')]),
			].filter(Boolean) : [];
			if (local.length) legLines.push(__('From our stock: {0}', [local.join(', ')]));
			doLegs.forEach((d) => {
				// A ship-to-store order is done when it has arrived here, not when the distributor ships it.
				const toStore = d.order_type === 'Procure To Store';
				const state = !toStore ? __(d.status)
					: (d.receive_status === 'Received' ? __('arrived')
						: (d.receive_status === 'Partial' ? __('partly arrived') : __(d.status)));
				const tone = { Error: 'pd-bad', Hold: 'pd-warn' }[state === __(d.status) ? d.status : ''] || 'text-muted';
				legLines.push(`<a class="pill leg-do" href="/app/distributor-order/${encodeURIComponent(d.name)}">${esc(d.distributor)} ${esc(d.name)}</a> <span class="${tone}">${
					[toStore && __('to store'), esc(state), d.web_ref && __('ref {0}', [esc(d.web_ref)])].filter(Boolean).join(', ')}</span>`);
			});
			// Lines the distributor cancelled, sent short or has held too long: a person must act.
			const subs = legs ? (legs.substitutable || []) : [];
			const trouble = (row.legs && row.legs.trouble) || [];   // a web row has these too
			const say = {
				killed: (a) => __('{0} cancelled {1} ({2})', a), short: (a) => __('{0} sent too few of {1} ({2})', a),
				hold: (a) => __('{0} is holding the order: {1} ({2})', a), error: (a) => __('{0} did not take the order: {1} ({2})', a),
			};
			const troubleLines = trouble.map((t) => `<div class="pd-bad">${(say[t.kind] || say.error)(
				[t.distributor, t.detail || '', t.do_name].map((v) => esc(v)))}</div>`).join('');
			subs.filter((s) => trouble.some((t) => t.do_name === s.do_name)).forEach((s) => {
				legLines.push(`${esc(s.item_name || s.item_code)}`
					+ `<button class="btn btn-xs btn-default btn-resource" data-row="${esc(s.row_name)}">${__('Re-source')}</button>`
					+ `<button class="btn btn-xs btn-default btn-cancel-line" data-row="${esc(s.row_name)}">${__('Cancel line')}</button>`);
			});
			// Offered only when the shelf can cover a waiting line.
			const servable = this._servableFromStock(subs);
			const canRelease = pdCanPlace(row);
			const extActions = this._extActions(row);
			const $card = $(`
				<div class="card">
					<div>
						<div class="who">${esc(row.customer_name || row.customer)} ${badges.filter(Boolean).join(' ')}</div>
						<div class="why">
							${troubleLines}${serialErrorLines}
							${disposeHint ? `<div class="meta">${disposeHint}</div>` : ''}
							${!disposeHint && !trouble.length && row.blocked_reason && !serialErrors.some((e) => e.error === row.blocked_reason) ? `<div class="meta">${esc(row.blocked_reason)}</div>` : ''}
							${!disposeHint && !row.blocked_reason && pickupBlock ? `<div class="meta">${esc(pickupBlock)}</div>` : ''}
							${needsGbInvoice ? `<div class="meta">${isPickup ? __('Picked up, but the invoice did not post. Create it.')
								: __('Disposed, but the invoice did not post. Create it, then ship from here so the tracking reaches GunBroker.')}</div>` : ''}
							${row.sync_error ? `<div class="pd-warn">${__('Not updated from GunBroker ({0}). It may be out of date.', [ffl.count(row.sync_fail_count || 1, 'failed try', 'failed tries')])}</div>` : ''}
						</div>
						<div class="meta facts">${facts}</div>
						${row.note ? `<div class="serials"><span class="text-muted">${__('Note')}</span><span>${esc(row.note)}</span></div>` : ''}
						${serials ? `<div class="serials"><span class="text-muted">${__('Serial')}</span>${serials}</div>` : ''}
						${this._assignUnitsHtml(row)}
						${legLines.length ? `<div class="legs">${legLines.map((x) => `<div>${x}</div>`).join('')}</div>` : ''}
					</div>
					<div class="actions">
						${canRelease ? `<button class="btn btn-primary btn-sm btn-release">${__('Place order')}</button>` : ''}
						${extActions.map((a, i) => `<button class="btn btn-default btn-sm btn-ext-action ${pdExtPrimary(a, row) ? 'btn-ext-primary' : ''}" data-ext="${i}">${esc(a.label || a.id)}</button>`).join('')}
						${servable.length ? `<button class="btn btn-default btn-sm btn-fulfill-stock">${__('Fulfill from local stock ({0})', [servable.length])}</button>` : ''}
						${(can.recordPayment && !paid) ? `<button class="btn btn-default btn-sm btn-pay">${__('Record Payment')}</button>` : ''}
						${can.markPaymentReceived && row.channel_stage === 'awaiting_payment' ? `<button class="btn btn-primary btn-sm btn-gb-paid">${__('Record Payment')}</button>` : ''}
						${showDispose ? `<button class="btn btn-primary btn-sm btn-dispose" ${disposeDisabled ? 'disabled' : ''}>${__('Dispose')}</button>` : ''}
						${isPickup && !pickupInvoice && !(isGb && row.disposed) ? `<button class="btn btn-primary btn-sm btn-pickup" ${pickupBlock ? 'disabled' : ''}>${__('Pickup')}</button>` : ''}
						${pickupInvoice ? `<a class="btn btn-default btn-sm btn-pickup-open" href="/app/pos-invoice/${encodeURIComponent(pickupInvoice)}">${__('Open counter order')}</a>` : ''}
						${needsGbInvoice ? `<button class="btn btn-primary btn-sm btn-gb-invoice">${__('Create Invoice')}</button>` : ''}
						${(isGb && row.disposed && !needsGbInvoice) ? `<button class="btn btn-default btn-sm btn-gb-tracking">${__('Enter tracking')}</button>` : ''}
						${canShip ? `<button class="btn ${row.disposed ? 'btn-primary' : 'btn-default'} btn-sm btn-ship" ${shipDisabled ? 'disabled' : ''}>${__('Ship')}</button>` : ''}
						${canMarkShipped ? `<button class="btn btn-default btn-sm btn-mark-shipped">${noAddress ? __('Mark Picked Up') : __('Mark Shipped (no ShipStation)')}</button>` : ''}
						${(can.edit && !row.has_disposition && !row.ship_pushed) ? `<button class="btn btn-default btn-sm btn-edit-order">${__('Edit')}</button>` : ''}
						${can.cancel ? `<button class="btn btn-default btn-sm btn-cancel-order">${__('Cancel Order')}</button>` : ''}
					</div>
				</div>`).appendTo($list);
			row._$card = $card;
			$card.find('.btn-resend-agreement').on('click', (e) => this._resendAgreement(row,
				agreementRows[$(e.currentTarget).data('i')]));
			$card.find('.btn-release').on('click', () => this._releaseLegs(row));
			$card.find('.btn-ext-action').on('click', (e) => this._runExtAction(
				extActions[$(e.currentTarget).data('ext')], row));
			$card.find('.btn-dispose').on('click', () => this._startDispose(row));
			$card.find('.btn-pickup').on('click', () => this._pickup(row));
			$card.find('.btn-ship').on('click', () => this._confirmShip(row));
			$card.find('.btn-mark-shipped').on('click', () => this._markShippedManually(row));
			$card.find('.btn-pay').on('click', () => this._recordPayment(row));
			$card.find('.btn-gb-paid').on('click', () => this._recordPayment(row));
			$card.find('.btn-gb-invoice').on('click', () => this._createGbInvoice(row));
			$card.find('.btn-gb-tracking').on('click', () => this._enterGbTracking(row));
			$card.find('.btn-edit-order').on('click', () => frappe.set_route('create-order', 'edit', row.sales_invoice));
			$card.find('.btn-cancel-order').on('click', () => this._confirmCancel(row));
			// Model-level units (GunBroker, uniform-price web): delegated, because there is one
			// control set per unit and the card may carry several.
			$card.on('click', '.btn-assign-confirm', (e) => this._assignUnit(row,
				$(e.currentTarget).closest('.assign-unit').data('row'), $(e.currentTarget).data('serial')));
			$card.on('click', '.btn-assign-all', () => this._confirmAllSuggested(row));
			$card.on('click', '.btn-unassign', (e) => this._assignUnit(row,
				$(e.currentTarget).closest('.assign-unit').data('row'), ''));
			// A scanner types the serial and presses Enter.
			$card.on('keydown', '.assign-scan', (e) => {
				if (e.key !== 'Enter') return;
				e.preventDefault();
				const serial = String($(e.currentTarget).val() || '').trim();
				if (serial) this._assignUnit(row, $(e.currentTarget).closest('.assign-unit').data('row'), serial);
			});
			$card.on('change', '.assign-pick', (e) => {
				const serial = String($(e.currentTarget).val() || '').trim();
				if (serial) this._assignUnit(row, $(e.currentTarget).closest('.assign-unit').data('row'), serial);
			});
			$card.on('click', '.btn-unit-refunded', (e) => this._markUnitRefunded(row,
				$(e.currentTarget).closest('.assign-unit').data('row'), 1));
			$card.on('click', '.btn-unit-unrefund', (e) => this._markUnitRefunded(row,
				$(e.currentTarget).closest('.assign-unit').data('row'), 0));
			$card.find('.btn-fulfill-stock').on('click', () => this._pickFromStock(row, servable));
			$card.find('.btn-resource').on('click', (e) => {
				const sub = subs.find((s) => s.row_name === $(e.currentTarget).data('row'));
				if (sub) this._resourceLine(row, sub, trouble.find((t) => t.do_name === sub.do_name));
			});
			$card.find('.btn-cancel-line').on('click', (e) => {
				const sub = subs.find((s) => s.row_name === $(e.currentTarget).data('row'));
				if (sub) this._cancelLine(row, sub, trouble.find((t) => t.do_name === sub.do_name));
			});
			this._markPrimary($card, row);
			// Until every unit has its gun, Confirm is the next step.
			const $confirm = $card.find('.btn-assign-all, .btn-assign-confirm').first();
			if ($confirm.length && !$card.find('.btn-primary').length) this._setPrimary($card, $confirm);
		}
	}

	// ---- Model-level units (GunBroker, uniform-price web) --------------------------
	// One row per unit sold: the suggested gun, a scan field and a pick list. Nothing is held until
	// the server has it.
	_assignUnitsHtml(row) {
		const units = row.assign_units || [];
		const can = this._can(row);
		if (!can.assignSerial || !units.length) return '';
		const esc = frappe.utils.escape_html;
		const candidates = row.assign_candidates || {};
		const lines = units.map((u) => {
			const key = esc(u.row);
			if (u.refunded) {
				return `<div class="assign-unit" data-row="${key}">
					<span class="unit-label">${esc(u.unit_label)}</span>
					<span>${__('Refunded on GunBroker')}</span>
					<button class="btn btn-xs btn-default btn-unit-unrefund">${__('Undo')}</button>
				</div>`;
			}
			const unsynced = u.unsynced ? ` <span class="text-muted">${__('Not on WooCommerce yet')}</span>` : '';
			const state = u.serial
				? `<b>${esc(u.serial)}</b>${unsynced} <button class="btn btn-xs btn-default btn-unassign">${__('Unassign')}</button>`
				: (u.suggested
					? `<span>${esc(u.suggested_label || u.suggested)}</span> <button class="btn btn-xs btn-default btn-assign-confirm" data-serial="${esc(u.suggested)}">${__('Confirm')}</button>`
					: `<span class="text-muted">${__('No free gun to suggest')}</span>`);
			const options = (candidates[u.item_code] || []).map((c) =>
				`<option value="${esc(c.serial)}">${esc(c.label || c.serial)}</option>`).join('');
			return `<div class="assign-unit" data-row="${key}">
				<span class="unit-label">${esc(u.unit_label)}</span> ${state}
				<input type="text" class="form-control input-xs assign-scan" placeholder="${__('Scan serial')}" aria-label="${__('Scan serial')}">
				<select class="form-control input-xs assign-pick" aria-label="${__('Pick another gun')}"><option value="">${__('Pick another gun…')}</option>${options}</select>
				${can.unitRefund ? `<button class="btn btn-xs btn-default btn-unit-refunded">${__('Refunded on GunBroker')}</button>` : ''}
				${u.error ? `<div class="pd-bad" style="flex-basis:100%">${esc(u.error)}</div>` : ''}
			</div>`;
		}).join('');
		const all = pdSuggestedUnits(units).length > 1
			? `<button class="btn btn-xs btn-default btn-assign-all">${__('Confirm all suggested ({0})', [pdSuggestedUnits(units).length])}</button>` : '';
		return `<div class="assign-units">${all}${lines}</div>`;
	}

	// Name `serial` for one unit; '' unassigns it. The queue is reloaded either way:
	// the server's answer (and the suggestions on every other card) is the truth.
	_assignUnit(row, unitRow, serial, then) {
		const kind = KIND[row.source];
		frappe.call({
			method: ASSIGN_METHOD[kind],
			args: { [DISPOSE_ARG[kind]]: row[DISPOSE_ARG[kind]], row_name: unitRow, serial_no: serial || '' },
			freeze: true, freeze_message: __('Assigning…'),
			callback: (r) => {
				if (!r.message?.ok) return;
				if (then) return then();
				frappe.show_alert({
					message: serial ? __('{0} assigned.', [serial]) : __('Unassigned.'),
					indicator: 'green',
				}, 4);
				this._load();
			},
			error: () => this._load(),
		});
	}

	// One press for the common case: every unit takes the gun suggested for it.
	// Sequential on purpose (each call locks the order and the model), stopping at
	// the first refusal.
	_confirmAllSuggested(row) {
		const todo = pdSuggestedUnits(row.assign_units);
		const next = () => {
			const u = todo.shift();
			if (!u) { this._load(); return; }
			this._assignUnit(row, u.row, u.suggested, next);
		};
		next();
	}

	// Oversold: the buyer was refunded on GunBroker for a unit that cannot be filled.
	// One confirmation; the unit then needs no gun and is left off the invoice.
	_markUnitRefunded(row, unitRow, refunded) {
		const go = () => frappe.call({
			method: 'ffl_integrations.gunbroker.fulfillment.mark_gb_unit_refunded',
			args: { gunbroker_order: row.gunbroker_order, row_name: unitRow, refunded },
			freeze: true, freeze_message: __('Saving…'),
			callback: (r) => { if (r.message?.ok) this._load(); },
			error: () => this._load(),
		});
		if (!refunded) return go();
		const unit = (row.assign_units || []).find((u) => u.row === unitRow) || {};
		frappe.confirm(__('Has the buyer been refunded on GunBroker for {0}? It is then left off the invoice and the bound book.',
			[`<b>${frappe.utils.escape_html(unit.unit_label || '')}</b>`]), go);
	}

	// Distributors cancel by phone only: every action here changes this store alone, and says so.
	_distributorWarning(sub, troubleLeg, action) {
		const esc = frappe.utils.escape_html;
		const ref = troubleLeg && troubleLeg.web_ref ? `, ${__('ref {0}', [esc(troubleLeg.web_ref)])}` : '';
		return __('{0} does not cancel the order at {1}. Call them: {2}. If it still ships, it becomes store stock.',
			[action, esc(sub.distributor), `<b>${esc(sub.do_name)}${ref}</b>`]);
	}

	_resourceLine(row, sub, troubleLeg) {
		frappe.call({
			method: 'frappe.client.get_list',
			args: { doctype: 'Distributor', filters: { enabled: 1, stocking_enabled: 1 }, fields: ['name'] },
			callback: (r) => {
				const houses = (r.message || []).map((d) => d.name).filter((n) => n !== sub.distributor);
				if (!houses.length) { frappe.msgprint(__('No other distributor ships to the store.')); return; }
				const d = new frappe.ui.Dialog({
					title: __('Order {0} from another distributor', [frappe.utils.escape_html(sub.item_name || sub.item_code)]),
					fields: [
						{ fieldtype: 'Select', fieldname: 'house', label: __('Order from'), options: houses.join('\n'), reqd: 1, default: houses[0] },
						{ fieldtype: 'HTML', fieldname: 'warn', options: `<p>${this._distributorWarning(sub, troubleLeg, __('Re-source'))}</p>` },
					],
					primary_action_label: __('Create draft order'),
					primary_action: () => {
						const house = d.get_value('house');
						d.hide();
						frappe.call({
							method: 'ffl_core.api.manual_order.resource_line',
							args: { sales_invoice: row.sales_invoice, row_name: sub.row_name, distributor: house },
							freeze: true,
							callback: (res) => {
								frappe.show_alert({ message: __('Draft order {0} created. Place it from this page.', [(res.message || {}).do_name || '']), indicator: 'green' }, 8);
								this._load();
							},
						});
					},
				});
				d.show();
			},
		});
	}

	// Cancelling a line is the existing Edit flow (cancel + rebuild without the
	// line); the warning is what the user asked for, the edit page does the rest.
	_cancelLine(row, sub, troubleLeg) {
		frappe.confirm(`${this._distributorWarning(sub, troubleLeg, __('Cancel line'))}<br><br>${
			__('Open Edit to remove {0}?', [frappe.utils.escape_html(sub.item_name || sub.item_code)])}`,
			() => frappe.set_route('create-order', 'edit', row.sales_invoice));
	}

	// Ship-to-store lines the shelf can cover right now. The server counts
	// `available` the way fulfill_from_stock re-checks it: unheld serials for a
	// gun (one serial serves the hold), on-hand units for an accessory.
	_servableFromStock(subs) {
		return (subs || []).filter((s) => (s.available || 0) >= (s.is_firearm ? 1 : s.qty));
	}

	// The collapsed list: which waiting product to serve from the shelf, with the
	// units free behind each one. One line skips straight to it.
	_pickFromStock(row, servable) {
		const label = (s) => __('{0}: need {1}, {2} in local stock',
			[s.item_name || s.item_code, s.qty, s.available]);
		if (!servable.length) return;
		if (servable.length === 1) { this._fulfillFromStock(row, servable[0]); return; }
		const d = new frappe.ui.Dialog({
			title: __('Fulfill from local stock'),
			fields: [
				{ fieldtype: 'Select', fieldname: 'line', label: __('Product'), reqd: 1,
					options: servable.map((s) => ({ label: label(s), value: s.row_name })),
					default: servable[0].row_name },
				{ fieldtype: 'HTML', fieldname: 'note', options: `<p class="text-muted">${
					__('The distributor order stays placed. Its parcel becomes store stock.')}</p>` },
			],
			primary_action_label: __('Fulfill from local stock'),
			primary_action: () => {
				const sub = servable.find((s) => s.row_name === d.get_value('line'));
				d.hide();
				if (sub) this._fulfillFromStock(row, sub, true);
			},
		});
		d.show();
	}

	// Serve an unarrived ship-to-store line from the shelf. A gun needs the
	// serial picked from the unheld in-stock list (the server re-checks it); an
	// accessory just confirms — unless the picker dialog already did.
	_fulfillFromStock(row, sub, confirmed) {
		const esc = frappe.utils.escape_html;
		const go = (serial) => frappe.call({
			method: 'ffl_core.api.manual_order.fulfill_from_stock',
			args: { sales_invoice: row.sales_invoice, row_name: sub.row_name, serial_no: serial || null },
			freeze: true,
			callback: () => {
				frappe.show_alert({ message: __('Fulfilled from local stock.'), indicator: 'green' }, 6);
				this._load();
			},
		});
		const stays = __('{0} {1} stays placed. Its parcel becomes store stock.', [esc(sub.distributor), esc(sub.do_name)]);
		if (!sub.is_firearm) {
			if (confirmed) { go(null); return; }
			frappe.confirm(__('Use {0} × {1} from local stock? {2}', [sub.qty, esc(sub.item_name || sub.item_code), stays]),
				() => go(null));
			return;
		}
		frappe.call({
			method: 'ffl_core.firearm.available_serials_for_items',
			// customer: a gun held for this buyer's CRM deal can serve their own order.
			args: { item_codes: JSON.stringify([sub.item_code]), customer: row.customer || undefined },
			callback: (r) => {
				const list = (r.message || {})[sub.item_code] || [];
				if (!list.length) {
					frappe.msgprint(__('No free {0} in stock.', [esc(sub.item_name || sub.item_code)]));
					return;
				}
				const d = new frappe.ui.Dialog({
					title: __('Fulfill {0} from local stock', [esc(sub.item_name || sub.item_code)]),
					fields: [
						{ fieldtype: 'Select', fieldname: 'serial', label: __('Serial'), options: list.join('\n'), reqd: 1, default: list[0] },
						{ fieldtype: 'HTML', fieldname: 'note', options: `<p class="text-muted">${stays}</p>` },
					],
					primary_action_label: __('Hold this serial'),
					primary_action: () => { const s = d.get_value('serial'); d.hide(); go(s); },
				});
				d.show();
			},
		});
	}

	// Card buttons the switched-on extensions registered (pendingOrderActions).
	// The extension decides which rows a button is for; the core decides where
	// it renders and reloads the queue when the extension asks.
	_extActions(row) {
		const reg = window.gunstore && window.gunstore.extensions;
		if (!reg || !reg.actions) return [];
		return reg.actions('pendingOrderActions', frappe.boot)
			.filter((a) => reg.applies(a, { row: Object.assign({}, row) }));
	}

	_runExtAction(action, row) {
		const reg = window.gunstore.extensions;
		const fail = (e) => (reg.reportFailure ? reg.reportFailure(action, e) : console.error(e));
		try {
			Promise.resolve(action.onClick({ row: Object.assign({}, row), reload: () => this._load() })).catch(fail);
		} catch (e) {
			fail(e);
		}
	}

	// A pre-order (ffl_core.preorder): its money is taken, taken off at pickup and paid back at the
	// register, so each action opens a draft ticket there.
	_renderPreorderCard(row, $list) {
		const esc = frappe.utils.escape_html;
		const open = !row.cancelled && !row.handed_over;
		const badge = open && !row.paid
			? frappe.ui.badge.html({ label: row.held > 0.005 ? __('Partly paid') : __('Unpaid'), theme: 'amber' }) : '';
		const items = (row.items || []).map((i) =>
			`<span class="pill">${esc(String(i.qty))} × ${esc(i.item_name || i.item_code)}${i.serial ? `, ${__('serial {0}', [esc(i.serial)])}` : ''}</span>`).join('');
		const drafts = row.drafts || {};
		const refunds = drafts.refunds || [];
		// A gun line takes a free gun of the same model by hand: a first one, or another for the one put by.
		const gunAction = pdPreorderGunAction(row);
		const openAt = (inv, label) => `<button class="btn btn-default btn-sm btn-preorder-open" data-inv="${esc(inv)}">${label}</button>`;
		let actions;
		if (!open) {
			actions = refunds.length ? openAt(refunds[0], __('Open refund at register'))
				: `<button class="btn btn-default btn-sm btn-preorder-refund">${__('Refund')}</button>`;
		} else {
			actions = (drafts.payment ? openAt(drafts.payment, __('Open payment at register'))
				: drafts.pickup ? openAt(drafts.pickup, __('Open pickup at register'))
				: row.ready ? `<button class="btn btn-default btn-sm btn-preorder-pickup">${__('Open pickup')}</button>`
				: (row.paid ? '' : `<button class="btn btn-default btn-sm btn-preorder-pay">${__('Take payment')}</button>`))
				+ (gunAction && !drafts.pickup ? `<button class="btn btn-default btn-sm btn-preorder-gun">${
					gunAction === 'change' ? __('Change gun') : __('Assign gun')}</button>` : '')
				+ `<button class="btn btn-default btn-sm btn-preorder-cancel">${__('Cancel & refund')}</button>`;
		}
		const $card = $(`
			<div class="card">
				<div>
					<div class="who">${esc(row.customer_name || row.customer)} ${badge}</div>
					<div class="why">${row.blocked_reason ? `<div class="meta">${esc(row.blocked_reason)}</div>` : ''}</div>
					<div class="meta facts">
						<a href="/app/sales-order/${encodeURIComponent(row.sales_order)}">${esc(row.sales_order)}</a>
						<span>${row.handed_over ? __('Pre-order, picked up') : __('Pre-order')}</span>
						<span>${this._day(row)}, ${row.age_days ? ffl.count(row.age_days, 'day', 'days') : __('today')}</span>
						${row.eta && !row.ready ? `<span>${__('Expected {0}', [frappe.datetime.str_to_user(row.eta)])}</span>` : ''}
						<span>${__('Paid {0} of {1}', [format_currency(row.held || 0), format_currency(row.grand_total || 0)])}</span>
					</div>
					<div class="serials">${items}</div>
				</div>
				<div class="actions">${actions}</div>
			</div>`).appendTo($list);
		row._$card = $card;
		$card.find('.btn-preorder-pay').on('click', () => this._preorderPay(row));
		$card.find('.btn-preorder-open').on('click', (e) => this._toRegister($(e.currentTarget).data('inv')));
		$card.find('.btn-preorder-pickup').on('click', () => this._preorderPickup(row));
		$card.find('.btn-preorder-gun').on('click', () => this._preorderGun(row));
		$card.find('.btn-preorder-cancel').on('click', () => this._preorderCancel(row));
		$card.find('.btn-preorder-refund').on('click', () => this._preorderRefund(row));
		this._markPrimary($card, row);
		// An open ticket is the next step wherever the card sits.
		if (drafts.payment || drafts.pickup || refunds.length) {
			this._setPrimary($card, $card.find('.btn-preorder-open').first());
		}
	}

	_preorderPickup(row) {
		frappe.call({ method: 'ffl_core.preorder.open_pickup', args: { sales_order: row.sales_order }, freeze: true })
			.then((r) => r && r.message && this._toRegister(r.message.pos_invoice));
	}

	// One Select per gun line: the gun put by, or another free one of the same model.
	_preorderGun(row) {
		frappe.call({ method: 'ffl_core.preorder.serial_choices', args: { sales_order: row.sales_order } }).then((r) => {
			const lines = (r && r.message && r.message.lines) || [];
			if (!lines.some((l) => (l.choices || []).length)) {
				frappe.msgprint(__('No gun of this model is free in stock.'));
				return;
			}
			const fields = lines.map((l, i) => ({
				fieldname: `line_${i}`, fieldtype: 'Select', label: l.item_name || l.item_code,
				options: [''].concat(l.choices || []).join('\n'), default: l.serial || '',
			}));
			const d = new frappe.ui.Dialog({
				title: __('Gun for {0}', [row.sales_order]),
				fields,
				primary_action_label: __('Save'),
				primary_action: (v) => {
					const changes = lines.map((l, i) => ({ row: l.row, serial: v[`line_${i}`] }))
						.filter((c, i) => c.serial && c.serial !== lines[i].serial);
					const next = () => {
						const c = changes.shift();
						if (!c) { d.hide(); this._load(); return; }
						frappe.call({ method: 'ffl_core.preorder.assign_serial', freeze: true,
							args: { sales_order: row.sales_order, row: c.row, serial: c.serial } }).then(next);
					};
					next();
				},
			});
			d.show();
		});
	}

	_toRegister(posInvoice) {
		frappe.route_options = { ffl_pos_invoice: posInvoice };
		frappe.set_route('point-of-sale');
	}

	// One dialog: the amount the customer pays now, or the whole balance in one press.
	_preorderPay(row) {
		const open = (amount) => frappe.call({
			method: 'ffl_core.preorder.open_payment',
			args: { sales_order: row.sales_order, amount },
			freeze: true,
		}).then((r) => {
			d.hide();
			const m = r && r.message;
			if (!m) return;
			// A payment already open at another amount: say so, then open that one.
			if (m.notice) frappe.show_alert({ message: m.notice, indicator: 'orange' }, 10);
			this._toRegister(m.pos_invoice);
		});
		const d = new frappe.ui.Dialog({
			title: __('Take payment: {0}', [row.sales_order]),
			fields: [{ fieldname: 'amount', fieldtype: 'Currency', label: __('Amount'), reqd: 1 }],
			primary_action_label: __('Take payment'),
			primary_action: (v) => open(v.amount),
			secondary_action_label: __('Pay in full ({0})', [format_currency(row.outstanding_amount)]),
			secondary_action: () => open(row.outstanding_amount),
		});
		d.show();
	}

	_preorderCancel(row) {
		const d = new frappe.ui.Dialog({
			title: __('Cancel & refund: {0}', [row.sales_order]),
			fields: [{ fieldname: 'reason', fieldtype: 'Small Text', label: __('Reason'), reqd: 1 }],
			primary_action_label: row.held > 0.005
				? __('Cancel and refund {0}', [format_currency(row.held)]) : __('Cancel pre-order'),
			primary_action: (v) => frappe.call({
				method: 'ffl_core.preorder.cancel_preorder',
				args: { sales_order: row.sales_order, reason: v.reason },
				freeze: true,
			}).then((r) => {
				d.hide();
				const refunds = (r && r.message && r.message.refunds) || [];
				if (refunds.length) this._toRegister(refunds[0].pos_invoice);
				else this._load();
			}),
		});
		d.get_primary_btn().removeClass('btn-primary').addClass('btn-danger');
		d.show();
	}

	_preorderRefund(row) {
		frappe.call({ method: 'ffl_core.preorder.refund_preorder', args: { sales_order: row.sales_order }, freeze: true })
			.then((r) => {
				const refunds = (r && r.message && r.message.refunds) || [];
				if (refunds.length) this._toRegister(refunds[0].pos_invoice);
				else this._load();
			});
	}

	// What this row's source may DO (CAPABILITIES keyed off row.source), in
	// one place so the card and the dialogs read the same table.
	_can(row) {
		return CAPABILITIES[KIND[row.source] || 'counter'];
	}

	// The server's pre-ship payment rule (manual_order.ship_payment_block) as the
	// page sees it: a counter individual's order ships once it is paid. Both ship
	// actions ask it — push_shipment and mark_shipped_manually are both refused by
	// that rule, so neither surface may offer a live button without it. The rule
	// does not exempt a counter pickup: Mark Picked Up clears through the same
	// gate, so an unpaid individual pickup is paid before it is handed over.
	_blockShipUnpaid(row) {
		const kind = KIND[row.source] || 'counter';
		return kind === 'counter' && !row.is_business && !row.paid;
	}

	// THE Mark Shipped gate, shared by the card's button and the Ship
	// dialog's secondary action so the two entry points can't drift from
	// each other or from the server (row.can_mark_shipped IS
	// mark_shipped_block). Payment stays out of it: the dialog renders the
	// action disabled for an unpaid order, and the card (which has the hint
	// under it) leaves the button out — see _render.
	_canMarkShipped(row) {
		return this._can(row).markShipped && !row.ship_pushed
			&& row.can_mark_shipped === true;
	}

	// "City, ST" label shared by the card's "to" line and the Ship dialog —
	// one expression, so the two can't render the same destination two ways.
	_cityState(p) {
		return [(p || {}).city, (p || {}).state].filter(Boolean).join(', ');
	}

	// License number and expiry, for the Dispose and Ship dialogs.
	_fflLine(row) {
		const exp = row.ffl_expiry_date ? frappe.datetime.str_to_user(row.ffl_expiry_date) : __('unknown');
		return `${__('FFL {0}', [frappe.utils.escape_html(row.destination_ffl || '')])}, <span class="${
			row.ffl_expired ? 'text-danger' : ''}">${__('expires {0}', [exp])}</span>`;
	}

	_releaseLegs(row) {
		const orders = pdDraftLegs(row).map((d) => `${d.distributor} ${d.name}`).join(', ');
		const owed = flt(row.outstanding_amount) > 0
			? ' ' + __('The customer still owes {0}, collected at pickup.', [format_currency(row.outstanding_amount)]) : '';
		frappe.confirm(__('Place {0} now?', [`<b>${frappe.utils.escape_html(orders)}</b>`]) + owed,
			() => this._doReleaseLegs(row));
	}

	_doReleaseLegs(row) {
		frappe.call({
			method: 'ffl_core.api.manual_order.release_order_legs',
			args: row.source === 'woo' ? { woo_online_order: row.woo_online_order } : { sales_invoice: row.sales_invoice },
			freeze: true, freeze_message: __('Placing…'),
			callback: (r) => {
				const m = r.message || {};
				if ((m.released || []).length) {
					frappe.show_alert({ message: __('{0} on the way to the distributor.', [ffl.count(m.released.length, 'order', 'orders')]), indicator: 'green' }, 6);
				}
				if ((m.failed || []).length) {
					frappe.msgprint({
						title: __('Some distributor orders were not placed'), indicator: 'orange',
						message: m.failed.map((f) => `${frappe.utils.escape_html(f.name)}: ${frappe.utils.escape_html(f.error)}`).join('<br>')
							+ `<p>${__('Fix the cause, then place again.')}</p>`,
					});
				}
				this._load();
			},
		});
	}

	// A label bought on an order built in ShipStation by hand: the POS shipment
	// has none, so the poll never finds it. The server checks the number against
	// a live ShipStation label before anything goes to GunBroker.
	_enterGbTracking(row) {
		frappe.prompt([{ fieldname: 'tracking_number', fieldtype: 'Data', reqd: 1,
			label: __('Tracking number'),
			description: __('From the label bought in ShipStation.') }],
		(v) => frappe.call({
			method: 'ffl_integrations.gunbroker.fulfillment.enter_gb_tracking',
			args: { gunbroker_order: row.gunbroker_order, tracking_number: v.tracking_number },
			freeze: true, freeze_message: __('Sending tracking to GunBroker…'),
			callback: (r) => {
				const res = r.message || {};
				frappe.show_alert({
					message: res.ok
						? __('Tracking {0} is on GunBroker.', [res.tracking_number])
						: __('Not sent: {0}', [res.detail || res.reason || __('see the order')]),
					indicator: res.ok ? 'green' : 'orange',
				}, 7);
				this._load();
			},
		}), __('Enter tracking: GunBroker #{0}', [row.gb_order_id]), __('Send to GunBroker'));
	}

	// GunBroker's own "payment received" flag is a click on their website, so it
	// is not what opens Dispose — this is. It records what was actually banked,
	// which is also what gets replayed onto a Payment Entry once the invoice
	// exists (a GunBroker order is paid long before it is invoiced, so there is
	// nothing to book the receipt against until the guns are disposed).
	// Dispose books the bound-book exit first and the invoice after; when the
	// invoice fails the guns are already out, so the retry is its own button.
	_createGbInvoice(row) {
		frappe.call({
			method: 'ffl_integrations.gunbroker.revenue.create_gb_invoice_now',
			args: { gunbroker_order: row.gunbroker_order },
			freeze: true, freeze_message: __('Creating invoice…'),
			callback: (r) => {
				const res = r.message || {};
				const posted = res.status === 'created' || res.status === 'exists';
				frappe.show_alert({
					message: posted
						? __('Invoice {0} posted. The order can ship.', [res.sales_invoice])
						: __('Invoice {0} was left in Draft. Open it to see why.', [res.sales_invoice]),
					indicator: posted ? 'green' : 'orange',
				}, 7);
				this._load();
			},
		});
	}

	// Record Payment on a GunBroker order: the same picker as a counter order, minus
	// Cash (the receipt is booked the day the invoice is raised, so cash would sit in the
	// drawer with nothing on the books). A check keeps its GunBroker mode and deposit
	// account; Credit Card / Zelle / ACH book to the store's own accounts. A manager can
	// key the card in on the card processor's payment page — the order has no invoice
	// yet, so the charge is recorded on the order (payments.api.charge_gb_order).
	_recordGbPayment(row) {
		const cardMop = (window.ffl && window.ffl.switches) ? window.ffl.switches.cardMop() : 'Credit Card';
		const card = JSON.stringify(cardMop);
		const keyedOk = !!(window.ffl && window.ffl.keyedCard && window.ffl.keyedCard.available());
		const keyedNow = `(doc.mode==${card} && doc.keyed)`;
		const modes = [cardMop, 'Zelle', 'ACH', 'Check/Money Order']
			.concat(row.card_checkout_on_gb ? ['GunBroker Card'] : []);
		const d = new frappe.ui.Dialog({
			title: __('Record Payment: GunBroker #{0}', [row.gb_order_id]),
			fields: [
				{
					fieldtype: 'Select', fieldname: 'mode', label: __('Payment Method'),
					options: modes.join('\n'), default: 'Check/Money Order', reqd: 1,
					// A Zelle number must not ride along as a cheque number (or an approval code).
					onchange: () => { if (d.get_value('transaction_number')) d.set_value('transaction_number', ''); },
				},
				...(keyedOk ? [Object.assign(window.ffl.keyedCard.field(), {
					depends_on: `eval:doc.mode==${card}` })] : []),
				{
					fieldtype: 'Data', fieldname: 'transaction_number',
					label: __('Transaction Number / Approval Code'),
					depends_on: `eval:doc.mode!='GunBroker Card' && !${keyedNow}`,
					mandatory_depends_on: `eval:doc.mode!='GunBroker Card' && !${keyedNow}`,
					description: __('Check number, Zelle or ACH confirmation, or card approval code. Never the card number.'),
				},
				{
					fieldtype: 'Currency', fieldname: 'amount', label: __('Amount'),
					default: row.order_total, reqd: 1,
					description: __('Order total: {0}', [format_currency(row.order_total, row.currency)]),
				},
				{
					fieldtype: 'Date', fieldname: 'received_on', label: __('Payment received on'),
					default: frappe.datetime.get_today(),
					depends_on: `eval:!${keyedNow}`, mandatory_depends_on: `eval:!${keyedNow}`,
					description: __('The day it went into the bank.'),
				},
			],
			primary_action_label: __('Record Payment'),
			primary_action: async (v) => {
				if (v.mode === cardMop && v.keyed) {
					d.hide();
					const order = { gunbroker_order: row.gunbroker_order };
					const res = await window.ffl.terminalCharge({
						amount: flt(v.amount),
						start: { method: 'ffl_integrations.payments.api.charge_gb_order',
							args: Object.assign({ amount: flt(v.amount) }, order) },
						poll: { method: 'ffl_integrations.payments.api.poll_gb_order_charge', args: order },
						cancel: { method: 'ffl_integrations.payments.api.cancel_gb_order_charge', args: order },
					});
					if (res && res.skip) {
						frappe.msgprint({ title: __('Card processor not set up'), indicator: 'orange',
							message: __('Take the card on the Virtual Terminal, then record it here with its approval code.') });
						d.show();
						return;
					}
					if (res && res.ok) {
						frappe.show_alert({ message: __('Card approved. The order can be disposed.'),
							indicator: 'green' }, 7);
					}
					this._load();
					return;
				}
				frappe.call({
					method: 'ffl_integrations.gunbroker.fulfillment.mark_payment_received',
					args: { gunbroker_order: row.gunbroker_order, mode_of_payment: v.mode,
						amount: v.amount, reference_no: v.transaction_number || '',
						received_on: v.received_on || '' },
					freeze: true, freeze_message: __('Recording…'),
					// No error branch: a server throw skips this callback and the
					// dialog stays open with what the operator typed still in it.
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({
								message: __('Payment recorded. The order can be disposed.'),
								indicator: 'green',
							}, 7);
							this._load();
						}
					},
				});
			},
		});
		d.show();
	}

	async _recordPayment(row) {
		// A GunBroker order has no invoice until it is disposed: its payment is recorded
		// on the order (and booked when the invoice is raised).
		if (row.source === 'gunbroker') return this._recordGbPayment(row);
		// Card on file: "Save this card" only when the server offers it for this customer
		// (no round trip when the store has it off).
		const cof = window.ffl && window.ffl.cardOnFile;
		const saveOffer = cof ? await cof.offer(row.customer) : null;
		const link = window.ffl && window.ffl.payLink && window.ffl.payLink.available() ? window.ffl.payLink : null;
		const d = new frappe.ui.Dialog({
			title: __('Record Payment: {0}', [row.sales_invoice]),
			fields: [
				{
					fieldtype: 'Select', fieldname: 'mode', label: __('Payment Method'),
					options: 'Cash\nCredit Card\nZelle\nACH\nCheck/Money Order', default: 'Cash', reqd: 1,
				},
				// Keyed entry (managers, payment page set up): the card number is typed on the
				// card processor's payment page instead of the terminal.
				// Payment link: the customer pays on the processor's page from an email.
				...(link ? [
					{ fieldtype: 'Check', fieldname: 'send_link', label: __('Send payment link'),
						depends_on: "eval:doc.mode=='Credit Card' && !doc.charged_outside" },
					{ fieldtype: 'Data', fieldname: 'link_email', label: __('Email'), options: 'Email',
						depends_on: "eval:doc.mode=='Credit Card' && doc.send_link",
						mandatory_depends_on: "eval:doc.mode=='Credit Card' && doc.send_link" },
				] : []),
				...(window.ffl && window.ffl.keyedCard && window.ffl.keyedCard.available()
					? [Object.assign(window.ffl.keyedCard.field(), {
						depends_on: "eval:doc.mode=='Credit Card' && !doc.charged_outside && !doc.send_link" })] : []),
				// Shared desk definition (ffl_core.bundle window.ffl.tenderReference):
				// Zelle/ACH/Check/Money Order always need their reference; the card tender
				// needs its approval code on a standalone terminal with the rule on,
				// or once "Already charged on Virtual Terminal" is ticked. Fallbacks =
				// older bundles (single field / the Zelle-only field).
				...((tr) => (tr && tr.fields ? tr.fields({ terminal: true }) : [tr ? tr.field() : {
					fieldtype: 'Data', fieldname: 'transaction_number', label: __('Zelle Transaction Number'),
					depends_on: "eval:doc.mode=='Zelle'", mandatory_depends_on: "eval:doc.mode=='Zelle'",
				}]))(window.ffl && window.ffl.tenderReference),
				{
					fieldtype: 'Currency', fieldname: 'amount', label: __('Amount'),
					default: row.outstanding_amount, reqd: 1,
					description: __('Outstanding: {0}', [format_currency(row.outstanding_amount)]),
				},
				...(saveOffer ? [Object.assign(cof.field(), {
					depends_on: "eval:doc.mode=='Credit Card' && !doc.charged_outside && !doc.keyed && !doc.send_link" })] : []),
				{
					// The day the money arrived, not the day it was typed in — a
					// payment logged late books on its real date. The server owns
					// the window (not before the invoice, never in the future).
					fieldtype: 'Date', fieldname: 'received_on', label: __('Payment received on'),
					default: frappe.datetime.get_today(),
					depends_on: "eval:!(doc.mode=='Credit Card' && doc.send_link)",
					mandatory_depends_on: "eval:!(doc.mode=='Credit Card' && doc.send_link)",
				},
			],
			primary_action_label: __('Record Payment'),
			primary_action: async (v) => {
				// Card + processor live: run the terminal instead of typing a record —
				// the server books the Payment Entry on approval (same booking as
				// below, reference = the gateway's). The shared helper reports
				// declines / cancels itself; the queue reloads either way. Already
				// charged on the Virtual Terminal → typed record below, never the A80.
				const cardMop = window.ffl.switches.cardMop();
				const card = frappe.boot && frappe.boot.ffl_card_processor;
				if (link && v.mode === cardMop && v.send_link && !v.charged_outside) {
					d.hide();
					try {
						const out = await link.send(row.sales_invoice, flt(v.amount), v.link_email);
						frappe.show_alert({ message: __('Payment link sent to {0}.', [frappe.utils.escape_html(out.email_to)]),
							indicator: 'green' }, 7);
						this._load();
					} catch (e) {
						d.show();
					}
					return;
				}
				if (v.mode === cardMop && Number(card && card.enabled)
						&& !v.charged_outside && window.ffl && window.ffl.chargeSalesInvoice) {
					const keyed = v.keyed ? 1 : 0;
					const saveCard = !keyed && saveOffer && v.save_card ? 1 : 0;
					d.hide();
					if (saveCard && !(await cof.ensureSigned(row.customer, saveOffer, row.customer_name))) {
						d.show();   // not signed: back to the dialog
						return;
					}
					const res = await window.ffl.chargeSalesInvoice(row.sales_invoice, flt(v.amount), { saveCard, keyed });
					if (res && res.skip) {
						frappe.msgprint({ title: __('Terminal not configured'), indicator: 'orange',
							message: __('This store has no {0} terminal. Take the card on the Virtual Terminal, then tick "Already charged on Virtual Terminal" and enter the approval code.', [(card && card.label) || __('card processor')]) });
						if (keyed) d.set_value('keyed', 0);   // keyed hides the box the message points to
						d.show();
						return;
					}
					if (res && res.ok) {
						frappe.show_alert({
							message: res.paid
								? __('Card approved. {0} is fully paid.', [row.sales_invoice])
								: __('Card approved. {0} still outstanding.', [format_currency(res.outstanding)]),
							indicator: 'green',
						}, 7);
					}
					this._load();
					return;
				}
				frappe.call({
					method: 'ffl_core.api.manual_order.record_payment',
					args: { sales_invoice: row.sales_invoice, mode_of_payment: v.mode, amount: v.amount, transaction_number: v.transaction_number || '', received_on: v.received_on || '' },
					freeze: true, freeze_message: __('Recording payment…'),
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({
								message: r.message.paid
									? __('Payment recorded. {0} is fully paid.', [row.sales_invoice])
									: __('Payment recorded. {0} still outstanding.', [format_currency(r.message.outstanding)]),
								indicator: 'green',
							}, 7);
							this._load();
						}
					},
				});
			},
		});
		if (window.ffl && window.ffl.tenderReference) window.ffl.tenderReference.wire(d);
		d.show();
		if (link) {
			const label = () => {
				const v = d.get_values(true) || {};
				d.get_primary_btn().text(v.mode === window.ffl.switches.cardMop() && v.send_link && !v.charged_outside
					? __('Send link') : __('Record Payment'));
			};
			d.$wrapper.on('change', label);
			link.recipient(row.sales_invoice).then((email) => { if (email && !d.get_value('link_email')) d.set_value('link_email', email); });
		}
	}

	// Dispose — a deliberate second confirmation. Shows the customer,
	// destination FFL, and serial(s); the button stays disabled until the
	// operator ticks the "I've verified…" checkbox. Shared by both sources;
	// the backend method is chosen by row.source.
	// In-store pickup. For a firearm this opens an already-paid DRAFT counter
	// order and routes straight to it, because the next step is the 4473 and the
	// only place to run one is that document. No confirmation dialog: nothing
	// irreversible happens — no bound-book entry, no stock movement, no charge —
	// and a second click returns the same draft rather than a second one.
	// An order with no firearm has no 4473 to run, so it just closes here.
	_pickup(row) {
		// Every source answers {ok, pos_invoice?} the same way.
		const kind = KIND[row.source] || 'counter';
		frappe.call({
			method: PICKUP_METHOD[kind],
			args: { [DISPOSE_ARG[kind]]: row[DISPOSE_ARG[kind]] },
			freeze: true,
			freeze_message: __('Opening counter order…'),
			callback: (r) => {
				if (!r.message?.ok) return;
				if (r.message.pos_invoice) {
					frappe.set_route('Form', 'POS Invoice', r.message.pos_invoice);
					return;
				}
				frappe.show_alert({
					message: __('Picked up. The order is closed.'), indicator: 'green',
				}, 7);
				this._load();
			},
		});
	}

	// Dispose, step one: ask the server what loose stock the order carries, so the confirm
	// dialog can ask where it came from in the same single step. The answer rides on the
	// row as `stock_lines` for _confirmDispose to read.
	_startDispose(row) {
		const kind = KIND[row.source] || 'counter';
		// Unsigned agreements: read them again (the customer may have just signed),
		// so the dialog asks about exactly what is still missing.
		if (kind === 'counter' && (row.agreements_missing || []).length) {
			this._refreshAgreements(row, { freeze: true, freeze_message: __('Checking the order…') })
				.then(() => this._confirmDispose(row));
			return;
		}
		const method = PD_STOCK_LINES_METHOD[kind];
		if (!method) return this._confirmDispose(row);
		frappe.call({
			method, args: { [DISPOSE_ARG[kind]]: row[DISPOSE_ARG[kind]] },
			freeze: true, freeze_message: __('Checking the order…'),
			callback: (r) => { row.stock_lines = r.message || []; this._confirmDispose(row); },
			// Tracking only: a failed lookup never stops the order shipping.
			error: () => { row.stock_lines = []; this._confirmDispose(row); },
		});
	}

	_confirmDispose(row) {
		const kind = KIND[row.source] || 'counter';
		const isWeb = kind === 'woo';
		const isGb = kind === 'gunbroker';
		const isCounter = kind === 'counter';
		const actionLabel = __('Dispose');
		const ref = isWeb ? __('order #{0}', [row.woo_order_id])
			: (isGb ? __('GunBroker #{0}', [row.gb_order_id]) : row.sales_invoice);
		const buyerType = isWeb ? __('Web') : isGb ? __('GunBroker')
			: row.is_business ? __('Business (FFL)') : __('Individual');
		// Ammunition, optics and parts have no serial: they are listed by quantity, so the list matches the invoice.
		const serialItems = (row.pending_serials || []).map((s) =>
			`<li>${frappe.utils.escape_html(s.serial)}</li>`);
		const stockItems = (row.stock_units || []).map((u) =>
			`<li>${u.qty} × ${frappe.utils.escape_html(u.item_code)}</li>`);
		const units = serialItems.concat(stockItems);
		const unitsLabel = !serialItems.length || stockItems.length ? __('Items')
			: serialItems.length === 1 ? __('Serial') : __('Serials');
		const summary = `
			<div class="ffl-dispose-summary">
				<div><b>${__('Customer')}:</b> ${frappe.utils.escape_html(row.customer_name || row.customer)} (${buyerType})</div>
				${row.ships_direct === true
					? `<div><b>${__('Ships to')}:</b> ${__('the buyer directly')}</div>`
					: `<div><b>${__('Ship to FFL')}:</b> ${frappe.utils.escape_html(row.destination_ffl_name || row.destination_ffl)}<br>
						<span class="text-muted">${this._fflLine(row)}</span></div>`}
				<div><b>${unitsLabel}:</b><ul>${units.join('') || `<li>${__('None')}</li>`}</ul></div>
				<div class="text-muted">${row.ships_direct === true
					? __('Takes the goods out of stock and makes the invoice. No bound-book entry.')
					: __('Writes the transfer to the bound book and FastBound, and takes the gun out of stock.')}</div>
			</div>`;
		// A Type 03 (Curio & Relic) collector has no dealer at the far end and no
		// 4473 — this dialog IS the verification. The fields below are added only
		// for those rows; every other row keeps the dialog it has always had.
		const isCr = !isCounter && row.is_cr === true;
		// Per-invocation holder: the field `change` handlers are built before the
		// Dialog exists and need to reach it. Instance state would be overwritten
		// by the next row's dialog and leave the previous handlers pointing at it.
		const ctx = {};
		const locFields = pdLocationFields(row.stock_lines);
		// A counter order whose buyer has not signed what the sale needs: say so in
		// red, take an optional reason, and dispose with the override (the server
		// writes who, what and why on the invoice).
		const unsigned = isCounter ? (row.agreements_missing || []) : [];
		const d = new frappe.ui.Dialog({
			title: `${actionLabel}: ${ref}`,
			fields: [
				...(unsigned.length ? [
					{ fieldtype: 'HTML', fieldname: 'agreement_warning', options: `<p class="text-danger">${__('{0} has not signed {1}. Disposing without it is recorded on the order under your name.', [frappe.utils.escape_html(row.customer_name || row.customer), pdAgreementNames(unsigned)])}</p>` },
					{ fieldtype: 'Small Text', fieldname: 'agreement_reason', label: __('Reason (optional)') },
				] : []),
				{ fieldtype: 'HTML', fieldname: 'summary', options: summary },
				...(locFields.length ? [{
					fieldtype: 'HTML', fieldname: 'stg_head',
					options: `<b>${__('Where did these come from?')}</b>
						<p class="text-muted">${__('Leave blank if you are not sure.')}</p>`,
				}] : []),
				...locFields.map((f) => ({ fieldtype: 'Select', fieldname: f.fieldname, label: f.label,
					options: f.options, default: f.default })),
				...(isCr ? this._crFields(row, ctx) : []),
				...(row.refund_unmatched ? [{
					fieldtype: 'HTML', fieldname: 'refund_warning',
					options: `<div style="color: var(--text-on-orange)">${__('{0} was refunded on WooCommerce. Check there that every gun above still ships.', [format_currency(row.refunded_total)])}</div>`,
				}] : []),
				{
					fieldtype: 'Check', fieldname: 'confirm',
					label: isCr
						? __("I have compared these details against the collector's C&R license")
						: row.ships_direct === true ? __("I've verified the items above")
						: __("I've verified the FFL and the serial numbers"),
					change: () => d.get_primary_btn().prop('disabled', !this._disposeGateOk(d, isCr)),
				},
			],
			primary_action_label: unsigned.length ? __('Dispose without signature') : actionLabel,
			primary_action: () => {
				if (!d.get_value('confirm')) return;
				if (isCr && !this._crGateOk(d)) return;
				const method = DISPOSE_METHOD[kind];
				const args = { [DISPOSE_ARG[kind]]: row[DISPOSE_ARG[kind]] };
				if (isCr) args.cr_details = this._crDetails(d);
				if (row.refund_unmatched) args.refund_checked = 1;
				if (unsigned.length) {
					args.override_agreement = 1;
					args.reason = (d.get_value('agreement_reason') || '').trim();
				}
				const picks = pdCollectLocations(locFields, d.get_values(true) || {});
				if (Object.keys(picks).length) args.locations = JSON.stringify(picks);
				frappe.call({
					method, args,
					freeze: true, freeze_message: __('Disposing…'),
					// The error branch never closes the dialog: a server throw skips
					// this callback, so the dialog stays open with everything the
					// operator typed still in it. The server has already
					// committed the verification, so a retry re-prefills anyway.
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							// GunBroker raises its invoice after the bound-book exit; a
							// failure there must not read as a clean Dispose.
							const inv = r.message.invoice_status;
							const invFailed = kind === 'gunbroker' && inv && inv !== 'created' && inv !== 'exists';
							const guns = ffl.count(r.message.disposed_count, 'firearm', 'firearms');
							frappe.show_alert({
								message: invFailed
									? __('{0} disposed, but the invoice did not post. Click Create Invoice.', [guns])
									: r.message.disposed_count ? __('{0} disposed. FastBound gets the record next.', [guns]) : __('Order disposed.'),
								indicator: invFailed ? 'orange' : 'green',
							}, 7);
							this._load();
						}
					},
					// The dialog stays open (see above); only a counter row's agreements are
					// read again, so a signature that lapsed meanwhile shows up on the card
					// and the next Dispose asks about it.
					error: () => { if (isCounter) this._refreshAgreements(row); },
				});
			},
		});
		// _crFields() built its change handlers before `d` existed; give them the
		// dialog now, before the first keystroke can reach one.
		ctx.dialog = d;
		d.show();
		// Gate the action on the checkbox (and, for C&R, on the fields).
		d.get_primary_btn().prop('disabled', true);
		// Red, and still .btn-primary: the checkbox handlers look the button up by that class.
		if (unsigned.length) d.get_primary_btn().addClass('btn-danger');
		// The C&R rows are split into short sections; drop the rules between them.
		if (isCr) d.$wrapper.addClass('ffl-dispose-cr');
	}

	// ---- C&R (Type 03) verification block -------------------------------------
	// Fourth segment of an ATF licence number is the type; 03 is the collector.
	// Kept byte-identical to the PHP/Python copies (contract C2).
	static get CR_LICENSE_RE() { return /^\d-\d{2}-\d{3}-03-[0-9A-Za-z]{2}-\d{5}$/; }

	// license_number is intentionally editable: the shopper typed it at checkout
	// and this is the first time a human compares it with the licence itself.
	_crFields(row, ctx) {
		const p = row.cr_prefill || {};
		const relabel = () => ctx.dialog && ctx.dialog.get_primary_btn()
			.prop('disabled', !this._disposeGateOk(ctx.dialog, true));
		const f = (o) => Object.assign({ change: relabel }, o);
		return [
			{
				fieldtype: 'HTML', fieldname: 'cr_header',
				options: `<hr><div style="font-weight:600;margin-bottom:4px">${__('C&R (Type 03) verification')}</div>
					<div class="text-muted">
						${__('Copy these from the license. The parcel ships to this address.')}
					</div>`,
			},
			// Short fields in pairs (license | expiry, address lines, city | state | ZIP);
			// the closing Section Break keeps the confirm checkbox below at full width.
			{ fieldtype: 'Section Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_license_number', reqd: 1,
				label: __('C&R license number'), default: p.license_number || '',
				description: __('The fourth group must be 03, as in 1-23-456-03-7C-89012') }),
			{ fieldtype: 'Column Break' },
			// Deliberately not pre-filled from a previous order: a licence that
			// was valid then may have lapsed since, so it is read fresh every time.
			f({ fieldtype: 'Date', fieldname: 'cr_license_expiry', reqd: 1,
				label: __('License expiration date'), default: p.license_expiry || '' }),
			{ fieldtype: 'Section Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_contact_name', reqd: 1,
				label: __("Collector's full name"), default: p.contact_name || '' }),
			{ fieldtype: 'Section Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_premise_street', reqd: 1,
				label: __('Address 1'), default: p.premise_street || '' }),
			{ fieldtype: 'Column Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_premise_street2',
				label: __('Address 2'), default: p.premise_street2 || '' }),
			{ fieldtype: 'Section Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_premise_city', reqd: 1,
				label: __('City'), default: p.premise_city || '' }),
			{ fieldtype: 'Column Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_premise_state', reqd: 1,
				label: __('State'), default: p.premise_state || '' }),
			{ fieldtype: 'Column Break' },
			f({ fieldtype: 'Data', fieldname: 'cr_premise_zip', reqd: 1,
				label: __('ZIP'), default: p.premise_zip || '' }),
			{ fieldtype: 'Section Break' },
		];
	}

	_crDetails(d) {
		return {
			license_number: (d.get_value('cr_license_number') || '').trim(),
			license_expiry: d.get_value('cr_license_expiry') || '',
			contact_name: (d.get_value('cr_contact_name') || '').trim(),
			premise_street: (d.get_value('cr_premise_street') || '').trim(),
			premise_street2: (d.get_value('cr_premise_street2') || '').trim(),
			premise_city: (d.get_value('cr_premise_city') || '').trim(),
			premise_state: (d.get_value('cr_premise_state') || '').trim(),
			premise_zip: (d.get_value('cr_premise_zip') || '').trim(),
		};
	}

	// Every rule here is re-enforced server-side (cr_transfer._validate_cr_details).
	// This is the courtesy copy, not the gate — it can be bypassed by anyone who
	// can call frappe.call.
	_crGateOk(d) {
		const v = this._crDetails(d);
		const required = ['license_number', 'license_expiry', 'contact_name',
			'premise_street', 'premise_city', 'premise_state', 'premise_zip'];
		if (required.some((k) => !v[k])) return false;   // Address 2 is optional
		if (!PendingDispositionsApp.CR_LICENSE_RE.test(v.license_number)) return false;
		// ISO dates compare correctly as strings; a licence is valid THROUGH its
		// expiration date, so only an earlier date is expired.
		return v.license_expiry >= frappe.datetime.get_today();
	}

	// Whether Dispose may fire: the operator ticked the confirmation and, for a
	// C&R row, every verification field is present and well-formed. Returns a
	// bool rather than touching the button, so each caller keeps its own
	// get_primary_btn() lookup (see the front-end invariant test).
	_disposeGateOk(d, isCr) {
		return !!d.get_value('confirm') && (!isCr || this._crGateOk(d));
	}

	// Mark Shipped / Picked Up: for an order that does not go through ShipStation. The server also takes the
	// accessories out of stock. Guns still to dispose keep the order on this page.
	_isCounterPickup(row) { return !row.destination_ffl && !row.has_ship_address; }

	_markShippedManually(row) {
		const undisposed = (row.pending_serials || []).length;
		const ask = this._isCounterPickup(row)
			? __('Mark {0} picked up? Its goods leave stock now.', [`<b>${row.sales_invoice}</b>`])
			: __('Mark {0} shipped without ShipStation? Its accessories leave stock now.', [`<b>${row.sales_invoice}</b>`]);
		frappe.confirm(undisposed ? `${ask}<br><br>${this._stillToDispose(undisposed)}` : ask,
			() => this._doMarkShipped(row));
	}

	_stillToDispose(n) {
		return __('{0} still to dispose. Shipping does not write the bound book.', [ffl.count(n, 'firearm', 'firearms')]);
	}

	// THE mark-shipped call, shared by the card's button (behind the confirm
	// above) and the Ship dialog's secondary action (whose summary — every
	// item, the whole address — IS its confirmation). One frappe.call, so
	// the two entry points can't drift in what they send or how they settle
	// the page afterwards. `onOk` closes whatever surface invoked it.
	_doMarkShipped(row, onOk) {
		frappe.call({
			method: 'ffl_core.api.manual_order.mark_shipped_manually',
			args: { sales_invoice: row.sales_invoice },
			freeze: true, freeze_message: __('Saving…'),
			callback: (r) => {
				if (r.message?.ok) {
					if (onOk) onOk();
					frappe.show_alert({
						message: this._isCounterPickup(row) ? __('{0} picked up.', [row.sales_invoice])
							: __('{0} marked shipped.', [row.sales_invoice]),
						indicator: 'green',
					}, 5);
					this._load();
				}
			},
		});
	}

	// Ship — push the order to ShipStation so the label is bought there.
	// Counter (Sales Invoice) rows only; fully independent of Dispose. The
	// package is addressed to the CUSTOMER, care of the destination FFL.
	_confirmShip(row) {
		const esc = frappe.utils.escape_html;
		// A GunBroker order before Dispose has no invoice: it ships as itself.
		const isGb = KIND[row.source] === 'gunbroker';
		const shipRef = row.sales_invoice || (isGb ? __('GunBroker #{0}', [row.gb_order_id]) : '');
		// Mark Shipped is the dialog's second action where the source has it: disabled with the reason, not hidden.
		const offerMarkShipped = this._can(row).markShipped;
		// mark_shipped_manually refuses an unpaid order exactly as push_shipment does.
		const canMarkShipped = this._canMarkShipped(row) && !this._blockShipUnpaid(row);
		const undisposed = (row.pending_serials || []).length;
		const p = row.ship_to_preview || {};
		const items = (row.ship_items || []).map((i) => {
			const sn = (i.serials || []).length
				? `, ${__('serial {0}', [i.serials.map(esc).join(', ')])}` : '';
			return `<li>${i.qty} × ${esc(i.item_name || i.item_code)}${sn}</li>`;
		}).join('') || `<li>${__('None')}</li>`;
		const cityLine = this._cityState(p) + (p.zip ? ` ${p.zip}` : '');
		// A direct order ships to the buyer: no c/o line and no FFL.
		const co = p.company || row.destination_ffl_name || '';
		const address = [
			!p.line1 && row.destination_ffl && __('The address comes from the FFL license.'),
			[p.line1, p.line2].filter(Boolean).map(esc).join(', '), esc(cityLine), p.phone && esc(p.phone),
			row.destination_ffl && this._fflLine(row),
		].filter(Boolean).join('<br>');
		const notes = [
			undisposed && this._stillToDispose(undisposed),
			offerMarkShipped && !canMarkShipped && (this._blockShipUnpaid(row)
				? __('Record the balance before Mark Shipped.')
				: __('Mark Shipped is off: a firearm on this order has no valid serial. Fix the serial first.')),
		].filter(Boolean).map((t) => `<div class="text-muted">${t}</div>`).join('');
		const summary = `
			<div class="ffl-dispose-summary">
				<div><b>${__('Recipient')}:</b> ${esc(row.customer_name || row.customer)}
					${co ? `<br><b>${__('c/o')}:</b> ${esc(co)}` : ''}<br><span class="text-muted">${address}</span></div>
				<div><b>${__('Items')}:</b><ul>${items}</ul></div>
				${notes}
			</div>`;
		const d = new frappe.ui.Dialog({
			title: __('Ship: {0}', [shipRef]),
			fields: [{ fieldtype: 'HTML', fieldname: 'summary', options: summary }],
			primary_action_label: __('Push to ShipStation'),
			// No second confirm: the summary above names the recipient, the address and every item.
			...(offerMarkShipped ? {
				secondary_action_label: __('Mark Shipped (no ShipStation)'),
				secondary_action: () => this._doMarkShipped(row, () => d.hide()),
			} : {}),
			primary_action: () => {
				frappe.call({
					...(isGb
						? { method: 'ffl_integrations.gunbroker.fulfillment.push_gb_shipment',
							args: { gunbroker_order: row.gunbroker_order } }
						: { method: 'ffl_integrations.shipstation.api.push_shipment',
							args: { sales_invoice: row.sales_invoice } }),
					freeze: true, freeze_message: __('Sending to ShipStation…'),
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({
								message: r.message.already
									? __('{0} is already in ShipStation.', [shipRef])
									: __('Sent to ShipStation as shipment {0}.', [r.message.shipstation_order_id]),
								indicator: 'green',
							}, 7);
							this._load();
						}
					},
				});
			},
		});
		d.show();
		if (offerMarkShipped && !canMarkShipped)
			d.get_secondary_btn().prop('disabled', true);
	}

	// Cancel Order — the full counter-order reversal: dispositions (bound
	// book + FastBound), stock, linked Sales Order, refund of what was paid,
	// best-effort ShipStation void. Deliberate confirmation like Dispose;
	// the backend recomputes every figure — the row only feeds the summary.
	//
	// get_primary_btn() is standard_actions.find('.btn-primary')
	// (frappe/public/js/frappe/ui/dialog.js:195). The btn-danger restyle below
	// makes every LATER get_primary_btn() an empty jQuery set, so the initial
	// gate and the checkbox `change` handler both .prop('disabled', …) on
	// nothing: the red button sat enabled and this cancel + refund lost its
	// visual second-confirmation gate (identical to the Void dialog's). Grab
	// the node once, after show(), and drive both through that handle.
	_confirmCancel(row) {
		const esc = frappe.utils.escape_html;
		const paid = (row.refund_due || 0) > 0.005;
		const will = [];
		if (row.disposed)
			will.push(__('Put the guns back in stock, the bound book and FastBound.'));
		if (row.shipstation_order_id)
			will.push(__('Void ShipStation shipment {0}.', [esc(row.shipstation_order_id)]));
		if (paid)
			will.push(__('Record a {0} refund to the customer.', [format_currency(row.refund_due)]));
		will.push(__('Cancel {0}.', [[row.sales_invoice, ...(row.sales_orders || [])].map(esc).join(', ')]));
		const serials = (row.pending_serials || []).map((s) => esc(s.serial)).join(', ');
		const summary = `
			<div class="ffl-dispose-summary">
				<div><b>${__('Customer')}:</b> ${esc(row.customer_name || row.customer)}${
					serials ? `<br><b>${__('Serial')}:</b> ${serials}` : ''}</div>
				<div><b>${__('This will')}:</b><ul>${will.map((w) => `<li>${w}</li>`).join('')}</ul></div>
			</div>`;
		const fields = [
			{ fieldtype: 'HTML', fieldname: 'summary', options: summary },
			{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Cancellation Reason'), reqd: 1 },
		];
		if (paid) {
			fields.push({
				fieldtype: 'Select', fieldname: 'refund_mode', label: __('Refund Method'),
				options: 'Cash\nCredit Card\nZelle\nACH\nCheck/Money Order',
				default: row.last_payment_mode || 'Cash', reqd: 1,
			});
			// Same modes the server's cancel_order demands a reference for — the
			// Zelle/ACH confirmation, or the number of the check written back. A card
			// can take one too (refunded in the portal); the server says when it must.
			const refModes = window.ffl && window.ffl.tenderReference
				? window.ffl.tenderReference.modes() : ['Zelle', 'ACH', 'Check/Money Order'];
			const modeIn = (modes) => `eval:${JSON.stringify(modes)}.includes(doc.refund_mode)`;
			fields.push({
				fieldtype: 'Data', fieldname: 'refund_reference', label: __('Refund Reference'),
				description: __('Confirmation, check or approval number.'),
				depends_on: modeIn([...refModes, 'Credit Card']), mandatory_depends_on: modeIn(refModes),
			}, {
				fieldtype: 'Date', fieldname: 'refunded_on', label: __('Refund Date'),
				default: frappe.datetime.get_today(), depends_on: modeIn(['Credit Card']),
			});
		}
		let $primary = null;
		fields.push({
			fieldtype: 'Check', fieldname: 'confirm',
			label: paid
				? __('I understand this cancels the order and records a {0} refund', [format_currency(row.refund_due)])
				: __('I understand this cancels the order'),
			change: () => $primary.prop('disabled', !d.get_value('confirm')),
		});
		const d = new frappe.ui.Dialog({
			title: __('Cancel Order: {0}', [row.sales_invoice]),
			fields,
			primary_action_label: __('Cancel Order'),
			primary_action: (v) => {
				if (!d.get_value('confirm')) return;
				frappe.call({
					method: 'ffl_core.api.manual_order.cancel_order',
					args: {
						sales_invoice: row.sales_invoice,
						reason: v.reason,
						refund_mode: v.refund_mode || '',
						refund_reference: v.refund_reference || '',
						refunded_on: v.refund_mode === 'Credit Card' ? v.refunded_on || '' : '',
					},
					freeze: true, freeze_message: __('Cancelling…'),
					callback: (r) => {
						const m = r.message || {};
						if (!m.ok) return;
						d.hide();
						frappe.show_alert({
							message: m.refunded_amount
								? __('Order cancelled. {0} refund recorded.', [format_currency(m.refunded_amount)])
								: __('Order cancelled.'),
							indicator: 'green',
						}, 7);
						if (m.warning) {
							frappe.msgprint({ title: __('ShipStation'), indicator: 'red', message: m.warning });
						}
						this._load();
					},
				});
			},
		});
		d.show();
		$primary = d.get_primary_btn();
		$primary.removeClass('btn-primary').addClass('btn-danger');
		$primary.prop('disabled', true);
	}
}

// Node unit tests import the pure kernel (no DOM / Frappe). Harmless in the
// browser, where `module` is undefined.
if (typeof module !== 'undefined' && module.exports) {
	module.exports = { PendingDispositionsApp, PD_STAGE_ORDER, PD_PRIMARY, pdPreorderGunAction, pdExtPrimary, pdMatchesFilter, pdMatchesQuery, pdSections, pdDraftLegs, pdCanPlace,
		pdLocationFields, pdCollectLocations, pdEscape, pdAgreementKind, pdAgreementNames };
}
