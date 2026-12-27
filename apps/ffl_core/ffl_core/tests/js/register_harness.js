'use strict';
// Runs one block of ffl_core.bundle.js (desk code that does not load under Node) against stand-in frappe / POS
// objects, with the real pos_tender_guard, card_charges and card_reader modules. Shared by the register's tests.
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const kernel = require('../../public/js/pos_tender_guard.js');
const cardCharges = require('../../public/js/card_charges.js');
const cardReader = require('../../public/js/card_reader.js');
const BUNDLE = fs.readFileSync(path.join(__dirname, '../../public/js/ffl_core.bundle.js'), 'utf8');

const flt = (v, p) => { const n = parseFloat(v) || 0; return p == null ? n : Number(n.toFixed(p)); };
const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));

// A POS form whose save() behaves as Frappe v16's: it resolves whether or not the server took the draft
// ('stored' / 'refused' / 'offline'), and never settles when a mandatory field is missing or the answer is a 403 or a
// 500 ('stuck'). The button it was given is handed back every time.
function makeFrm(doc, save = 'stored') {
	const frm = {
		doc, save_answer: save, saves: 0, reloads: 0, on_reload: null, cscript: { calculate_outstanding_amount() {} },
		is_new: () => !!frm.doc.__islocal,
		is_dirty: () => !!frm.doc.__unsaved,
		dirty() { frm.doc.__unsaved = 1; },
		save(action, callback, btn) {
			frm.saves += 1;
			if (btn) btn.disabled = true;
			return new Promise((resolve) => setTimeout(() => {
				const end = (r) => { if (callback) callback(r); resolve(); };
				if (frm.save_answer === 'stored') {
					delete frm.doc.__unsaved;
					delete frm.doc.__islocal;
					end({ docs: [frm.doc] });
				} else if (frm.save_answer === 'refused') end({ exc: '["ValidationError"]' });
				else if (frm.save_answer === 'offline') end({ status: 0 });
				if (btn) btn.disabled = false;
			}, 0));
		},
		reload_doc() {
			frm.reloads += 1;
			if (frm.on_reload) frm.on_reload(frm);
			return Promise.resolve();
		},
	};
	return frm;
}

// Enough of jQuery for the buttons the register injects: the selectors in `present` are on the page, and
// clicks[class or selector] is the handler bound there.
function fakeQuery(present) {
	const clicks = {};
	const node = (key) => {
		const n = { length: present.includes(key) ? 1 : 0, find: node, parent: () => node(''), is: () => n.length > 0 };
		['first', 'before', 'append', 'css', 'remove', 'html', 'text', 'data', 'toggleClass'].forEach((f) => { n[f] = () => n; });
		n.on = (evt, fn) => { if (evt === 'click') clicks[key] = fn; return n; };
		return n;
	};
	const $ = (what) => (typeof what !== 'string' ? what
		: node(/^\s*</.test(what) ? `.${what.match(/class="([\w-]+)/)[1]}` : what));
	return { $, clicks };
}

