'use strict';
// A draft save the server refuses. Frappe's frm.save() resolves anyway, or never settles, so the register asks
// ffl.saveDraft (pos_tender_guard.js) whether the draft was stored. When it was not, the sale in the cart stays, no
// "saved" message shows and no card is charged.
const test = require('node:test');
const assert = require('node:assert');
const { kernel, tick, makeFrm, makeDesk, runBlock, paymentScreen } = require('./register_harness.js');

const NOT_STORED = ['refused', 'offline', 'stuck'];

const settled = (p) => Promise.race([p, tick(200).then(() => 'never settled')]);

test('saveDraft says whether the draft was stored, and always answers', async () => {
	assert.strictEqual(await settled(kernel.saveDraft(makeFrm({ __islocal: 1, __unsaved: 1 }))), true);
	for (const answer of NOT_STORED) {
		assert.strictEqual(await settled(kernel.saveDraft(makeFrm({ __unsaved: 1 }, answer))), false, answer);
	}
});

test('saveDraft: a draft re-priced by its own refresh after the save still counts as stored', async () => {
	const frm = makeFrm({ __unsaved: 1 });
	const save = frm.save;
	frm.save = (action, callback, btn) => save(action, (r) => { frm.dirty(); callback(r); }, btn);
	assert.strictEqual(await kernel.saveDraft(frm), true);
});

// ---- another customer's draft or payment going into a cart that holds an unsaved sale ----

function register(save) {
	const desk = makeDesk({ document: 'loading', server: (method) => (method === 'deposit_line'
		? { customer: 'B', deposit_line: { item_code: 'GUNSMITH-DEPOSIT', rate: 50 } } : {}) });
	const cart = { name: 'new-pos-invoice-1', __islocal: 1, __unsaved: 1, customer: 'A', items: [{ item_code: 'GUN', qty: 2 }] };
	const frm = makeFrm(cart, save);
	const seen = Object.assign(desk.seen, { replaced: 0 });
	frm.refresh = () => { seen.replaced += 1; return Promise.resolve(); };
	frm.call = () => Promise.resolve();
	desk.sandbox.cur_pos = { frm, cart: { load_invoice() {} }, sync_draft_invoice_to_frm: async () => {}, toggle_components() {},
		make_new_invoice: async () => { seen.replaced += 1; frm.doc = { items: [] }; } };
	desk.sandbox.frappe.prompt = (_field, done) => { desk.prompted = done({ amount: 50 }); };
	desk.sandbox.ffl.posWorkOrders = { cartConflict: (doc, customer) => doc.customer !== customer };
	runBlock("(function () {\n\t'use strict';\n\n\t// --- 1. Default-landing", desk.sandbox);
	return { ...desk, frm, cart, seen, api: desk.sandbox.ffl.gunsmithRegister, prompted: () => desk.prompted };
}

test('a work order pick-up does not replace a cart whose draft save was refused', async () => {
	for (const answer of NOT_STORED) {
		const { api, frm, cart, seen } = register(answer);
		assert.strictEqual(await settled(api.complete({ name: 'GWO-1', drafts: { pickup: 'POS-9' } })), false, answer);
		assert.deepStrictEqual([seen.confirms.length, frm.saves, seen.replaced], [1, 1, 0], answer);
		assert.strictEqual(frm.doc, cart);
	}
	const { api, seen } = register('stored');
	assert.strictEqual(await api.complete({ name: 'GWO-1', drafts: { pickup: 'POS-9' } }), true);
	assert.strictEqual(seen.replaced, 1, 'once stored, the pick-up draft goes into the cart');
});

test('a work order payment does not empty a cart whose draft save was refused', async () => {
	for (const answer of NOT_STORED) {
		const r = register(answer);
		r.api.takePayment({ name: 'GWO-1', customer: 'B' });
		assert.notStrictEqual(await settled(r.prompted()), 'never settled', answer);
		assert.deepStrictEqual([r.frm.saves, r.seen.replaced], [1, 0], answer);
		assert.strictEqual(r.frm.doc, r.cart);
	}
});

// ---- Complete Order ----

const sale = (tenders, total, extra) => ({
	name: 'POS-1', doctype: 'POS Invoice', customer: 'A', currency: 'USD', __unsaved: 1, grand_total: total, rounded_total: total,
	paid_amount: tenders.reduce((s, t) => s + t[1], 0), card_charges: [],
	items: [{ item_code: 'AMMO', rate: total, amount: total }],
	payments: tenders.map(([mode_of_payment, amount]) => ({ mode_of_payment, amount })), ...extra });

