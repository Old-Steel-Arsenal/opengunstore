'use strict';
// The Sales Report's own cell formatter, called the way the datatable calls it. The report registers
// itself only where `frappe` exists, so the stub goes in before the require.
const test = require('node:test');
const assert = require('node:assert');

let view = 'Order';
global.__ = (s) => s;
global.flt = (v) => Number(v) || 0;
global.frappe = {
	query_reports: {},
	datetime: { month_start: () => '2026-07-01', get_today: () => '2026-07-15' },
	utils: { escape_html: (s) => String(s) },
	query_report: { get_filter_value: () => view },
};
require('../../ffl_core/report/sales_report/sales_report.js');
const { formatter } = global.frappe.query_reports['Sales Report'];

const MARK = 'on another sale';
function cell(fieldname, row) {
	return formatter(row[fieldname], row, { fieldname }, row, (v) => String(v ?? ''));
}

for (const v of ['Order', 'Order Detail']) {
	test(`${v}: the Order Ref of a gun sold twice still renders`, () => {
		view = v;
		const row = { row_kind: 'order', order_ref: '2134', serials: 'SN1', double_sale: true };
		assert.strictEqual(cell('order_ref', row), '#2134');
		assert.strictEqual(cell('order_ref', { ...row, order_ref: '' }), '<span class="text-muted">—</span>');
	});
}

test('Order: the Serial cell carries the sold-twice mark, once on the row', () => {
	view = 'Order';
	const row = { order_ref: '2134', serials: 'SN1', double_sale: true };
	assert.ok(cell('serials', row).includes(MARK));
	assert.ok(!cell('serials', { ...row, double_sale: false }).includes(MARK));
});