// opts.server(method, args): what an endpoint answers (method without its module path); a throw is a failed call.
// opts.onDialog(dialog): a dialog was shown. opts.document 'loading' keeps a block from starting its page observers.
function makeDesk(opts = {}) {
	const seen = { calls: [], dialogs: [], alerts: [], msgprints: [], confirms: [], realtime: {} };
	class Dialog {
		constructor(config) {
			this.config = config;
			this.handlers = {};
			this.shown = false;
			this.fields_dict = {};
			(config.fields || []).filter((f) => f.fieldname).forEach((f) => {
				const $input = { value: '', on: (evt, fn) => { $input[evt] = fn; }, val(v) { if (v !== undefined) $input.value = v; return $input.value; },
					focus() {} };
				this.fields_dict[f.fieldname] = { $input, $wrapper: { on() {}, html() {} }, set_data() {}, set_value() {}, value: f.default };
			});
			const w = { on: (evt, fn) => { if (typeof fn === 'function') this.handlers[evt] = fn; return w; },
				is: () => this.shown, find: () => ({ hide() {}, on() {} }), attr() {}, off() {} };
			this.$wrapper = w;
			seen.dialogs.push(this);
		}
		show() { this.shown = true; if (opts.onDialog) opts.onDialog(this); }
		hide() {
			this.shown = false;
			const hidden = this.handlers['hidden.bs.modal'];
			if (hidden) setTimeout(hidden, 0);
		}
		get_value(name) { return this.fields_dict[name].value; }
		disable_primary_action() { this.primaryOff = true; }
		enable_primary_action() { this.primaryOff = false; }
	}
	const sandbox = {
		flt, cint: (v) => parseInt(v, 10) || 0, console, clearTimeout, setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms || 0, 5)),
		__: (s, args) => (args ? s.replace(/\{(\d+)\}/g, (_m, i) => args[+i]) : s),
		format_currency: (v) => `$${Number(v).toFixed(2)}`,
		document: { readyState: opts.document || 'complete', addEventListener() {} },
		location: { hash: '#point-of-sale', pathname: '/app/point-of-sale', search: '' },
		open() {},
		$: () => ({ on() {} }),
		erpnext: { PointOfSale: {} },
		frappe: {
			ui: { Dialog },
			call: async (o) => {
				const method = o.method.split('.').pop();
				seen.calls.push({ method, args: o.args || {} });
				return { message: opts.server ? await opts.server(method, o.args || {}) : {} };
			},
			confirm: (m, yes) => { seen.confirms.push(m); yes(); },
			db: { get_value: async () => ({ message: {} }) },
			show_alert: (m) => { seen.alerts.push(m.message || m); },
			msgprint: (m) => { seen.msgprints.push(m); },
			dom: { freeze() {}, unfreeze() {} },
			realtime: { on: (evt, fn) => { seen.realtime[evt] = fn; } },
			datetime: { now_datetime: () => '2026-01-02 03:04:05' },
			utils: { escape_html: (v) => String(v == null ? '' : v) },
			user: { has_role: () => false },
			boot: {}, user_roles: [],
			provide() {},
		},
		ffl: {
			...kernel, cardCharges,
			cardReader: Object.assign({}, cardReader, { ensure: async () => '', label: () => '' }),
			switches: {
				cardMop: () => 'Credit Card', cardProcessorLabel: () => 'card processor', cardProcessorEnabled: () => true,
				requireCardReference: () => false, paper4473Mode: () => false, fastboundEnabled: () => true,
			},
		},
	};
	sandbox.window = sandbox;
	return { sandbox, seen, said: () => seen.msgprints.map((m) => `${m.title || ''}: ${m.message || m}`).join('\n') };
}

function runBlock(marker, sandbox, end = '\n})();') {
	const start = BUNDLE.indexOf(marker);
	assert.ok(start > 0, `${marker} not found in the bundle`);
	vm.runInNewContext(BUNDLE.slice(start, BUNDLE.indexOf(end, start) + end.length), sandbox);
}

// The register with one sale open on the payment screen: Complete Order runs setupCardPosHook's wrapper.
// opts.firearms: the item codes the server calls firearms.
function paymentScreen(frm, opts = {}) {
	const desk = makeDesk({ ...opts, server: async (method, args) => (method === 'firearm_items_in'
		? (opts.firearms || []) : (opts.server ? opts.server(method, args) : {})) });
	const seen = Object.assign(desk.seen, { submits: 0, repaints: 0 });
	desk.sandbox.erpnext.PointOfSale.Controller = function Controller() {};
	desk.sandbox.cur_pos = {
		frm, cart: { load_invoice() {} },
		payment: {
			events: { submit_invoice: () => { seen.submits += 1; } },
			render_payment_section() {}, render_payment_mode_dom: () => { seen.repaints += 1; }, update_totals_section() {},
		},
	};
	runBlock('(function setupCardPosHook() {', desk.sandbox);
	return Object.assign(desk, { completeOrder: () => desk.sandbox.cur_pos.payment.events.submit_invoice() });
}

module.exports = { kernel, flt, tick, makeFrm, makeDesk, runBlock, paymentScreen, fakeQuery };
