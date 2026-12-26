'use strict';
// Complete Order asks the server several things before it shows anything, so a second press lands on a run already
// under way: it joins that run instead of starting another.
const test = require('node:test');
const assert = require('node:assert');
const { tick, makeFrm, paymentScreen } = require('./register_harness.js');

const sale = (mode, amount = 100) => makeFrm({ name: 'POS-1', doctype: 'POS Invoice', customer: 'A', currency: 'USD',
	grand_total: 100, rounded_total: 100, paid_amount: amount, card_charges: [],
	items: [{ item_code: 'AMMO', rate: 100, amount: 100 }], payments: [{ mode_of_payment: mode, amount }] });

test('a double press asks to submit a cash sale once', async () => {
	const { completeOrder, seen } = paymentScreen(sale('Cash'));
	await Promise.all([completeOrder(), completeOrder()]);
	assert.strictEqual(seen.submits, 1);
	await completeOrder();
	assert.strictEqual(seen.submits, 2, 'the box was closed: the button works again');
});

test('a double press opens one card dialog, and pressing again after it was closed opens it again', async () => {
	const { completeOrder, seen } = paymentScreen(sale('Credit Card'));
	const run = completeOrder();
	completeOrder();
	await tick(20);
	assert.deepStrictEqual(seen.dialogs.map((d) => d.config.title), ['Card payment']);
	seen.dialogs[0].hide();
	await run;
	completeOrder();
	await tick(20);
	assert.strictEqual(seen.dialogs.length, 2);
});

test('a double press asks for the Zelle number once', async () => {
	const frm = sale('Zelle');
	const { completeOrder, seen } = paymentScreen(frm);
	const run = completeOrder();
	completeOrder();
	await tick(20);
	seen.dialogs.forEach((d) => d.config.primary_action({ txn: 'Z123' }));
	await run;
	assert.deepStrictEqual([frm.doc.payments[0].reference_no, seen.submits], ['Z123', 1]);
});

test('the button works again after a run that failed', async () => {
	let down = true;
	const { completeOrder, seen, sandbox } = paymentScreen(sale('Cash'));
	sandbox.ffl.memberPrices = { sync: async () => { if (down) throw new Error('no answer'); return {}; } };
	await assert.rejects(completeOrder());
	down = false;
	await completeOrder();
	assert.strictEqual(seen.submits, 1);
});
