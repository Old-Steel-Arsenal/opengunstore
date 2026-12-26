'use strict';
// "This Week" covers the same days in Inventory Receipts as in the Sales Report, whose week starts on Monday.
const test = require('node:test');
const assert = require('node:assert');
const { sr_preset_range } = require('../../ffl_core/report/sales_report/sales_report.js');

let today = '2026-12-21';
let set;
const iso = (d) => d.toISOString().slice(0, 10);
global.__ = (s) => s;
global.frappe = {
	query_reports: {},
	datetime: {
		get_today: () => today,
		month_start: () => `${today.slice(0, 8)}01`,
		week_start: () => { const d = new Date(`${today}T00:00:00Z`); d.setUTCDate(d.getUTCDate() - d.getUTCDay()); return iso(d); },
		str_to_obj: (s) => new Date(`${s}T00:00:00`),
		add_days: (s, n) => { const d = new Date(`${s}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return iso(d); },
	},
	query_report: { get_filter_value: () => 'This Week', set_filter_value: (values) => { set = values; } },
};
require('../../ffl_core/report/inventory_receipts/inventory_receipts.js');
const preset = global.frappe.query_reports['Inventory Receipts'].filters.find((f) => f.fieldname === 'period_preset');

test('This Week starts on the same day as in the Sales Report, on every day of the week', () => {
	for (let day = 21; day <= 28; day++) {
		today = `2026-12-${day}`;
		preset.on_change();
		const week = sr_preset_range('This Week', today);
		assert.deepStrictEqual(set, { from_date: week.from, to_date: week.to }, today);
	}
});
