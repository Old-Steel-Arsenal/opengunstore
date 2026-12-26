'use strict';
// The page's answer to "Check FastBound differences", driven through the handler it registers.
const test = require('node:test');
const assert = require('node:assert');

let shown;
let onDone;
global.__ = (s, args = []) => s.replace(/\{(\d)\}/g, (_m, i) => args[i]);
global.frappe = {
	query_reports: {},
	utils: { escape_html: (s) => String(s).replace(/</g, '&lt;'), get_form_link: (_doctype, name) => name },
	msgprint: (m) => { shown = m; },
	realtime: { off: () => {}, on: (event, fn) => { if (event === 'fb_diff_scan_done') onDone = fn; } },
};
global.ffl = { count: (n, one, many) => `${n} ${n === 1 ? one : many}` };
require('../../ffl_core/report/firearms_in_stock/firearms_in_stock.js');
global.$ = () => ({ on: () => ({}), off: () => ({ on: () => ({}) }) });
// Opens the report as someone with these roles: the buttons on its toolbar.
function toolbar(...roles) {
	const labels = [];
	global.frappe.user = { has_role: (any) => [].concat(any).some((r) => roles.includes(r)) };
	global.frappe.query_reports['Firearms In Stock'].onload({ page: { add_inner_button: (label) => { labels.push(label); }, main: global.$() } });
	return labels;
}
toolbar('Stock Manager');

test('Sync Bound Book is offered to the roles the server lets run it, the check to everyone on the report', () => {
	for (const role of ['Sales Manager', 'Stock Manager', 'System Manager']) {
		assert.deepStrictEqual(toolbar(role), ['Sync Bound Book', 'Check FastBound differences'], role);
	}
	assert.deepStrictEqual(toolbar('Stock User'), ['Check FastBound differences']);
});

test('every gun answered and none stands out: a match', () => {
	onDone({ divergent: [], issues: [], checked: 3, total: 3, error: '' });
	assert.strictEqual(shown.indicator, 'green');
});

test('a scan FastBound cut short is not a match', () => {
	onDone({ divergent: [], issues: [], checked: 0, total: 800, error: 'GET Items/1: 401 <no>' });
	assert.strictEqual(shown.indicator, 'orange');
	assert.match(shown.message, /Checked 0 of 800 guns/);
	assert.match(shown.message, /401 &lt;no>/);
	assert.doesNotMatch(shown.message, /Sync with FastBound/);
});

test('guns to look at are listed with the reason', () => {
	onDone({ divergent: [], issues: [{ serial: 'SN1', note: 'disposed in FastBound' }], checked: 2, total: 2, error: '' });
	assert.strictEqual(shown.title, 'FastBound scan: 1 gun to check');
	assert.match(shown.message, /SN1.*disposed in FastBound/);
	assert.doesNotMatch(shown.message, /Run the scan again/);
});
