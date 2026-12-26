'use strict';
// The register's 4473 buttons: starting a Transfer (4473) or a FastBound 4473 parks the order and opens an empty cart,
// so what the cart holds is on the server first.
const test = require('node:test');
const assert = require('node:assert');
const { tick, makeFrm, makeDesk, runBlock, fakeQuery } = require('./register_harness.js');

// The register with `doc` in the cart. guns: item codes the server calls firearms.
function register(doc, { save = 'stored', guns = ['GUN'] } = {}) {
	const { $, clicks } = fakeQuery(['.cart-totals-section .checkout-btn', '.submit-order-btn']);
	const frm = makeFrm(doc, save);
	const desk = makeDesk({ server: (method, args) => ({
		firearm_items_in: () => args.item_codes.filter((c) => guns.includes(c)),
		in_stock_firearm_serials: () => [{ serial: 'SN1', item_code: 'GUN', item_name: 'Gun' }],
		get_transfer_config: () => ({ fee_item: 'TRANSFER-FEE', fee_amount: 25 }),
		available_serials_for_items: () => ({ GUN: ['SN1'] }),
		start_transfer_for_pos_invoice: () => ({ ok: true }),
		start_4473_for_pos_invoice: () => ({ ok: true }),
	}[method] || (() => ({})))() });
	const seen = Object.assign(desk.seen, { emptied: 0 });
	Object.assign(desk.sandbox, { $, MutationObserver: class { observe() {} }, requestAnimationFrame() {} });
	Object.assign(desk.sandbox.document, { querySelector: () => null, body: {} });
	desk.sandbox.erpnext.PointOfSale.Controller = function Controller() {};
	desk.sandbox.cur_pos = { frm, payment: { events: {}, $component: { is: () => false } },
		load_new_invoice_on_pos: () => { seen.emptied += 1; } };
	runBlock('(function setupCardPosHook() {', desk.sandbox);
	runBlock('(function setup4473PosHook() {', desk.sandbox);
	const sent = (method) => seen.calls.filter((c) => c.method === method).map((c) => c.args);
	return { ...desk, frm, seen, sent, clicks };
}

async function transfer(r) {
	r.clicks['.ffl-transfer-btn']();
	await tick(30);
	const dialog = r.seen.dialogs[0];
	if (!dialog) return;
	const { $input } = dialog.fields_dict.serial_input;
	$input.val('SN1');
	$input.keydown({ which: 13, preventDefault() {}, stopPropagation() {} });
	dialog.config.primary_action();
	await tick(10);
}

const cart = (items, extra) => ({ name: 'new-pos-invoice-1', __islocal: 1, __unsaved: 1, customer: 'A', items, ...extra });
const AMMO = [{ item_code: 'AMMO', name: 'r1', qty: 3 }];

test('Transfer: what is in the cart is saved and goes on the transfer\'s ticket', async () => {
	const r = register(cart(AMMO));
	const save = r.frm.save;
	r.frm.save = (...a) => { r.frm.doc.name = 'POS-1'; return save(...a); };
	await transfer(r);
	assert.strictEqual(r.frm.saves, 1);
	assert.strictEqual(r.sent('start_transfer_for_pos_invoice')[0].invoice_name, 'POS-1');
	assert.strictEqual(r.seen.emptied, 1);
	// A saved draft edited since is stored too.
	const edited = register(cart(AMMO, { name: 'POS-2', __islocal: 0 }));
	await transfer(edited);
	assert.strictEqual(edited.frm.saves, 1);
	assert.strictEqual(edited.sent('start_transfer_for_pos_invoice')[0].invoice_name, 'POS-2');
});

test('Transfer: the pre-filled payment of the smaller total is not stored, money that was entered is', async () => {
	const tender = (card, cash) => [{ mode_of_payment: 'Credit Card', default: 1, amount: card }, { mode_of_payment: 'Cash', amount: cash }];
	for (const [payments, stored] of [[tender(50, 0), [0, 0]], [tender(30, 20), [30, 20]]]) {
		const r = register({ name: 'POS-2', customer: 'A', items: AMMO, grand_total: 50, payments });
		await transfer(r);
		assert.deepStrictEqual(r.frm.doc.payments.map((p) => p.amount), stored);
		assert.deepStrictEqual([r.frm.is_dirty(), r.seen.emptied], [false, 1]);
	}
});

test('Transfer: a cart the server refuses to store stays, and no transfer starts', async () => {
	for (const save of ['refused', 'offline', 'stuck']) {
		const r = register(cart(AMMO), { save });
		await transfer(r);
		assert.deepStrictEqual([r.seen.dialogs.length, r.seen.emptied], [0, 0], save);
	}
});

test('Transfer: a gun being sold is not merged into it; a parked transfer opened again is', async () => {
	const sale = register(cart([{ item_code: 'GUN', name: 'r1', qty: 1, serial_no: 'SN9' }]));
	await transfer(sale);
	assert.match(sale.said(), /cannot go on a transfer/);
	assert.deepStrictEqual([sale.seen.dialogs.length, sale.frm.saves, sale.seen.emptied], [0, 0, 0]);
	const parked = register({ name: 'POS-3', customer: 'A', is_ffl_transfer: 1, items: [{ item_code: 'GUN', name: 'r1', serial_no: 'SN9' }] });
	await transfer(parked);
	assert.strictEqual(parked.frm.saves, 0);
	assert.strictEqual(parked.sent('start_transfer_for_pos_invoice')[0].invoice_name, 'POS-3');
});

test('Transfer: an empty cart starts as it is', async () => {
	const r = register(cart([]));
	await transfer(r);
	assert.strictEqual(r.frm.saves, 0);
	assert.strictEqual(r.sent('start_transfer_for_pos_invoice')[0].invoice_name, '');
});

async function start4473(r) {
	r.clicks['.ffl-4473-btn']();
	await tick(30);
	const dialog = r.seen.dialogs[0];
	dialog.config.primary_action({ serial_r1: 'SN1' });
	await tick(30);
	return dialog;
}

test('FastBound 4473: tender typed on a saved order is stored before the cart is emptied', async () => {
	const saved = () => ({ name: 'POS-4', __unsaved: 1, customer: 'A', items: [{ item_code: 'GUN', name: 'r1', idx: 1, qty: 1 }] });
	const r = register(saved());
	await start4473(r);
	assert.deepStrictEqual([r.frm.saves, r.seen.emptied], [1, 1]);
	const refused = register(saved(), { save: 'refused' });
	const dialog = await start4473(refused);
	assert.deepStrictEqual([refused.sent('start_4473_for_pos_invoice').length, refused.seen.emptied], [0, 0]);
	assert.deepStrictEqual([dialog.shown, dialog.primaryOff], [true, false], 'the dialog is still there to try again');
});

