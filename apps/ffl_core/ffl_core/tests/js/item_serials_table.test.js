'use strict';
// The Item form's Serial Numbers table: Frappe reuses one form for every Item, so the answers for an item (or a view)
// that is no longer the one on screen are dropped. A click in the table changes the gun in that row.
const test = require('node:test');
const assert = require('node:assert');
const { tick, makeDesk, runBlock } = require('./register_harness.js');

// The Item form. open(name): the form shows that item now; lists[i]() lets the i-th serial list answer.
function itemForm() {
	const { sandbox } = makeDesk({ document: 'loading' });
	let refresh = null, shown = '';
	const lists = [];
	const node = { length: 0, find: () => node, filter: () => node, closest: () => node, css: () => node, off: () => node, on: () => node };
	const $wrapper = { ...node, html: (h) => { shown = h; }, off: () => $wrapper, on: () => $wrapper };
	sandbox.frappe.ui.form = { on: (dt, map) => { if (dt === 'Item') refresh = map.refresh; } };
	sandbox.frappe.xcall = async () => ({});
	sandbox.frappe.format = (v) => `$${v}`;
	sandbox.frappe.db.get_list = (_dt, { filters }) => new Promise((resolve) => lists.push(() => resolve(
		[{ name: `SER-OF-${filters.item_code}${filters.status ? '' : '-DISPOSED'}`, status: 'Active' }])));
	runBlock('(function setup4473PosHook() {', sandbox);
	const frm = { $wrapper: node, fields_dict: { firearm_serials_html: { $wrapper } }, trigger() {} };
	return { frm, lists, shown: () => shown,
		open(name, is_firearm = 1) { frm.doc = { name, is_firearm }; refresh(frm); },
		async answer(i) { lists[i](); await tick(5); } };
}

test('a slow list for the item left behind is not painted on the next item', async () => {
	const f = itemForm();
	f.open('A');
	f.open('B');
	await f.answer(1);
	assert.match(f.shown(), /SER-OF-B/);
	await f.answer(0);
	assert.match(f.shown(), /SER-OF-B/);
	assert.doesNotMatch(f.shown(), /SER-OF-A/);
});

test('Show disposed clicked while the first list loads: the first list does not replace it', async () => {
	const f = itemForm();
	f.open('A');
	f.frm._ffl_show_all_serials = true;
	f.open('A');
	await f.answer(1);
	await f.answer(0);
	assert.match(f.shown(), /SER-OF-A-DISPOSED/);
});

test('an item that is not a firearm drops the list of the one before it', async () => {
	const f = itemForm();
	f.open('A');
	const before = f.shown();
	f.open('HOLSTER', 0);
	await f.answer(0);
	assert.strictEqual(f.shown(), before);
});
