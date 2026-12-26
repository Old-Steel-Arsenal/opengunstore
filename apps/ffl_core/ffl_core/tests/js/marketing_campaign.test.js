'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const FOLDER = path.join(__dirname, '../../ffl_core/doctype/marketing_campaign');
const REASON = 'Email Account Marketing does not send mail: enable Outgoing on it.';
const __ = (text, args) => (args || []).reduce((t, v, i) => t.replace('{' + i + '}', v), text);
const settled = () => new Promise((resolve) => setTimeout(resolve, 20));

// A page element that keeps the html put into it and answers everything else with itself.
function element() {
	const el = { text: '' };
	const proxy = new Proxy(el, { get: (target, key) => {
		if (key === 'shown') return target.text;
		if (key === 'then' || typeof key === 'symbol') return undefined;
		if (key === 'html') return (value) => { target.text = value; return proxy; };
		if (key === 'empty') return () => { target.text = ''; return proxy; };
		return () => proxy;
	} });
	return proxy;
}

function world() {
	const handlers = {};
	const frappe = {
		ui: { form: {
			on: (doctype, h) => { handlers[doctype] = h; },
			make_control: () => ({ $wrapper: element(), $input: element(), df: {}, set_value: () => Promise.resolve(), get_value: () => '', refresh: () => {} }),
		} },
		utils: { escape_html: (v) => v, get_random: () => 'x' },
		user: { has_role: () => true },
		boot: {},
		listview_settings: {},
		db: { get_list: () => Promise.resolve([]) },
		call: () => Promise.resolve({ message: { stats: { sent: 0, remaining: 3 } } }),
	};
	const sandbox = { frappe, __, format_number: String, setTimeout, clearTimeout, $: element,
		moment: (value) => ({ format: () => String(value), isSame: () => true }) };
	return { handlers, frappe, sandbox };
}

// The html of the form's *field* for a campaign with *doc*'s values.
async function form(doc, field) {
	const { handlers, sandbox } = world();
	vm.runInNewContext(fs.readFileSync(path.join(FOLDER, 'marketing_campaign.js'), 'utf8'), sandbox);
	const fields = {};
	const frm = {
		doc: { name: 'spring', template: 'spring', include_tags: 'vip', variables: '{}', ...doc },
		get_field: (name) => { fields[name] = fields[name] || { $wrapper: element() }; return fields[name]; },
		dashboard: { clear_headline: () => {} },
		is_new: () => false, is_dirty: () => false, disable_form: () => {}, toggle_display: () => {}, set_df_property: () => {},
		clear_custom_buttons: () => {}, remove_custom_button: () => {}, add_custom_button: () => {},
	};
	handlers['Marketing Campaign'].refresh(frm);
	await settled();
	clearTimeout(frm.mkt_poll);
	return fields[field].$wrapper.shown;
}

test('a campaign that is held or missed its time says why on its form', async () => {
	const at = '2026-11-28 18:00:00';
	assert.ok((await form({ status: 'Scheduled', scheduled_at: at, last_error: REASON }, 'results_html')).includes(REASON));
	assert.ok((await form({ status: 'Sending', started_at: at, last_error: REASON }, 'results_html')).includes(REASON));
	assert.ok((await form({ status: 'Paused', started_at: at, last_error: REASON }, 'results_html')).includes(REASON));
	assert.ok((await form({ status: 'Draft', scheduled_at: at, last_error: REASON }, 'when_html')).includes(REASON));
});

test('a campaign with nothing wrong shows no error', async () => {
	for (const [status, field] of [['Scheduled', 'results_html'], ['Sending', 'results_html'], ['Draft', 'when_html']]) {
		assert.ok(!(await form({ status, scheduled_at: '2026-11-28 18:00:00' }, field)).includes('text-danger'), status);
	}
});

test('the list marks a campaign that is held or missed its time, and not one that is over', async () => {
	const { frappe, sandbox } = world();
	for (const [status, marked] of [['Draft', true], ['Scheduled', true], ['Sending', true], ['Paused', true], ['Cancelled', false]]) {
		frappe.call = () => Promise.resolve({ message: [{ campaign: 'spring', status, last_error: REASON, stats: {} }] });
		vm.runInNewContext(fs.readFileSync(path.join(FOLDER, 'marketing_campaign_list.js'), 'utf8'), sandbox);
		const numbers = element();
		const row = { find: (selector) => (selector === '.mkt-numbers' ? numbers : { first: () => ({ attr: () => 'spring' }) }) };
		sandbox.$ = () => row;
		const result = { find: (selector) => ({ each: (fn) => { if (selector === '.list-row-container') fn.call({}); } }) };
		frappe.listview_settings['Marketing Campaign'].refresh({ data: [{ name: 'spring' }], $result: result, page: { set_primary_action: () => {} } });
		await settled();
		assert.strictEqual(numbers.shown.includes(REASON), marked, status);
	}
});
