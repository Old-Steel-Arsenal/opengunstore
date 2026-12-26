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

// ---- Recent Orders: Edit and Return put another order in the cart ----

// The register on Recent Orders with `doc` in the cart. open: what ERPNext's own Edit / Return then runs.
function recentOrders(doc, { answer = 'stored', action = 'Save Changes and Load New Invoice', drop = false } = {}) {
	const { sandbox, seen } = makeDesk();
	const done = async () => {};
	sandbox.frappe.run_serially = async (steps) => { for (const step of steps) await step(); };
	if (drop) sandbox.frappe.confirm = (m, _yes, no) => { seen.confirms.push(m); no(); };
	sandbox.erpnext.PointOfSale.Controller = class {
		init_order_summary() {
			this.order_summary = { events: { edit_order() {}, process_return: (_dt, name) => { seen.opened = name; } } };
		}
		new_invoice_event() {}
		load_new_invoice_on_pos() { seen.opened = 'a new sale'; }
		toggle_recent_order() {}
		toggle_recent_order_list(show) { seen.list = show; }
		toggle_components() {}
		async make_invoice_frm() {}
		async sync_draft_invoice_to_frm(_dt, name) { seen.opened = name; }
	};
	runBlock('(function fflEditOrderTenderGuard() {', sandbox);
	const pos = new sandbox.erpnext.PointOfSale.Controller();
	pos.settings = { action_on_new_invoice: action };
	pos.$components_wrapper = { is: () => true };
	pos.cart = { load_invoice() {} };
	pos.frm = Object.assign(makeFrm(doc, answer), { refresh: done, call: done });
	pos.init_order_summary();
	const press = async (button, name) => { pos.order_summary.events[button]('POS Invoice', name); await tick(20); };
	return { pos, seen, press };
}
const ringing = (extra) => ({ name: 'new-pos-invoice-1', __islocal: 1, __unsaved: 1, items: [{ item_code: 'AMMO', qty: 2 }], ...extra });

for (const button of ['edit_order', 'process_return']) {
	test(`${button}: the sale being rung up is stored before another order takes its place`, async () => {
		for (const doc of [ringing(), ringing({ name: 'POS-1', __islocal: 0 })]) {
			const { pos, seen, press } = recentOrders(doc);
			await press(button, 'POS-2');
			assert.deepStrictEqual([pos.frm.saves, seen.confirms.length, seen.opened], [1, 0, 'POS-2']);
		}
		for (const action of ['Always Ask', 'Discard Changes and Load New Invoice']) {
			const { pos, seen, press } = recentOrders(ringing(), { action });
			await press(button, 'POS-2');
			assert.deepStrictEqual([pos.frm.saves, seen.confirms.length, seen.opened], [1, 1, 'POS-2'], action);
			const no = recentOrders(ringing(), { action, drop: true });
			await no.press(button, 'POS-2');
			assert.deepStrictEqual([no.pos.frm.saves, no.seen.confirms.length, no.seen.opened], [0, 1, 'POS-2'], action);
		}
	});

	test(`${button}: a sale the server would not store stays, and the clerk is back in front of it`, async () => {
		for (const answer of NOT_STORED) {
			for (const action of ['Save Changes and Load New Invoice', 'Always Ask']) {
				const { seen, press } = recentOrders(ringing(), { answer, action });
				await press(button, 'POS-2');
				assert.deepStrictEqual([seen.opened, seen.list], [undefined, false], `${action}: ${answer}`);
			}
		}
	});

	test(`${button}: nothing to store, nothing asked`, async () => {
		for (const doc of [{ name: 'new-pos-invoice-1', __islocal: 1, __unsaved: 1, items: [] }, ringing({ name: 'POS-1', __islocal: 0, __unsaved: 0 })]) {
			const { pos, seen, press } = recentOrders(doc, { action: 'Always Ask' });
			await press(button, 'POS-2');
			assert.deepStrictEqual([pos.frm.saves, seen.confirms.length, seen.opened], [0, 0, 'POS-2']);
		}
	});
}

test('a return nobody saved yet is left with one question, and stored only on a yes', async () => {
	const leave = { edit_order: (r) => r.press('edit_order', 'POS-2'), process_return: (r) => r.press('process_return', 'POS-2'),
		new_invoice: async (r) => { r.pos.new_invoice_event(); await tick(20); } };
	for (const [button, press] of Object.entries(leave)) {
		for (const [drop, saves] of [[true, 0], [false, 1]]) {
			// The server would refuse it: a consigned gun, or a manager who does not approve.
			const r = recentOrders(ringing({ is_return: 1 }), { answer: drop ? 'refused' : 'stored', drop });
			await press(r);
			assert.deepStrictEqual([r.pos.frm.saves, r.seen.confirms.length, r.seen.opened],
				[saves, 1, button === 'new_invoice' ? 'a new sale' : 'POS-2'], `${button}, drop ${drop}`);
		}
	}
	// One that is stored already is a draft like any other.
	const r = recentOrders(ringing({ name: 'POS-1', __islocal: 0, is_return: 1 }));
	await r.press('process_return', 'POS-2');
	assert.deepStrictEqual([r.pos.frm.saves, r.seen.confirms.length, r.seen.opened], [1, 0, 'POS-2']);
});

test('Edit on the order already in the cart reads it again without asking', async () => {
	// What the register says to do when the order was changed on another screen: a save would be refused.
	const { pos, seen, press } = recentOrders(ringing({ name: 'POS-1', __islocal: 0 }), { answer: 'refused' });
	await press('edit_order', 'POS-1');
	assert.deepStrictEqual([pos.frm.saves, seen.confirms.length, seen.opened], [0, 0, 'POS-1']);
});
