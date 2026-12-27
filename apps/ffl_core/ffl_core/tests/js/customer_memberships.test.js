'use strict';
// Cancel a membership (Customer form and the Memberships page): the dialog offers the endings the server can carry out.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const vm = require('node:vm');
const { makeDesk } = require('./register_harness.js');

const SOURCE = fs.readFileSync(require.resolve('../../public/js/customer_memberships.js'), 'utf8');

// Opens Cancel on *m* on 2026-12-26; submit(values) presses the button and answers what the server was sent.
function cancelDialog(m) {
	const { sandbox, seen } = makeDesk();
	sandbox.frappe.ui.form = { on() {} };
	sandbox.frappe.datetime = { get_today: () => '2026-12-26', str_to_user: (d) => d };
	vm.runInNewContext(SOURCE, sandbox);
	sandbox.ffl.memberships.act('cancel', { customer: 'C1', refresh() {} }, { name: 'MEM-1', plan: 'Gold', ...m });
	const [d] = seen.dialogs;
	const field = (name) => d.config.fields.find((f) => f.fieldname === name);
	return {
		names: Array.from(d.config.fields, (f) => f.fieldname),
		ends: field('when') ? Array.from(field('when').options, (o) => o.value) : null,
		field,
		submit: async (values) => {
			await d.config.primary_action({ reason: 'moved', ...values });
			const { membership, reason, ...how } = seen.calls[0].args;
			return how;
		},
	};
}

test('a running membership ends with its paid period, or today', async () => {
	const d = cancelDialog({ status: 'Active', current_period_end: '2026-12-26', can_refund: true });
	assert.deepStrictEqual(d.names, ['reason', 'end_now', 'refund_amount']);
	assert.deepStrictEqual(await d.submit({ end_now: 0 }), { end_now: 0 });
	assert.deepStrictEqual(await cancelDialog({ status: 'Active', current_period_end: '2027-01-14', can_refund: true })
		.submit({ end_now: 1, refund_amount: 5 }), { end_now: 1, refund_amount: 5 });
});

test('with the paid period over it can only end today', async () => {
	for (const status of ['Suspended', 'Past Due']) {
		const d = cancelDialog({ status, current_period_end: '2026-12-06', can_refund: false });
		assert.deepStrictEqual(d.names, ['reason'], status);
		assert.deepStrictEqual(await d.submit({}), { end_now: 1, refund_amount: 0 });
	}
	// A fee paid for the whole term still runs: what is given back is decided now.
	const fee = cancelDialog({ status: 'Suspended', current_period_end: '2026-12-06', can_refund: true, committed: true, term_end: '2027-06-18' });
	assert.deepStrictEqual(fee.names, ['reason', 'refund_amount']);
	assert.ok(fee.field('refund_amount').reqd);
	assert.deepStrictEqual(await fee.submit({ refund_amount: 20 }), { end_now: 1, refund_amount: 20 });
});

test('a commitment runs to its term end, to a paid period that is not over, or ends today', async () => {
	const m = { status: 'Active', committed: true, term_end: '2027-06-18', current_period_end: '2027-01-18', can_refund: true };
	assert.deepStrictEqual(cancelDialog(m).ends, ['term_end', 'period_end', 'now']);
	const late = { ...m, status: 'Past Due', current_period_end: '2026-12-18', can_refund: false };
	assert.deepStrictEqual(cancelDialog(late).ends, ['term_end', 'now']);
	assert.deepStrictEqual(await cancelDialog(late).submit({ when: 'term_end' }), { when: 'term_end' });
	assert.deepStrictEqual(await cancelDialog(late).submit({ when: 'now' }), { when: 'now', refund_amount: 0 });
});
