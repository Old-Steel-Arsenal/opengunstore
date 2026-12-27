'use strict';
// Runs a desk page's class (Receive Goods, Create Order) under Node: its real constructor and handlers against
// stand-in controls, page nodes and frappe calls that the test answers one by one. Install it before the page is used.
const path = require('node:path');

const PAGES = path.join(__dirname, '../../ffl_core/page');
const tick = (ms = 5) => new Promise((r) => { setTimeout(r, ms); });

// Enough of jQuery for these pages: one node per selector under its parent. It remembers the text, html, properties
// and handlers it was given; a node with html (or something appended) has children until it is emptied. Made from
// markup, it adds that markup to the html of the node it is appended to.
function node(markup) {
	const kids = new Map();
	const handlers = {};
	const props = {};
	let html = '';
	let text = '';
	const n = {
		length: 1,
		find(sel) { if (!kids.has(sel)) kids.set(sel, node()); return kids.get(sel); },
		children: () => ({ length: html ? 1 : 0 }),
		html(v) { if (v === undefined) return html; kids.clear(); html = String(v); return n; },
		empty: () => n.html(''),
		append(v) { html += v ? String(v) : ''; return n; },
		appendTo(parent) { if (parent && parent.append) parent.append(markup || '+'); return n; },
		text(v) { if (v === undefined) return text; text = String(v); return n; },
		prop(k, v) { if (v === undefined) return props[k]; props[k] = v; return n; },
		on(events, sel, fn) {
			events.split(' ').forEach((e) => { (handlers[e] = handlers[e] || []).push(fn || sel); });
			return n;
		},
		// A press on a disabled button does nothing, as in the browser.
		trigger(event) {
			if (event === 'click' && props.disabled) return n;
			const e = { currentTarget: n, target: n, originalEvent: {}, preventDefault() {}, stopPropagation() {} };
			(handlers[event] || []).slice().forEach((fn) => fn(e));
			return n;
		},
		click: () => n.trigger('click'),
		closest: () => ({ length: 0, show() {}, hide() {} }),
	};
	n[0] = n;
	['addClass', 'removeClass', 'toggleClass', 'css', 'attr', 'data', 'val', 'show', 'hide', 'toggle', 'after', 'prepend',
		'remove', 'removeAttr', 'parent', 'each', 'filter', 'first'].forEach((f) => { n[f] = () => n; });
	return n;
}

// A bare control: as in Frappe, a value set by code is on the control, and its change runs, a little later.
function makeControl({ df }) {
	const c = { df, value: df.fieldtype === 'Check' ? 0 : '', $input: node(), $wrapper: node() };
	c.get_value = () => c.value;
	c.set_value = async (v) => {
		await null;
		c.value = v;
		await null;
		const changed = df.change || df.onchange;
		if (changed) changed.call(c);
	};
	['refresh', 'set_focus', 'set_description'].forEach((f) => { c[f] = () => {}; });
	return c;
}

