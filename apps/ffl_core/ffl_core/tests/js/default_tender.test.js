'use strict';
// The tender rows of the open sale while its cart is edited: ERPNext's own pre-fill of the default row follows the
// total, money a person entered or that is recorded on the order stays. Runs the bundle's fflEditOrderTenderGuard
// block over stand-ins for ERPNext v16's Payment.checkout and taxes_and_totals.set_default_payment.
const test = require('node:test');
const assert = require('node:assert');
const { kernel, makeDesk, makeFrm, runBlock } = require('./register_harness.js');

function register(doc, { desk = false } = {}) {
	const { sandbox } = makeDesk();
	const frm = { doc, set_default_payment: 1 };
	if (!desk) sandbox.cur_pos = { frm };
	sandbox.erpnext.PointOfSale.Payment = class {
		constructor() { this.events = { get_frm: () => frm }; }
		checkout() { recompute(); }
		render_payment_mode_dom() {}
		update_totals_section() {}
	};
	// taxes_and_totals.js: the default row takes the whole total, every other row is zeroed. An amount that was typed
	// recomputes too, with update_paid_amount false.
	sandbox.erpnext.taxes_and_totals = class {
		constructor() { this.frm = frm; }
		set_default_payment(total, update_paid_amount) {
			if (!frm.set_default_payment || update_paid_amount === false) return;
			doc.payments.forEach((p) => { p.amount = p.default ? total : 0; });
		}
	};
	runBlock('(function fflEditOrderTenderGuard() {', sandbox);
	const totals = new sandbox.erpnext.taxes_and_totals();
	const payment = new sandbox.erpnext.PointOfSale.Payment();
	function recompute(update_paid_amount) { totals.set_default_payment(doc.grand_total - (doc.loyalty_amount || 0), update_paid_amount); }
	return {
		doc,
		ring(total) { doc.grand_total = total; recompute(); },
		redeem(points) { doc.loyalty_amount = points; recompute(); },
		checkout: () => payment.checkout(),
		type(mode, amount) { doc.payments.find((p) => p.mode_of_payment === mode).amount = amount; recompute(false); },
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

test('an amount typed on the default row survives a cart edit, a part of the total or more than it', () => {
	for (const typed of [60, 120]) {
		const pos = register(sale());
		pos.ring(100);
		pos.checkout();
		pos.type('Credit Card', typed);
		pos.ring(140);
		assert.deepStrictEqual(pos.tender(), [typed, 0]);
		pos.checkout();
		// Also once the total has passed through the typed amount.
		pos.ring(typed);
		pos.ring(150);
		assert.deepStrictEqual(pos.tender(), [typed, 0]);
		// Cleared: the next recompute fills it in again.
		pos.type('Credit Card', 0);
		pos.ring(160);
		assert.deepStrictEqual(pos.tender(), [160, 0]);
	}
});

test('the pre-fill follows the total less redeemed points, and a total the server changed on save', () => {
	const pos = register(sale());
	pos.ring(100);
	pos.checkout();
	pos.redeem(20);
	assert.deepStrictEqual(pos.tender(), [80, 0]);
	pos.ring(140);
	pos.checkout();
	pos.ring(150);
	assert.deepStrictEqual(pos.tender(), [130, 0]);
	const repriced = register(sale());
	repriced.ring(100);
	repriced.doc.grand_total = 90;
	repriced.checkout();
	assert.deepStrictEqual(repriced.tender(), [90, 0]);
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

test('a web order\'s pickup ticket keeps its row, and a form in the Desk keeps ERPNext\'s pre-fill', () => {
	const web = sale({ woo_online_order: 'WOO-1' });
	web.payments = [{ mode_of_payment: 'WooCommerce', amount: 75 }];
	const ticket = register(web);
	ticket.ring(75);
	assert.deepStrictEqual(ticket.tender(), [75]);
	const desk = sale({ doctype: 'Sales Invoice' });
	desk.payments[1].amount = 40;
	const form = register(desk, { desk: true });
	form.ring(100);
	assert.deepStrictEqual(form.tender(), [100, 0]);
	// A stored draft ticket opened in the Desk, where nothing says what filled its row.
	const draft = sale({ name: 'POS-9', grand_total: 100 });
	draft.payments[0].amount = 100;
	const ticketForm = register(draft, { desk: true });
	ticketForm.ring(140);
	assert.deepStrictEqual(ticketForm.tender(), [140, 0]);
});

// ---- a saved draft opened again after its total grew on the server (two tickets merged into one) ----

// A default row filled for the 100 the ticket came to, on a ticket that comes to 150 now.
const grown = (extra) => {
	const doc = sale({ name: 'POS-9', customer: 'A', items: [], grand_total: 150, paid_amount: 100, ...extra });
	doc.payments[0].amount = 100;
	return doc;
};
// ERPNext's reset_mode_of_payments: the profile's rows, all at zero.
const resetRows = (doc) => async (method) => {
	assert.strictEqual(method, 'reset_mode_of_payments');
	doc.payments.forEach((p) => { p.amount = 0; });
};
const REOPEN = {
	async 'Recent Orders, Edit'(doc) {
		const done = async () => {};
		const pos = { make_invoice_frm: done, sync_draft_invoice_to_frm: done, toggle_components: done,
			cart: { load_invoice() {} }, frm: { doc, refresh: done, call: resetRows(doc) } };
		for (const step of kernel.editOrderResumeSteps(pos, 'POS Invoice', doc.name)) await step();
	},
	async 'a draft loaded into the cart'(doc) {
		const { sandbox } = makeDesk({ document: 'loading' });
		const frm = Object.assign(makeFrm(doc), { refresh: async () => {}, call: resetRows(doc) });
		sandbox.cur_pos = { frm, cart: { load_invoice() {} }, sync_draft_invoice_to_frm: async () => {}, toggle_components() {} };
		runBlock("(function () {\n\t'use strict';\n\n\t// --- 1. Default-landing", sandbox);
		assert.strictEqual(await sandbox.ffl.gunsmithRegister.complete({ name: 'GWO-1', drafts: { pickup: doc.name } }), true);
	},
};

for (const [how, reopen] of Object.entries(REOPEN)) {
	test(`${how}: the pre-fill of the old total is not kept as a part payment`, async () => {
		const doc = grown();
		await reopen(doc);
		const pos = register(doc);
		pos.checkout();
		assert.deepStrictEqual(pos.tender(), [150, 0]);
	});

	test(`${how}: a part typed on the default row stays a part payment`, async () => {
		// The register's own figure from its last edit, 40 still owed. The server has added a fee since.
		const doc = grown({ grand_total: 110, paid_amount: 60, outstanding_amount: 40 });
		doc.payments[0].amount = 60;
		await reopen(doc);
		const pos = register(doc);
		pos.checkout();
		assert.deepStrictEqual(pos.tender(), [60, 0]);
	});

	test(`${how}: money entered or recorded on the draft stays`, async () => {
		for (const kept of [{ ffl_cash_taken_at: '2026-01-02 03:04:05' }, { card_charged_amount: 100 }, { ffl_payment_held: 1 }, { is_return: 1 }]) {
			const doc = grown(kept);
			await reopen(doc);
			assert.strictEqual(doc.payments[0].amount, 100, JSON.stringify(kept));
		}
		const referenced = grown();
		referenced.payments[0].reference_no = 'APPROVAL-1';
		await reopen(referenced);
		assert.strictEqual(referenced.payments[0].amount, 100);
		const split = grown();
		split.payments[1].amount = 50;
		await reopen(split);
		assert.deepStrictEqual(split.payments.map((p) => p.amount), [100, 50]);
	});
}
