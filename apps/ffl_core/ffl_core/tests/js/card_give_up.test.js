'use strict';
// Giving up on a card charge: the clerk presses Cancel, a poll fails, or the terminal does not answer in time. The
// server's answer to the cancel decides what the screen says and does, because an approval may have won the race.
const test = require('node:test');
const assert = require('node:assert');
const { makeFrm, makeDesk, runBlock, paymentScreen } = require('./register_harness.js');

const APPROVED = { ok: true, reconciled: true, status: 'COMPLETED', amount: 500, approval_code: 'A1' };
const CANCELLED = { ok: true, status: 'CANCELED' };
const DECLINED = { ok: false, reconciled: true, status: 'COMPLETED', error: 'Insufficient funds' };
const EXITS = ['cancel', 'lost', 'timeout'];

// What the terminal and the clerk do for each exit, as harness options. cancelled: the answer to the cancel call, or
// null for a cancel call that fails.
function scene(exit, cancelled) {
	const clock = { now: 0 };
	return {
		clock,
		opts: {
			onDialog(d) {
				if (d.config.title === 'Card payment') setTimeout(() => d.config.primary_action({ amount: 500 }), 0);
				if (exit === 'cancel' && d.config.title === 'Waiting for terminal') setTimeout(() => d.config.primary_action(), 8);
			},
			server(method) {
				if (/^charge/.test(method)) return { ok: true, instruction_id: 'I1', status: 'IN_PROGRESS' };
				if (/^poll/.test(method)) {
					if (exit === 'lost') throw new Error('network');
					if (exit === 'timeout') clock.now += 60000;
					return { ok: false, status: 'IN_PROGRESS' };
				}
				if (/^cancel/.test(method)) {
					if (!cancelled) throw new Error('network');
					return { ...cancelled };
				}
				return {};
			},
		},
	};
}

const useClock = (sandbox, clock) => { sandbox.Date = class extends Date { static now() { return clock.now; } }; };

async function completeOrder(exit, cancelled) {
	const { clock, opts } = scene(exit, cancelled);
	const frm = makeFrm({ name: 'POS-1', doctype: 'POS Invoice', customer: 'A', currency: 'USD', grand_total: 500, rounded_total: 500,
		paid_amount: 500, card_charges: [], items: [{ item_code: 'AMMO', rate: 500, amount: 500 }],
		payments: [{ mode_of_payment: 'Credit Card', amount: 500 }] });
	// The server settled the charge: the reload brings the captured card row.
	if (cancelled && cancelled.reconciled && cancelled.ok) {
		frm.on_reload = () => { frm.doc.card_charges = [{ status: 'CHARGED', amount: 500 }]; frm.doc.card_charged_amount = 500; };
	}
	const register = paymentScreen(frm, opts);
	useClock(register.sandbox, clock);
	await register.completeOrder();
	return { ...register, frm, cancels: () => register.seen.calls.filter((c) => c.method === 'cancel_pos_charge').length };
}

test('Complete Order: an approval that beat the clerk\'s Cancel is shown, and the sale waits for the clerk', async () => {
	const r = await completeOrder('cancel', APPROVED);
	assert.match(r.said(), /approved for \$500\.00 before the cancel/);
	assert.deepStrictEqual([r.cancels(), r.frm.reloads, r.seen.repaints, r.seen.submits], [1, 1, 1, 0]);
	// Pressed again: the card is on the order, so it completes without another charge.
	await r.completeOrder();
	assert.strictEqual(r.seen.submits, 1);
	assert.strictEqual(r.seen.calls.filter((c) => c.method === 'charge_pos_invoice').length, 1);
});

test('Complete Order: an approval found after lost contact or a timeout completes the sale', async () => {
	for (const exit of ['lost', 'timeout']) {
		const r = await completeOrder(exit, APPROVED);
		assert.strictEqual(r.said(), '', exit);
		assert.ok(r.seen.alerts.some((a) => /Approved/.test(a)), exit);
		assert.deepStrictEqual([r.cancels(), r.frm.reloads, r.seen.submits], [1, 1, 1], exit);
	}
});

test('Complete Order: "cancelled" is said only after the server cancelled the charge', async () => {
	for (const exit of EXITS) {
		const plain = await completeOrder(exit, CANCELLED);
		if (exit === 'cancel') assert.strictEqual(plain.said(), '');
		else assert.match(plain.said(), /was cancelled/, exit);
		assert.strictEqual(plain.seen.submits, 0);

		const live = await completeOrder(exit, null);
		assert.match(live.said(), /may still be on the terminal/, exit);
		assert.doesNotMatch(live.said(), /was cancelled/, exit);
		assert.strictEqual(live.seen.submits, 0);

		const declined = await completeOrder(exit, DECLINED);
		assert.match(declined.said(), /Insufficient funds/, exit);
		assert.doesNotMatch(declined.said(), /was cancelled/, exit);
		assert.deepStrictEqual([declined.frm.reloads, declined.seen.submits], [1, 0], exit);
	}
});

// ---- the same exits on a charge against a counter order (Create Order, Pending Order, memberships) ----

async function chargeInvoice(exit, cancelled) {
	const { clock, opts } = scene(exit, cancelled);
	const desk = makeDesk(opts);
	desk.sandbox.location = { hash: '', pathname: '/app/create-order' };
	runBlock('(function setupCardPosHook() {', desk.sandbox);
	useClock(desk.sandbox, clock);
	return { ...desk, res: await desk.sandbox.ffl.chargeSalesInvoice('SI-1', 500) };
}

test('a counter order: an approval that won the race is reported as paid, the server has booked it', async () => {
	for (const exit of EXITS) {
		const { res, seen, said } = await chargeInvoice(exit, { ...APPROVED, paid: true, outstanding: 0 });
		assert.deepStrictEqual([res.ok, res.paid, res.skip], [true, true, false], exit);
		assert.strictEqual(said(), '', exit);
		assert.ok(seen.alerts.some((a) => (exit === 'cancel' ? /approved for \$500\.00 before the cancel/ : /Approved/).test(a)), exit);
	}
});

test('a counter order: not charged, and "cancelled" only when it was', async () => {
	for (const exit of EXITS) {
		const plain = await chargeInvoice(exit, CANCELLED);
		assert.strictEqual(plain.res.ok, false, exit);
		if (exit === 'cancel') assert.strictEqual(plain.said(), '');
		else assert.match(plain.said(), /was cancelled/, exit);
		const live = await chargeInvoice(exit, null);
		assert.strictEqual(live.res.ok, false, exit);
		assert.match(live.said(), /may still be on the terminal/, exit);
		const declined = await chargeInvoice(exit, DECLINED);
		assert.strictEqual(declined.res.ok, false, exit);
		assert.match(declined.said(), /Insufficient funds/, exit);
	}
});
