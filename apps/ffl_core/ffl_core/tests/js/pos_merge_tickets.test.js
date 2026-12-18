'use strict';
// POS Merge Orders: the button shows on a parked sale only, the picker never offers a ticket the
// server refused, and a merge sends the open ticket plus the picked ones, then reopens the kept one.
const test = require('node:test');
const assert = require('node:assert');
const m = require('../../public/js/pos_merge_tickets.js');

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
function env(calls, responses, picked) {
	return {
		call(o) { calls.push([o.method, o.args]); if (o.callback) o.callback({ message: responses[o.method] }); },
		esc, fmt: (v, c) => `${c} ${v}`, date: (d) => d, __: (s, a) => (a ? s.replace(/\{(\d+)\}/g, (_, i) => a[+i]) : s),
		alert: (msg) => calls.push(['alert', msg]),
		dialog: (o) => { calls.push(['dialog', o.canMerge]); if (picked) o.onMerge(picked); },
		reopen: (s, name) => calls.push(['reopen', name]),
	};
}

function Summary(doc) {
	return class {
		constructor() { this.doc = doc; this.handlers = {}; this.$summary_container = { on: (ev, sel, fn) => { this.handlers[sel] = fn; } }; }
		get_condition_btn_map() { return [{ condition: true, visible_btns: ['Edit Order', 'Delete Order'] }]; }
		bind_events() {}
	};
}

const DRAFT = { doctype: 'POS Invoice', docstatus: 0, is_return: 0, name: 'T-1' };

test('the button is on a parked sale only', () => {
	const btns = (map) => map.flatMap((x) => x.visible_btns);
	assert.ok(btns(m.withMergeButton([], DRAFT)).includes('Merge Orders'));
	for (const doc of [{ ...DRAFT, docstatus: 1 }, { ...DRAFT, is_return: 1 }, { ...DRAFT, doctype: 'Sales Invoice' }, null]) {
		assert.deepStrictEqual(m.withMergeButton([], doc), []);
	}
});

test('after a checkout the summary keeps its own buttons', () => {
	const S = Summary(DRAFT);
	m.applyPastOrderSummaryPatch(S, env([], {}));
	const s = new S();
	assert.ok(s.get_condition_btn_map(false).some((x) => x.visible_btns.includes('Merge Orders')));
	assert.ok(!s.get_condition_btn_map(true).some((x) => x.visible_btns.includes('Merge Orders')));
});

test('a refused ticket is shown disabled with its reason, escaped', () => {
	const html = m.pickerHtml([
		{ name: 'T-2', posting_date: '2026-12-01', grand_total: 10, currency: 'USD', reason: null },
		{ name: 'T-3', posting_date: '2026-12-02', grand_total: 20, currency: 'USD', reason: '<b>4473</b> done' },
	], env([], {}));
	assert.match(html, /value="T-2">/);
	assert.match(html, /value="T-3" disabled>/);
	assert.match(html, /&lt;b&gt;4473&lt;\/b&gt; done/);
});

test('merge sends the open ticket first and reopens the kept one', () => {
	const calls = [];
	const S = Summary(DRAFT);
	const e = env(calls, {
		[m.LIST_METHOD]: [{ name: 'T-2', reason: null }],
		[m.MERGE_METHOD]: { name: 'T-1', merged: ['T-2'] },
	}, ['T-2']);
	m.applyPastOrderSummaryPatch(S, e);
	const s = new S();
	s.bind_events();
	s.handlers['.merge-btn']();
	assert.deepStrictEqual(calls.find((c) => c[0] === m.MERGE_METHOD), [m.MERGE_METHOD, { invoices: ['T-1', 'T-2'] }]);
	assert.deepStrictEqual(calls[calls.length - 1], ['reopen', 'T-1']);
});
