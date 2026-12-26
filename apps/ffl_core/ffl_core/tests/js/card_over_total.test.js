'use strict';
// A card row larger than the order: typed for an earlier total, declined, then an item came off. No card is charged for
// it, on whichever way the clerk came back to the payment screen.
const test = require('node:test');
const assert = require('node:assert');
const { tick, makeFrm, paymentScreen } = require('./register_harness.js');

const order = (card, total, extra) => makeFrm({ name: 'POS-1', doctype: 'POS Invoice', customer: 'A', currency: 'USD', grand_total: total,
	rounded_total: total, paid_amount: card, card_charges: [], items: [{ item_code: 'AMMO', rate: total, amount: total }],
	payments: [{ mode_of_payment: 'Cash', default: 1, amount: 0 }, { mode_of_payment: 'Credit Card', amount: card }], ...extra });

// Complete Order, up to the box that asks what to charge; false when it did not open.
async function chargeBox(frm) {
	const screen = paymentScreen(frm);
	screen.completeOrder();
	await tick(20);
	assert.strictEqual(screen.seen.submits, 0);
	assert.ok(!screen.seen.calls.some((c) => c.method === 'charge_pos_invoice'));
	return [screen.seen.dialogs.some((d) => d.config.title === 'Card payment'), screen.said()];
}

test('a card amount above the order total is not charged, and the clerk is told what to do', async () => {
	const [opened, said] = await chargeBox(order(100, 60));
	assert.strictEqual(opened, false);
	assert.match(said, /Card amount too high: .*\$100\.00.*\$60\.00/);
	// Nor the rest of it, after one card of a split was taken.
	const split = await chargeBox(order(100, 80, { card_charges: [{ status: 'CHARGED', amount: 40 }], card_charged_amount: 40 }));
	assert.strictEqual(split[0], false);
	assert.match(split[1], /Card amount too high/);
});

test('a card for the order total or a part of it is charged as before', async () => {
	assert.deepStrictEqual(await chargeBox(order(60, 60)), [true, '']);
	assert.deepStrictEqual(await chargeBox(order(40, 60)), [true, '']);
	// 60.40 rounded to 60 by the POS Profile, and 60.40 with 0.40 written off.
	assert.deepStrictEqual(await chargeBox(order(60, 60, { grand_total: 60.4 })), [true, '']);
	assert.deepStrictEqual(await chargeBox(order(60, 60.4, { write_off_amount: 0.4 })), [true, '']);
});

test('card money already taken is never asked for again, whatever the total became', async () => {
	const { completeOrder, seen, said } = paymentScreen(order(100, 60, { card_charges: [{ status: 'CHARGED', amount: 100 }], card_charged_amount: 100 }));
	await completeOrder();
	assert.deepStrictEqual([seen.dialogs.length, seen.submits, said()], [0, 1, '']);
});