// openPage('receive_goods', 'ReceiveGoodsApp') -> { app, desk }; openDesk() is the desk alone.
// desk.auto[method]: answers that call at once. Every other call waits in desk.pending until the test takes it
// (desk.take(/method/)) and answers with reply(message) or fail().
function openDesk({ auto = {}, ffl = {} } = {}) {
	const desk = { auto, pending: [], calls: [], messages: [], dialogs: [] };
	desk.take = (re) => {
		const at = desk.pending.findIndex((p) => re.test(p.method));
		return at < 0 ? null : desk.pending.splice(at, 1)[0];
	};
	desk.count = (re) => desk.pending.filter((p) => re.test(p.method)).length;
	const call = (opts) => new Promise((resolve, reject) => {
		const method = opts.method;
		desk.calls.push({ method, args: opts.args, freeze: !!opts.freeze });
		const reply = async (message) => {
			const r = { message };
			if (opts.callback) opts.callback(r);
			if (opts.always) opts.always(r);
			resolve(r);
			await tick();
		};
		// `silent`: Frappe leaves the error callback out for a deadlock or a lost session; only the promise says so.
		const fail = async (silent) => {
			if (opts.always) opts.always(null);
			if (opts.error && !silent) opts.error();
			reject(new Error(`${method} failed`));
			await tick();
		};
		if (auto[method]) setTimeout(() => reply(auto[method](opts.args || {})), 0);
		else desk.pending.push({ method, args: opts.args || {}, reply, fail });
	});
	// A page that ignores the promise must not end the test run: browsers only log it.
	const quietCall = (opts) => { const p = call(opts); p.catch(() => {}); return p; };
	const say = (kind) => (m) => { desk.messages.push(`${kind}: ${(m && m.message) || m}`); };
	class Dialog {
		constructor(config) {
			this.config = config;
			this.$wrapper = node();
			this.$body = node();
			this.fields_dict = {};
			(config.fields || []).forEach((f) => { this.fields_dict[f.fieldname] = { $wrapper: node(), df: f }; });
			desk.dialogs.push(this);
		}
		show() { this.display = true; }
		hide() { this.display = false; }
		get_primary_btn() { return this.$wrapper.find('primary'); }
		get_secondary_btn() { return this.$wrapper.find('secondary'); }
		get_value() { return null; }
	}
	const frappe = {
		pages: new Proxy({}, { get: (t, k) => (t[k] = t[k] || {}) }),
		boot: {}, route_options: null, get_route: () => [], set_route() {},
		ui: { form: { make_control: makeControl }, Dialog, TabButtons: class { constructor(opts) { Object.assign(this, opts); this.$el = node(); } set_value() {} } },
		utils: { escape_html: (v) => String(v == null ? '' : v), icon: () => '' },
		datetime: { now_date: () => '2026-01-02', get_today: () => '2026-01-02', str_to_user: (d) => d, prettyDate: (d) => d },
		format: (v) => String(v),
		call: quietCall,
		xcall: (method, args) => call({ method, args }).then((r) => r.message),
		db: {
			get_single_value: async () => 20,
			get_value: (doctype, name) => quietCall({ method: `get_value ${doctype}`, args: { name } }),
		},
		show_alert: say('alert'), msgprint: say('msgprint'), confirm: say('confirm'),
	};
	Object.assign(globalThis, {
		frappe, window: globalThis, $: (what) => (typeof what === 'string' ? node(what) : what),
		__: (s, args) => (args ? s.replace(/\{(\d+)\}/g, (m, i) => args[+i]) : s),
		flt: (v, p) => { const n = parseFloat(v) || 0; return p == null ? n : Number(n.toFixed(p)); },
		cint: (v) => parseInt(v, 10) || 0,
		format_currency: (v) => `$${(parseFloat(v) || 0).toFixed(2)}`,
		moment: (v) => ({ format: () => String(v) }),
		ffl: {
			count: (n, one, many) => `${n} ${n === 1 ? one : many}`,
			FirearmItemPicker: class { constructor(opts) { Object.assign(this, opts); desk.picker = this; } close() {} },
			FIREARM_TYPE_OPTIONS: '', loadSelectOptions() {}, showNoSerialNames() {},
			confirmTypedSerials: async () => [], confirmNoSerial: async () => true,
			priceApproval: { forOrder: async () => true },
			...ffl,
		},
	});
	return desk;
}

async function openPage(page, className, opts) {
	const desk = openDesk(opts);
	const App = require(path.join(PAGES, page, `${page}.js`))[className];
	const app = new App({ body: node(), set_secondary_action() {} });
	await tick();
	const $submit = app.$body.find('#btn-submit');
	return { app, desk, submit: () => $submit.click(), ready: () => $submit.prop('disabled') === false,
		readiness: () => app.$body.find('#readiness').text() };
}

module.exports = { openPage, openDesk, node, makeControl, tick };
