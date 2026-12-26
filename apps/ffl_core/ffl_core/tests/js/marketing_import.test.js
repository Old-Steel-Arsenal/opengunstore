'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(
	path.join(__dirname, '../../ffl_core/doctype/marketing_import/marketing_import.js'), 'utf8');
const IMPORT = 'ffl_core.api.marketing.import_contacts';
const LONGEST_REQUEST_LINE = 4094;   // gunicorn's default

// The import form over a stand-in `frappe`, its list of *emails* attached. `answer(opts)` answers a call
// ({message} or {status} for a refusal); a GET whose URL is too long never reaches it, as in production.
function open(emails, answer) {
	const page = { frozen: 0, freezes: 0, buttons: {}, calls: [], messages: [], alerts: [], route: null };
	const handlers = {};
	const frappe = {
		ui: { form: { on: (doctype, h) => { handlers[doctype] = h; } } },
		utils: { escape_html: (v) => v, csv_to_array: (text) => text.split('\n').map((line) => line.split(',')) },
		dom: { freeze: () => { page.frozen += 1; page.freezes += 1; }, unfreeze: () => { page.frozen -= 1; } },
		msgprint: (m) => page.messages.push(m),
		show_alert: (a) => page.alerts.push(a),
		set_route: (...route) => { page.route = route; return Promise.resolve(); },
		// As Frappe's: the promise fails with the response, which carries no message of its own.
		call: (opts) => {
			if (opts.freeze) frappe.dom.freeze();
			page.calls.push(opts);
			const url = `GET /api/method/${opts.method}?${new URLSearchParams(Object.entries(opts.args || {})
				.map(([k, v]) => [k, typeof v === 'string' ? v : JSON.stringify(v)]))} HTTP/1.1`;
			const out = opts.type === 'GET' && url.length > LONGEST_REQUEST_LINE ? { status: 400 } : answer(opts);
			const reply = new Promise((resolve, reject) => setImmediate(() => {
				if (opts.freeze) frappe.dom.unfreeze();
				if (out.status) { if (opts.error) opts.error(); reject({ status: out.status }); return; }
				if (opts.callback) opts.callback(out);
				resolve(out);
			}));
			reply.catch(() => {});
			return reply;
		},
		xcall: (method, args, type) => new Promise((resolve, reject) => {
			frappe.call({ method, args, type: type || 'POST', callback: (r) => resolve(r.message), error: (r) => reject(r?.message) });
		}),
		db: { get_list: (doctype, args) => new Promise((resolve) => {
			frappe.call({ method: 'frappe.desk.reportview.get_list', args: { doctype, ...args }, type: 'GET', callback: (r) => resolve(r.message) });
		}) },
	};
	const __ = (text, args) => (args || []).reduce((t, v, i) => t.replace('{' + i + '}', v), text);
	vm.runInNewContext(SOURCE, { frappe, __, format_number: String,
		fetch: () => Promise.resolve({ ok: true, text: () => Promise.resolve(['email', ...emails].join('\n')) }) });
	const wrapper = { empty: () => wrapper, html: () => wrapper, find: () => wrapper, on: () => wrapper };
	const frm = {
		doc: { csv_file: '/private/files/list.csv', agreed: 'No', tags: '' },
		disable_save: () => {}, set_intro: () => {},
		page: { set_title: () => {}, clear_indicator: () => {} },
		get_field: () => ({ $wrapper: wrapper }),
		clear_custom_buttons: () => { page.buttons = {}; },
		add_custom_button: (label, fn) => { page.buttons[label] = fn; },
	};
	handlers['Marketing Import'].refresh(frm);
	page.press = async (label) => {
		assert.ok(page.buttons[label], `no button ${label}: ${Object.keys(page.buttons)}`);
		page.buttons[label]();
		await new Promise((resolve) => setTimeout(resolve, 100));
	};
	return page;
}

const addresses = (n) => Array.from({ length: n }, (_, i) => `customer.number${i}@example.com`);

// The server over an empty list: every address is new.
function server(opts) {
	if (opts.method !== IMPORT) return { message: [] };
	return { message: { created: opts.args.contacts.length, existing: 0, kept_suppressed: 0, invalid: [] } };
}

test('a list of ordinary size is previewed and can be imported', async () => {
	const page = open(addresses(300), server);
	await page.press('Preview');
	assert.strictEqual(page.frozen, 0);
	assert.ok(page.buttons['Import 300 contacts']);
});

test('a preview that could not read who is on file lets go of the page and says so', async () => {
	const page = open(addresses(3), (opts) => (opts.method === IMPORT ? server(opts) : { status: 503 }));
	await page.press('Preview');
	assert.strictEqual(page.frozen, 0);
	assert.deepStrictEqual(page.messages, ['The list was not checked. Click Preview again.']);
	assert.ok(page.buttons.Preview);
});
