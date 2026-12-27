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
	for (const [payments, stored] of [[tender(50, 0), [0, 0]], [tender(30, 20), [30, 20]], [tender(30, 0), [30, 0]], [tender(60, 0), [60, 0]]]) {
		const r = register({ name: 'POS-2', customer: 'A', items: AMMO, grand_total: 50, payments });
		r.frm.ffl_prefill = 50;   // what ERPNext's pre-fill put on the card row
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

// ---- a 4473 update arriving while the order is open ----

// The open order as the server has it now, and the update that announces it.
function openOrder(doc, stored, { visible = true, cart = 'flex' } = {}) {
	const r = register(doc);
	Object.assign(r.seen, { painted: [] });
	r.sandbox.frappe.db.get_value = async (_dt, _name, fields) => ({ message:
		Object.fromEntries([].concat(fields).map((f) => [f, stored[f]])) });
	r.frm.on_reload = () => { r.frm.doc = JSON.parse(JSON.stringify(stored)); };
	const pos = r.sandbox.cur_pos;
	pos.payment.$component.is = () => visible;
	pos.payment.render_payment_section = () => r.seen.painted.push('payment');
	// ERPNext's ItemCart: load_invoice ends by showing the cart, whatever the screen is.
	pos.cart = { $component: { css: () => cart }, toggle_component: (show) => { cart = show ? 'flex' : 'none'; },
		load_invoice() { r.seen.painted.push('cart'); this.toggle_component(true); } };
	return Object.assign(r, { cartDisplay: () => cart, update: async () => {
		r.seen.realtime.doc_update({ doctype: 'POS Invoice', name: 'POS-5' });
		await tick(10);
	} });
}

const order = (extra) => ({ name: 'POS-5', customer: 'A', modified: 'T1', form_4473_status: 'Pending', nics_status: 'N/A',
	items: [{ item_code: 'GUN', name: 'r1' }], payments: [{ mode_of_payment: 'Credit Card', default: 1, amount: 1000 },
		{ mode_of_payment: 'Cash', amount: 0 }], ...extra });
const typed = () => order({ __unsaved: 1, payments: [{ mode_of_payment: 'Credit Card', default: 1, amount: 0 },
	{ mode_of_payment: 'Cash', amount: 1000 }] });
const CLEARED = { form_4473_status: 'Completed', nics_status: 'Proceed' };

test('a 4473 that clears while tender is being typed keeps the tender', async () => {
	const r = openOrder(typed(), order(CLEARED));
	await r.update();
	assert.strictEqual(r.frm.reloads, 0);
	assert.deepStrictEqual(r.frm.doc.payments.map((p) => p.amount), [0, 1000]);
	assert.deepStrictEqual([r.frm.doc.form_4473_status, r.frm.doc.nics_status, r.said()], ['Completed', 'Proceed', '']);
});

test('an order changed on another screen while tender is being typed: the clerk is told once', async () => {
	const stored = order({ modified: 'T2', payments: [] });
	const r = openOrder(typed(), stored);
	await r.update();
	await r.update();
	assert.match(r.said(), /changed on another screen/);
	assert.strictEqual(r.seen.msgprints.length, 1);
	assert.deepStrictEqual(r.frm.doc.payments.map((p) => p.amount), [0, 1000]);
	// The register's own save announces itself too, and may still be on its way back.
	const own = openOrder(typed(), stored);
	own.sandbox.frappe.ui.form = { is_saving: true };
	await own.update();
	assert.strictEqual(own.said(), '');
});

test('nothing typed: the order is read again, and repainted when it changed on another screen', async () => {
	const cleared = openOrder(order(), order(CLEARED));
	await cleared.update();
	assert.deepStrictEqual([cleared.frm.reloads, cleared.frm.doc.nics_status, cleared.seen.painted], [1, 'Proceed', []]);
	const merged = order({ modified: 'T2', items: [{ item_code: 'GUN', name: 'r1' }, { item_code: 'AMMO', name: 'r2' }] });
	for (const [visible, painted] of [[true, ['cart', 'payment']], [false, ['cart']]]) {
		const r = openOrder(order(), merged, { visible });
		await r.update();
		assert.deepStrictEqual([r.frm.reloads, r.frm.doc.items.length, r.seen.painted], [1, 2, painted]);
	}
});

test('the order in the cart changes while Recent Orders is showing: the cart stays out of sight', async () => {
	for (const cart of ['none', 'flex']) {
		const r = openOrder(order(), order({ modified: 'T2' }), { visible: false, cart });
		await r.update();
		assert.deepStrictEqual([r.seen.painted, r.cartDisplay()], [['cart'], cart]);
	}
});

test('an open order merged on another screen: the pre-fill follows the new total, a part typed on it stays', async () => {
	for (const [row, after] of [[1000, 1300], [400, 400]]) {
		const saved = (extra) => order({ grand_total: 1000, paid_amount: row,
			payments: [{ mode_of_payment: 'Credit Card', default: 1, amount: row }], ...extra });
		const r = openOrder(saved(), saved({ modified: 'T2', grand_total: 1300 }));
		// ERPNext's set_default_payment, which this runs.
		r.frm.cscript.calculate_outstanding_amount = () => { r.frm.doc.payments[0].amount = r.frm.doc.grand_total; };
		await r.update();
		assert.strictEqual(r.frm.doc.payments[0].amount, after);
	}
});

// ---- a completed 4473 is re-opened by a manager ----

test('Redo 4473: a manager has it on paper too, where there is nothing to void in FastBound', async () => {
	const redo = async (roles, switches) => {
		const r = register(order(CLEARED));
		const asked = [];
		Object.assign(r.sandbox.ffl.switches, switches);
		Object.assign(r.sandbox.frappe, {
			user_roles: roles,
			msgprint: (m) => { r.seen.msgprints.push(m); return { hide() {} }; },
			prompt: (fields, done) => { asked.push(...[...fields].map((f) => f.fieldname)); done({ reason: 'wrong buyer' }); },
		});
		r.clicks['.ffl-4473-btn']();
		await tick(30);
		const button = r.seen.msgprints[0].primary_action;
		if (button) button.action();
		await tick(10);
		return [asked, r.sent('manager_redo_4473').length];
	};
	const paper = { paper4473Mode: () => true, fastboundEnabled: () => false };
	assert.deepStrictEqual(await redo(['Sales Manager'], paper), [['reason'], 1]);
	assert.deepStrictEqual(await redo(['Sales User'], paper), [[], 0]);
	assert.deepStrictEqual(await redo(['Sales Manager'], {}), [['voided', 'reason'], 0], 'FastBound: void it there first');
});

test('a gun added after the 4473: the 4473 button names it and the way on', async () => {
	const click = async (answer, switches) => {
		const r = register(order(CLEARED));
		Object.assign(r.sandbox.ffl.switches, switches);
		const call = r.sandbox.frappe.call;
		r.sandbox.frappe.call = (o) => (/refresh_4473_status$/.test(o.method)
			? Promise.resolve({ message: { ...CLEARED, ...answer } }) : call(o));
		r.clicks['.ffl-4473-btn']();
		await tick(30);
		return r.said();
	};
	const paper = { paper4473Mode: () => true, fastboundEnabled: () => false };
	assert.match(await click({ state: 'not_ready', missing: ['SN2'] }, {}), /SN2.*new 4473.*FastBound/);
	assert.match(await click({ state: 'fb_unreachable', missing: ['SN2'] }, paper), /SN2.*Redo 4473/);
	assert.match(await click({ state: 'completed', missing: [] }, {}), /already has a completed 4473/);
	assert.match(await click({ state: 'fastbound_only', missing: ['SN2'] }, {}), /already has a completed 4473/);
	// Delayed and Denied book no disposition: every gun is missing, and none needs another form.
	for (const nics_status of ['Delayed', 'Denied']) {
		const said = await click({ state: 'not_ready', missing: ['SN1'], nics_status }, {});
		assert.match(said, new RegExp(`NICS answered ${nics_status}`));
		assert.doesNotMatch(said, /new 4473/);
	}
});

// What a completed electronic 4473 leaves on the order, and what is stored once a manager re-opened it.
const SIGNED = { ...CLEARED, fastbound_disposition_id: 'DISP-1', fastbound_4473_pdf_url: 'PDF-1', fastbound_url: 'URL-1',
	ffl_4473_started_at: '2026-01-02 03:04:05' };
const REOPENED = { form_4473_status: 'Pending', nics_status: 'N/A', fastbound_disposition_id: '', fastbound_4473_pdf_url: '',
	fastbound_url: '', ffl_4473_started_at: null };
const formOn = (doc) => Object.fromEntries(Object.keys(REOPENED).map((f) => [f, doc[f]]));

test('Redo 4473 on an order with tender typed: the next save does not bring the voided form back', async () => {
	const r = register({ ...typed(), ...SIGNED });
	Object.assign(r.sandbox.frappe, {
		user_roles: ['Sales Manager'],
		msgprint: (m) => { r.seen.msgprints.push(m); return { hide() {} }; },
		prompt: (_fields, done) => done({ voided: 1, reason: 'wrong serial' }),
	});
	const call = r.sandbox.frappe.call;
	r.sandbox.frappe.call = (o) => (/manager_redo_4473$/.test(o.method) ? Promise.resolve({ message: { ok: true, n_cancelled: 1 } }) : call(o));
	r.clicks['.ffl-4473-btn']();
	await tick(30);
	r.seen.msgprints[0].primary_action.action();
	await tick(10);
	assert.deepStrictEqual(formOn(r.frm.doc), REOPENED);
	assert.deepStrictEqual([r.frm.reloads, r.frm.is_dirty(), r.frm.doc.payments[1].amount], [0, true, 1000]);
});

test('a 4473 re-opened on another screen while tender is being typed: the voided form comes off this copy too', async () => {
	const r = openOrder({ ...typed(), ...SIGNED }, order(REOPENED));
	await r.update();
	assert.deepStrictEqual(formOn(r.frm.doc), REOPENED);
	assert.deepStrictEqual([r.frm.doc.payments[1].amount, r.frm.doc.modified, r.said()], [1000, 'T1', '']);
});

// ---- is there a firearm in the cart ----

// The probe with every answer held back: replies[i](error) lets the i-th request answer.
function probe() {
	const { sandbox } = register(cart([]));
	const replies = [];
	sandbox.frappe.call = ({ args }) => new Promise((resolve, reject) => replies.push((error) => (error ? reject(error)
		: resolve({ message: args.item_codes.filter((c) => c === 'GUN') }))));
	return { replies, ask: (...codes) => sandbox.__ffl4473.cartHasFirearm({ doc: { items: codes.map((item_code) => ({ item_code })) } }) };
}

test('a late answer for the cart before the gun does not say there is no firearm', async () => {
	const p = probe();
	const ammo = [p.ask('AMMO'), p.ask('AMMO'), p.ask('AMMO')];
	const gun = p.ask('AMMO', 'GUN');
	assert.strictEqual(p.replies.length, 2, 'one request per cart');
	p.replies[1]();
	assert.strictEqual(await gun, true);
	p.replies[0]();
	assert.deepStrictEqual(await Promise.all(ammo), [false, false, false]);
	assert.strictEqual(await p.ask('GUN', 'AMMO'), true);
	assert.strictEqual(p.replies.length, 2);
});

test('a firearm check that failed is asked again, and a late failure keeps the newer answer', async () => {
	const p = probe();
	const failed = p.ask('GUN');
	p.replies[0](new Error('offline'));
	await assert.rejects(failed);
	const old = p.ask('GUN'), now = p.ask('GUN', 'GUN');
	p.replies[2]();
	assert.strictEqual(await now, true);
	p.replies[1](new Error('offline'));
	await assert.rejects(old);
	assert.strictEqual(await p.ask('GUN', 'GUN'), true);
	assert.strictEqual(p.replies.length, 3);
});

test('an empty cart holds no firearm, without asking', async () => {
	const p = probe();
	assert.deepStrictEqual([await p.ask(), p.replies.length], [false, 0]);
});
