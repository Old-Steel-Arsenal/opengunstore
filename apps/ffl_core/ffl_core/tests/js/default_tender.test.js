'use strict';
// The tender rows of the open sale while its cart is edited: ERPNext's own pre-fill of the default row follows the
// total, money a person entered or that is recorded on the order stays. Runs the bundle's fflEditOrderTenderGuard
// block over stand-ins for ERPNext v16's Payment.checkout and taxes_and_totals.set_default_payment.
const test = require('node:test');
const assert = require('node:assert');
const { makeDesk, runBlock } = require('./register_harness.js');

function register(doc) {
	const { sandbox } = makeDesk();
	const frm = { doc, set_default_payment: 1 };
	sandbox.erpnext.PointOfSale.Payment = class {
		constructor() { this.events = { get_frm: () => frm }; }
		checkout() { recompute(); }
		render_payment_mode_dom() {}
		update_totals_section() {}
	};
	// taxes_and_totals.js: the default row takes the whole total, every other row is zeroed.
	sandbox.erpnext.taxes_and_totals = class {
		constructor() { this.frm = frm; }
		set_default_payment(total) {
			if (!frm.set_default_payment) return;
			doc.payments.forEach((p) => { p.amount = p.default ? total : 0; });
		}
	};
	runBlock('(function fflEditOrderTenderGuard() {', sandbox);
	const totals = new sandbox.erpnext.taxes_and_totals();
	const payment = new sandbox.erpnext.PointOfSale.Payment();
	function recompute() { totals.set_default_payment(doc.grand_total); }
	return {
		ring(total) { doc.grand_total = total; recompute(); },
		checkout: () => payment.checkout(),
		type(mode, amount) { doc.payments.find((p) => p.mode_of_payment === mode).amount = amount; },
		tender: () => doc.payments.map((p) => p.amount),
	};
}

const sale = (extra) => ({ doctype: 'POS Invoice', grand_total: 0, payments: [
	{ mode_of_payment: 'Credit Card', default: 1, amount: 0 }, { mode_of_payment: 'Cash', default: 0, amount: 0 }], ...extra });

test('the card row follows the total when the cart is edited after Checkout', () => {
	const pos = register(sale());
	pos.ring(100);
	pos.checkout();
	pos.ring(60);
	pos.checkout();
	assert.deepStrictEqual(pos.tender(), [60, 0]);
	pos.ring(140);
	assert.deepStrictEqual(pos.tender(), [140, 0]);
});

test('a split the clerk typed survives a cart edit', () => {
	const pos = register(sale());
	pos.ring(100);
	pos.checkout();
	pos.type('Credit Card', 60);
	pos.type('Cash', 40);
	pos.ring(140);
	pos.checkout();
	assert.deepStrictEqual(pos.tender(), [60, 40]);
});

test('money recorded on a reopened order survives a cart edit made before Checkout', () => {
	for (const recorded of [{ ffl_cash_taken_at: '2026-01-02 03:04:05' }, { ffl_payment_held: 1 }, { card_charged_amount: 100 }]) {
		const doc = sale({ grand_total: 250, ...recorded });
		doc.payments[0].amount = 100;
		const pos = register(doc);
		pos.ring(290);
		assert.deepStrictEqual(pos.tender(), [100, 0], JSON.stringify(recorded));
	}
});

test('a web order\'s pickup ticket keeps its row, and a Desk Sales Invoice keeps ERPNext\'s pre-fill', () => {
	const web = sale({ woo_online_order: 'WOO-1' });
	web.payments = [{ mode_of_payment: 'WooCommerce', amount: 75 }];
	const ticket = register(web);
	ticket.ring(75);
	assert.deepStrictEqual(ticket.tender(), [75]);
	const desk = sale({ doctype: 'Sales Invoice' });
	desk.payments[1].amount = 40;
	const form = register(desk);
	form.ring(100);
	assert.deepStrictEqual(form.tender(), [100, 0]);
});