test('a part payment is said to be saved only when it was', async () => {
	for (const answer of NOT_STORED) {
		const frm = makeFrm(sale([['Cash', 100]], 250), answer);
		const { completeOrder, seen, said } = paymentScreen(frm);
		assert.notStrictEqual(await settled(completeOrder()), 'never settled', answer);
		assert.strictEqual(said(), '', answer);
		assert.strictEqual(seen.submits, 0);
		assert.ok(!frm.doc.ffl_cash_taken_at, 'the cart does not claim the cash was recorded');
	}
	const { completeOrder, said } = paymentScreen(makeFrm(sale([['Cash', 100]], 250)));
	await completeOrder();
	assert.match(said(), /Part payment saved: \$100\.00 is recorded/);
});

test('an order is said to be held for the 4473 only when its payment was stored', async () => {
	const gun = { items: [{ item_code: 'GUN', rate: 250, amount: 250 }], form_4473_status: 'Pending' };
	for (const answer of NOT_STORED) {
		const frm = makeFrm(sale([['Cash', 250]], 250, gun), answer);
		const { completeOrder, said } = paymentScreen(frm, { firearms: ['GUN'] });
		assert.notStrictEqual(await settled(completeOrder()), 'never settled', answer);
		assert.strictEqual(said(), '', answer);
		assert.strictEqual(kernel.hasHeldPayment(frm.doc), false, 'the button still says Take Payment');
		assert.ok(!frm.doc.ffl_cash_taken_at);
	}
	const frm = makeFrm(sale([['Cash', 250]], 250, gun));
	const { completeOrder, said } = paymentScreen(frm, { firearms: ['GUN'] });
	await completeOrder();
	assert.match(said(), /Payment taken/);
	assert.deepStrictEqual([kernel.hasHeldPayment(frm.doc), !!frm.doc.ffl_cash_taken_at], [true, true]);
});

test('no card is charged on a sale the server would not store', async () => {
	for (const answer of NOT_STORED) {
		const { completeOrder, seen } = paymentScreen(makeFrm(sale([['Credit Card', 250]], 250), answer));
		assert.notStrictEqual(await settled(completeOrder()), 'never settled', answer);
		assert.deepStrictEqual([seen.dialogs.length, seen.calls.length, seen.submits], [0, 0, 0], answer);
	}
});

test('no card is refunded on a return the server would not store', async () => {
	for (const answer of NOT_STORED) {
		const { completeOrder, seen } = paymentScreen(makeFrm(sale([['Credit Card', -250]], -250, { is_return: 1 }), answer));
		assert.notStrictEqual(await settled(completeOrder()), 'never settled', answer);
		assert.deepStrictEqual([seen.dialogs.length, seen.calls.length, seen.submits], [0, 0, 0], answer);
	}
});

test('a priced pickup ticket whose save was refused still says to take no payment', async () => {
	const ticket = { ffl_counter_order: 'SI-1', items: [{ item_code: 'GUN', rate: 250, amount: 250 }] };
	for (const answer of NOT_STORED) {
		const { completeOrder, seen, said } = paymentScreen(makeFrm(sale([['Cash', 250]], 250, ticket), answer));
		assert.notStrictEqual(await settled(completeOrder()), 'never settled', answer);
		assert.match(said(), /still showing a price/, answer);
		assert.strictEqual(seen.submits, 0);
	}
});

// ---- ERPNext's New Invoice button ----

test('New Invoice keeps a sale in the cart that the server would not store', async () => {
	for (const action of ['Save Changes and Load New Invoice', 'Always Ask']) {
		for (const answer of [...NOT_STORED, 'stored']) {
			const { sandbox, seen } = makeDesk();
			sandbox.erpnext.PointOfSale.Controller = class {
				init_order_summary() {}
				new_invoice_event() { seen.stock = true; }
				load_new_invoice_on_pos() { seen.emptied = true; }
			};
			runBlock('(function fflEditOrderTenderGuard() {', sandbox);
			const pos = new sandbox.erpnext.PointOfSale.Controller();
			pos.settings = { action_on_new_invoice: action };
			pos.$components_wrapper = { is: () => true };
			pos.frm = makeFrm({ __islocal: 1, __unsaved: 1, items: [{ item_code: 'GUN', qty: 2 }] }, answer);
			pos.new_invoice_event();
			await tick(20);
			assert.deepStrictEqual([pos.frm.saves, !!seen.emptied, !!seen.stock], [1, answer === 'stored', false], `${action}: ${answer}`);
			// Nothing to save: ERPNext's own New Invoice.
			pos.frm.doc = { items: [] };
			pos.new_invoice_event();
			assert.strictEqual(seen.stock, true);
		}
	}
});
