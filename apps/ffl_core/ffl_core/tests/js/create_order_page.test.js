'use strict';
// The Create Order page as the clerk drives it: its real class, with the server answering when the test says so.
const fs = require('node:fs');
const test = require('node:test');
const assert = require('node:assert');
const { openPage, tick } = require('./desk_page_harness.js');

const CREATE = /manual_order\.create_order$/;
const CUSTOMER = /^get_value Customer$/;
const line = (code) => ({ item_code: code, item_name: code, is_firearm: false, qty: 1, rate: 20 });
const booked = { ok: true, sales_order: 'SO-1', sales_invoice: 'SI-1', outstanding: 0, paid_amount: 20 };

async function open(opts = {}) {
	const page = await openPage('create_order', 'CreateOrderApp', { ...opts, auto: {
		'ffl_core.api.manual_order.list_order_drafts': () => [],
		'ffl_core.api.manual_order.quote_config': () => ({ rate: 0, home_state: 'TX', us_states: {} }),
		'ffl_core.preorder.preorder_options': () => ({}),
		...(opts.auto || {}) } });
	const { app, desk } = page;
	return Object.assign(page, {
		async set(field, value) { app.fields[field].set_value(value); await tick(); },
		// The store's record of the buyer on screen, as the page's lookup answers it (a Link may ask twice).
		async buyer(record) {
			const mine = desk.pending.filter((c) => CUSTOMER.test(c.method) && c.args.name === app.fields.customer.get_value());
			assert.ok(mine.length, 'the buyer is looked up');
			desk.pending = desk.pending.filter((c) => !mine.includes(c));
			for (const c of mine) await c.reply(record);
		},
		said: () => desk.messages.join('\n'),
	});
}

test('an order under way is booked once, whatever answers meanwhile', async () => {
	const p = await open();
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	assert.strictEqual(p.ready(), true);
	p.submit();
	await tick();
	assert.strictEqual(p.desk.count(CREATE), 1);

	await p.buyer({ email_id: 'alice@x.test', mobile_no: '1', customer_name: 'Alice' });
	assert.strictEqual(p.ready(), false, 'the buyer lookup does not turn the button back on');
	p.app._submit();
	await tick();
	assert.strictEqual(p.desk.count(CREATE), 1, 'one order, one payment');

	await p.desk.take(CREATE).reply(booked);
	assert.strictEqual(p.app.lines.length, 0);
	assert.strictEqual(p.app.$body.find('#btn-submit').text(), 'Create Order');
	p.app._addLine(line('NEXT'));
	await p.set('customer', 'BOB');
	assert.strictEqual(p.ready(), true, 'the next order can be sent');
});

test('a new order is paid in cash until the clerk picks another method, an old draft without one too', async () => {
	const p = await open();
	assert.strictEqual(p.app.fields.mode.get_value(), 'Cash');
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	p.submit();
	await tick();
	const call = p.desk.take(CREATE);
	assert.strictEqual(JSON.parse(call.args.payload).mode_of_payment, 'Cash');
	await call.reply(booked);

	for (const [saved, shown] of [['', 'Cash'], ['Zelle', 'Zelle']]) {
		p.app._loadDraft('DRAFT-1');
		await p.desk.take(/get_order_draft$/).reply({ payload: { buyer_type: 'individual', customer: 'ALICE', items: [],
			payment_received: 1, pay_later: 0, mode_of_payment: saved } });
		assert.strictEqual(p.app.fields.mode.get_value(), shown);
	}
});

test('the card on the terminal keeps the order from being sent again', async () => {
	let approve;
	const p = await open({ ffl: { chargeSalesInvoice: () => new Promise((resolve) => { approve = resolve; }) } });
	globalThis.frappe.boot = { ffl_card_processor: { enabled: 1 } };
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	await p.set('mode', 'Credit Card');
	p.submit();
	await tick();
	await p.desk.take(CREATE).reply({ ...booked, outstanding: 20, paid_amount: 0 });
	p.app._reflectReadiness();
	assert.strictEqual(p.ready(), false);
	approve({ ok: true, paid: true, amount: 20 });
	await tick();
	assert.strictEqual(p.app.lines.length, 0);
	assert.strictEqual(p.app._submitting, false);
});

test('an order that was refused, or whose price nobody approved, can be sent again', async () => {
	const p = await open();
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	for (const silent of [false, true]) {
		p.submit();
		await tick();
		await p.desk.take(CREATE).fail(silent);
		assert.strictEqual(p.ready(), true);
		assert.strictEqual(p.app.$body.find('#btn-submit').text(), 'Create Order');
	}
	globalThis.ffl.priceApproval.forOrder = async () => false;
	p.submit();
	await tick();
	assert.strictEqual(p.desk.count(CREATE), 0);
	assert.strictEqual(p.ready(), true);
	globalThis.ffl.priceApproval.forOrder = async () => true;
	p.submit();
	await tick();
	assert.strictEqual(p.desk.count(CREATE), 1);
});

test('a pre-order and an edit are sent once too', async () => {
	const p = await open();
	p.app._addLine({ ...line('PRE'), channel: 'preorder', channel_confirmed: true });
	await p.set('customer', 'ALICE');
	p.submit();
	await tick();
	p.app._reflectReadiness();
	p.app._submit();
	await tick();
	assert.strictEqual(p.desk.count(/create_preorder$/), 1);
	await p.desk.take(/create_preorder$/).fail(true);
	assert.strictEqual(p.ready(), true);
	p.app.lines = [];

	p.app._addLine(line('ACC'));
	p.app._editing = { si: 'SI-9', ctx: { customer: 'ALICE', paid_total: 0 } };
	p.submit();
	await tick();
	p.app._reflectReadiness();
	p.app._submit();
	await tick();
	assert.strictEqual(p.desk.count(/update_order$/), 1);
	await p.desk.take(/update_order$/).fail(true);
	assert.strictEqual(p.ready(), true);
	assert.strictEqual(p.app.$body.find('#btn-submit').text(), 'Save Changes');
});

test('an item scanned while the order is being booked is refused out loud, not lost with the finished order', async () => {
	const p = await open();
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	p.submit();
	await tick();
	p.desk.picker.onSelect({ item_code: 'LATE', item_name: 'LATE', standard_rate: 5 });
	p.desk.picker.onNoMatch('SN-LATE');
	p.desk.picker.onRemoteSelect({ sku: 'LATE', distributor: 'RSR' });
	await tick();
	assert.strictEqual(p.app.$body.find('#pending-area').children().length, 0);
	assert.strictEqual(p.desk.count(/find_serial_for_order|quote$/), 0);
	assert.strictEqual(p.desk.messages.filter((m) => /being booked/.test(m)).length, 3);
});

const DEALER = /create_party_from_atf$/;
const TAX = /get_customer_tax_status$/;
const gun = { ...line('GUN'), is_firearm: true, serial: 'SN1' };

async function dealerOrder() {
	const p = await open();
	p.app.buyerType = 'business';
	p.app._addLine({ ...gun });
	return Object.assign(p, {
		// The dealer's Customer and tax status, answered.
		async dealer(ffl, name, tax = {}) {
			await p.set('biz_ffl', ffl);
			await p.desk.take(DEALER).reply({ name });
			await p.desk.take(TAX).reply(tax);
		},
		order: () => { const o = p.app._collectPayload(); return [o.biz_ffl, o.customer || null, o.destination_ffl]; },
	});
}

test('another dealer picked: the order waits for that dealer, and a failed lookup leaves no buyer', async () => {
	const p = await dealerOrder();
	await p.dealer('FFL-A', 'Dealer A');
	assert.strictEqual(p.ready(), true);
	assert.deepStrictEqual(p.order(), ['FFL-A', 'Dealer A', 'FFL-A']);

	await p.set('biz_ffl', 'FFL-B');
	assert.strictEqual(p.ready(), false);
	assert.match(p.readiness(), /Buyer/);
	assert.deepStrictEqual(p.order(), ['FFL-B', null, null]);
	await p.desk.take(DEALER).fail();
	assert.strictEqual(p.ready(), false);
	assert.deepStrictEqual(p.order(), ['FFL-B', null, null]);
});

test('the slower answer for the dealer picked first is ignored', async () => {
	const p = await dealerOrder();
	await p.set('biz_ffl', 'FFL-A');
	const slow = p.desk.take(DEALER);
	await p.dealer('FFL-B', 'Dealer B');
	await slow.reply({ name: 'Dealer A' });
	assert.deepStrictEqual(p.order(), ['FFL-B', 'Dealer B', 'FFL-B']);
	assert.strictEqual(p.ready(), true);
});

test('one dealer\'s tax exemption never goes on the next one\'s order', async () => {
	const p = await dealerOrder();
	await p.dealer('FFL-A', 'Dealer A', { is_tax_exempt: 1, certificate: '/private/files/a.pdf' });
	assert.strictEqual(p.app._collectPayload().tax_exempt, 1);

	await p.set('biz_ffl', 'FFL-B');
	await p.desk.take(DEALER).reply({ name: 'Dealer B' });
	const payload = p.app._collectPayload();
	assert.deepStrictEqual([payload.customer, payload.tax_exempt, payload.tax_certificate], ['Dealer B', 0, undefined]);
	assert.strictEqual(p.ready(), false, 'sent now, the order would take the exemption off Dealer B\'s record');
	assert.match(p.readiness(), /tax status/);
	await p.desk.take(TAX).reply({ is_tax_exempt: 1, certificate: '/private/files/b.pdf' });
	assert.strictEqual(p.ready(), true);
	assert.strictEqual(p.app._collectPayload().tax_certificate, '/private/files/b.pdf');
});

test('a tax status asked for a dealer who is no longer the buyer is ignored', async () => {
	const p = await dealerOrder();
	await p.set('biz_ffl', 'FFL-A');
	await p.desk.take(DEALER).reply({ name: 'Dealer A' });
	const slow = p.desk.take(TAX);
	await p.dealer('FFL-B', 'Dealer B');
	await slow.reply({ is_tax_exempt: 1, certificate: '/private/files/a.pdf' });
	assert.strictEqual(p.app._collectPayload().tax_exempt, 0);
	assert.strictEqual(p.ready(), true);
});

test('the ship-to and the card on screen are those of the FFL chosen last', async () => {
	const p = await dealerOrder();
	await p.dealer('FFL-A', 'Dealer A');
	const addresses = p.desk.pending.splice(0).filter((c) => c.args.name === 'FFL-A');
	assert.strictEqual(addresses.length, 2);
	await p.dealer('FFL-B', 'Dealer B');
	for (const c of p.desk.pending.splice(0)) await c.reply({ licensee_name: 'B Guns', state: 'NV' });
	for (const c of addresses) await c.reply({ licensee_name: 'A Guns', state: 'TX' });
	assert.strictEqual(p.app.fields.ship_state.get_value(), 'NV');
	assert.strictEqual(p.app.fields.recipient_name.get_value(), 'B Guns');
	assert.match(p.app.$body.find('#biz-ffl-card').html(), /B Guns/);
});

const ALICE = { email_id: 'alice@x.test', mobile_no: '111', customer_name: 'Alice A' };
const BOB = { email_id: 'bob@x.test', mobile_no: '222', customer_name: 'Bob B' };
const contact = (p) => ['email', 'phone', 'recipient_name'].map((f) => p.app.fields[f].get_value());

test('another buyer picked: the receipt email, phone and recipient are the new one\'s', async () => {
	const p = await open();
	await p.set('customer', 'ALICE');
	await p.buyer(ALICE);
	assert.deepStrictEqual(contact(p), ['alice@x.test', '111', 'Alice A']);
	await p.set('customer', 'BOB');
	assert.deepStrictEqual(contact(p), ['', '', ''], 'nothing of Alice\'s is sent while Bob\'s record loads');
	await p.buyer(BOB);
	assert.deepStrictEqual(contact(p), ['bob@x.test', '222', 'Bob B']);
});

test('an email typed for one buyer never gets the next one\'s receipt; a recipient typed by hand stays', async () => {
	const p = await open();
	await p.set('customer', 'ALICE');
	await p.buyer(ALICE);
	await p.set('email', 'alice.work@x.test');
	await p.set('recipient_name', 'Front Desk');
	await p.set('customer', 'BOB');
	await p.buyer({ customer_name: 'Bob B' });
	assert.deepStrictEqual(contact(p), ['', '', 'Front Desk']);
	await p.set('customer', '');
	await p.set('customer', 'ALICE');
	await p.buyer(ALICE);
	assert.deepStrictEqual(contact(p), ['alice@x.test', '111', 'Front Desk']);
});

test('a slow answer for the buyer picked first is ignored, and an email typed before any buyer stays', async () => {
	const p = await open();
	await p.set('email', 'typed@x.test');
	await p.set('customer', 'ALICE');
	const slow = p.desk.take(CUSTOMER);
	assert.strictEqual(contact(p)[0], 'typed@x.test');
	await p.set('customer', 'BOB');
	await p.buyer(BOB);
	await slow.reply(ALICE);
	assert.deepStrictEqual(contact(p), ['bob@x.test', '222', 'Bob B']);
});

test('the recipient of an order shipped to an FFL stays the dealer', async () => {
	const p = await open();
	await p.set('customer', 'ALICE');
	await p.buyer({ ...ALICE, customer_name: 'A Guns' });
	p.app._addLine({ ...gun });
	await p.set('dest_ffl', 'FFL-A');
	await p.set('recipient_name', 'A Guns');
	await p.set('customer', 'BOB');
	await p.buyer(BOB);
	assert.deepStrictEqual(contact(p), ['bob@x.test', '222', 'A Guns']);
});

test('a dealer picked after a private buyer does not keep the private buyer\'s email', async () => {
	const p = await open();
	await p.set('customer', 'ALICE');
	await p.buyer(ALICE);
	p.app.buyerType = 'business';
	await p.set('biz_ffl', 'FFL-A');
	await p.desk.take(DEALER).reply({ name: 'Dealer A' });
	assert.strictEqual(p.app._collectPayload().contact_email, '');
});

// The opening tags of the <div>s a node of the page sits in, its own included.
function around(id) {
	const html = fs.readFileSync(require.resolve('../../ffl_core/page/create_order/create_order.js'), 'utf8')
		.split('<div class="ffl-build">')[1];
	const open = [];
	for (const [tag] of html.matchAll(/<div[^>]*>|<\/div>/g)) {
		if (tag === '</div>') open.pop(); else open.push(tag);
		if (tag.includes(`id="${id}"`)) return open.join('');
	}
	return null;
}

test('a dealer\'s receipt email is on the page and comes from the dealer\'s record', async () => {
	assert.match(around('f-customer'), /buyer-individual/);
	assert.doesNotMatch(around('f-email'), /buyer-individual|buyer-business/, 'shown for either kind of buyer');

	const p = await dealerOrder();
	globalThis.frappe.boot = { ffl_card_processor: { enabled: 1 } };
	globalThis.ffl.payLink = { available: () => true };
	await p.set('mode', 'Credit Card');
	await p.set('send_link', 1);
	await p.dealer('FFL-A', 'Dealer A');
	assert.strictEqual(p.readiness(), 'Required: Receipt Email');
	await p.desk.take(CUSTOMER).reply({ email_id: 'a@dealer.test', mobile_no: '1', customer_name: 'Dealer A' });
	assert.strictEqual(p.app.fields.email.get_value(), 'a@dealer.test');
	assert.strictEqual(p.ready(), true);

	await p.dealer('FFL-B', 'Dealer B');
	assert.strictEqual(p.app.fields.email.get_value(), '', 'never the dealer picked before');
	await p.set('email', 'typed@dealer.test');
	await p.desk.take(CUSTOMER).reply({ email_id: 'b@dealer.test' });
	assert.strictEqual(p.app.fields.email.get_value(), 'typed@dealer.test');
});

test('switching between Individual and Business leaves nobody else\'s email on the order', async () => {
	const p = await open();
	const as = async (type) => { p.app.buyerTabs.on_change(type); await tick(); };
	await p.set('customer', 'ALICE');
	await p.buyer(ALICE);
	await as('business');
	assert.deepStrictEqual(contact(p), ['', '', '']);
	await p.set('biz_ffl', 'FFL-A');
	await p.desk.take(DEALER).reply({ name: 'Dealer A' });
	await p.desk.take(CUSTOMER).reply({ email_id: 'a@dealer.test' });
	assert.strictEqual(contact(p)[0], 'a@dealer.test');
	await as('individual');
	assert.strictEqual(contact(p)[0], '');
	await p.buyer(ALICE);
	assert.deepStrictEqual(contact(p), ['alice@x.test', '111', 'Alice A']);
});

test('a resumed draft and an edited order keep their own contact, and lose it with the buyer', async () => {
	const saved = { buyer_type: 'individual', customer: 'ALICE', items: [], contact_email: 'alice.other@x.test',
		recipient_name: 'Alice A' };
	const p = await open();
	await p.set('customer', 'BOB');
	await p.buyer(BOB);
	p.app._loadDraft('DRAFT-1');
	await p.desk.take(/get_order_draft$/).reply({ payload: saved });
	await p.buyer(ALICE);
	assert.deepStrictEqual(contact(p), ['alice.other@x.test', '111', 'Alice A']);
	await p.set('customer', 'BOB');
	await p.buyer(BOB);
	assert.deepStrictEqual(contact(p), ['bob@x.test', '222', 'Bob B']);

	p.app._enterEditMode('SI-1');
	await p.desk.take(/get_order_for_edit$/).reply({ payload: saved, edit_ctx: { sales_invoice: 'SI-1', customer: 'ALICE',
		contact_email: 'alice.other@x.test', paid_total: 0 } });
	await p.buyer(ALICE);
	assert.strictEqual(contact(p)[0], 'alice.other@x.test', 'the order\'s own address, not the one on the record');
	await p.set('customer', 'BOB');
	await p.buyer(BOB);
	assert.strictEqual(contact(p)[0], 'bob@x.test');
});

test('fixing the spelling of the buyer\'s name keeps the email typed for them', async () => {
	const p = await open();
	await p.set('customer', 'ALISE');
	await p.buyer(ALICE);
	await p.set('email', 'typed@x.test');
	p.app._renameCustomerDialog();
	p.desk.dialogs.pop().config.primary_action({ new_name: 'ALICE' });
	await p.desk.take(/rename_customer$/).reply({ name: 'ALICE', customer_name: 'ALICE' });
	assert.strictEqual(p.app.fields.customer.get_value(), 'ALICE');
	assert.strictEqual(contact(p)[0], 'typed@x.test');
});

const item = (code) => ({ item_code: code, item_name: code, standard_rate: 99 });
const typeInCard = (p) => p.app.$body.find('#pending-area').trigger('input');
const cardOpen = (p) => p.app.$body.find('#pending-area').children().length > 0;

test('Create Order waits for the open item card, a distributor\'s included', async () => {
	const p = await open();
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	assert.strictEqual(p.ready(), true);
	p.desk.picker.onSelect(item('SECOND'));
	await tick();
	assert.strictEqual(p.ready(), false);
	assert.match(p.readiness(), /Add or cancel the open item/);
	p.app._addPending();
	assert.strictEqual(p.ready(), true);
	assert.deepStrictEqual(p.app.lines.map((l) => l.item_code), ['ACC', 'SECOND']);

	p.desk.picker.onRemoteSelect({ sku: 'SKU-1', distributor: 'RSR' });
	await tick();
	assert.strictEqual(p.ready(), false, 'while the distributor is asked');
	await p.desk.take(/distributor\.api\.quote$/).reply({ found: true, sku: 'SKU-1', model: 'X', distributor: 'RSR' });
	assert.ok(cardOpen(p));
	assert.strictEqual(p.ready(), false);
	p.app._closeCard();
	assert.strictEqual(p.ready(), true);

	for (const silent of [false, true]) {
		p.desk.picker.onRemoteSelect({ sku: 'SKU-2', distributor: 'RSR' });
		await tick();
		await p.desk.take(/distributor\.api\.quote$/).fail(silent);
		assert.strictEqual(p.ready(), true, 'a failed quote does not hold the order');
	}
});

test('a scan does not replace a card that is filled in, and does replace an untouched one', async () => {
	const p = await open();
	p.desk.picker.onSelect(item('ONE'));
	await tick();
	p.desk.picker.onSelect(item('TWO'));
	await tick();
	assert.strictEqual(p.app.pending.item.item_code, 'TWO');
	typeInCard(p);
	p.desk.picker.onSelect(item('THREE'));
	p.desk.picker.onRemoteSelect({ sku: 'SKU-1', distributor: 'RSR' });
	await tick();
	assert.strictEqual(p.app.pending.item.item_code, 'TWO');
	assert.strictEqual(p.desk.count(/quote$/), 0);
	assert.strictEqual(p.desk.messages.filter((m) => /not on the order yet/.test(m)).length, 2);

	p.app._closeCard();
	p.desk.picker.onSelect({ ...item('GUN'), is_firearm: true });
	await p.desk.take(/available_serials$/).reply({ GUN: [{ serial: 'SN1', sell_price: 5 }] });
	assert.strictEqual(p.app.pending.serial, 'SN1');
	p.desk.picker.onSelect(item('FOUR'));
	assert.strictEqual(p.app.pending.item.item_code, 'GUN', 'the gun whose serial is picked stays');
});

test('a quote that answers after another item was opened does not take its card', async () => {
	const p = await open();
	for (const answer of [(c) => c.reply({ found: true, sku: 'SKU-1', distributor: 'RSR' }), (c) => c.reply({ found: false }), (c) => c.fail()]) {
		p.desk.picker.onRemoteSelect({ sku: 'SKU-1', distributor: 'RSR' });
		await tick();
		const quote = p.desk.take(/distributor\.api\.quote$/);
		p.desk.picker.onSelect(item('LOCAL'));
		await tick();
		await answer(quote);
		assert.strictEqual(p.app.pending && p.app.pending.item.item_code, 'LOCAL');
		assert.ok(cardOpen(p));
		p.app._closeCard();
	}
});

const PREORDER = /create_preorder$/;
const pre = (code) => ({ ...line(code), channel: 'preorder', channel_confirmed: true });
const sentPayload = (call) => JSON.parse(call.args.payload);

test('a dealer\'s pre-order carries the exemption and certificate on the page, and the draft it came from', async () => {
	const p = await open();
	p.app.buyerType = 'business';
	await p.set('biz_ffl', 'FFL-A');
	await p.desk.take(DEALER).reply({ name: 'Dealer A' });
	await p.desk.take(TAX).reply({});
	p.app._addLine(pre('GUN'));
	await p.set('note', 'call first');
	await p.set('tax_exempt', 1);
	p.app._taxCert = '/private/files/a.pdf';
	p.app._draftName = 'DRAFT-1';
	globalThis.frappe.get_route = () => ['create-order', 'draft', 'DRAFT-1'];
	const routes = [];
	globalThis.frappe.set_route = (...r) => routes.push(r.join('/'));
	p.desk.calls.length = 0;
	p.submit();
	await tick();
	const call = p.desk.take(PREORDER);
	assert.deepStrictEqual(sentPayload(call), { customer: 'Dealer A', items: [{ item_code: 'GUN', qty: 1, rate: 20 }],
		notes: 'call first', tax_exempt: 1, tax_certificate: '/private/files/a.pdf', draft: 'DRAFT-1' });
	await call.reply({ sales_order: 'SO-1', grand_total: 20 });
	assert.strictEqual(p.app._draftName, null);
	assert.ok(p.desk.calls.some((c) => /list_order_drafts$/.test(c.method)), 'the draft count is read again');
	assert.deepStrictEqual(routes, ['create-order']);
});

test('a private buyer\'s pre-order says nothing about tax: their record decides', async () => {
	const p = await open();
	p.app._addLine(pre('GUN'));
	await p.set('customer', 'ALICE');
	p.submit();
	await tick();
	assert.deepStrictEqual(Object.keys(sentPayload(p.desk.take(PREORDER))).sort(), ['customer', 'items', 'notes']);
});

test('the peace officer box is not on a pre-order: it is ticked at the register', async () => {
	const p = await open({ auto: { 'ffl_core.api.manual_order.quote_config': () => ({ rate: 19.75, home_state: 'CA',
		us_states: {}, le_exempt_offered: true, le_excise_rate: 11 }) } });
	let shown;
	p.app.$body.find('#le-exempt').toggle = (on) => { shown = on; };
	p.app._reflectReadiness();
	assert.strictEqual(shown, true);
	await p.set('customer', 'ALICE');
	await p.set('le_excise_exempt', 1);
	assert.match(p.readiness(), /certificate/);
	p.app._addLine(pre('GUN'));
	await tick();
	assert.strictEqual(shown, false);
	assert.strictEqual(p.app._leExempt, false);
	assert.strictEqual(p.ready(), true, 'a box nobody can see holds nothing up');
	assert.match(p.said(), /LE Exempt at the register/);
	p.app.lines = [];
	p.app._addLine(line('ACC'));
	assert.strictEqual(shown, true);
});

// Pending Order's Edit, the sidebar's Create Order link and a CRM deal's draft all change this page's address.
const SAVED = { buyer_type: 'individual', customer: 'CAROL', items: [{ item_code: 'OLD', qty: 1, rate: 20 }] };

async function routed() {
	const p = await open();
	let route = ['create-order'];
	p.asked = [];
	p.at = () => route.join('/');
	p.go = (...to) => { route = to; if (to[0] === 'create-order') p.app._syncEditRoute(); };
	Object.assign(globalThis.frappe, { get_route: () => route, get_route_str: p.at, set_route: p.go,
		confirm: (message, yes, no) => p.asked.push({ message, yes, no }) });
	p.items = () => p.app.lines.map((l) => l.item_code);
	p.editing = () => (p.app._editing ? p.app._editing.si : null);
	p.edit = async (si) => {
		await p.desk.take(/get_order_for_edit$/).reply({ payload: SAVED, edit_ctx: { sales_invoice: si, customer: 'CAROL', paid_total: 0 } });
	};
	p.draft = () => p.desk.take(/get_order_draft$/).reply({ payload: SAVED });
	p.phoneOrder = async () => { p.app._addLine(line('ACC')); await p.set('customer', 'ALICE'); };
	return p;
}
const typeInForm = (p) => p.app.$body.trigger('input');

test('Edit on a pending order asks before it replaces an order being entered', async () => {
	const p = await routed();
	await p.phoneOrder();
	p.go('create-order', 'edit', 'SI-1');
	assert.strictEqual(p.asked.length, 1);
	assert.strictEqual(p.desk.count(/get_order_for_edit$/), 0);
	p.asked.pop().no();
	assert.strictEqual(p.at(), 'create-order');
	assert.strictEqual(p.asked.length, 0);
	assert.deepStrictEqual(p.items(), ['ACC']);

	p.go('create-order', 'edit', 'SI-1');
	p.asked.pop().yes();
	await p.edit('SI-1');
	assert.deepStrictEqual([p.editing(), p.items()], ['SI-1', ['OLD']]);
});

test('an item card left open is asked about too, and an empty page is not', async () => {
	const p = await routed();
	p.desk.picker.onSelect(item('ONE'));
	await tick();
	p.go('create-order', 'edit', 'SI-1');
	assert.strictEqual(p.asked.length, 1);
	const blank = await routed();
	blank.go('create-order', 'edit', 'SI-1');
	assert.strictEqual(blank.asked.length, 0);
	await blank.edit('SI-1');
	assert.strictEqual(blank.editing(), 'SI-1');
});

test('leaving an edit asks only when it was changed, and keeps it when the clerk stays', async () => {
	const changes = { typed: typeInForm, line: (p) => p.app._addLine(line('NEW')) };
	for (const change of [null, changes.typed, changes.line]) {
		const p = await routed();
		p.go('create-order', 'edit', 'SI-1');
		await p.edit('SI-1');
		if (change) change(p);
		const had = p.items();
		for (const to of [[], ['edit', 'SI-2'], ['draft', 'D-1']]) {
			if (!change) break;
			p.go('create-order', ...to);
			assert.strictEqual(p.asked.length, 1, to.join('/'));
			p.asked.pop().no();
			assert.strictEqual(p.at(), 'create-order/edit/SI-1');
			assert.deepStrictEqual([p.editing(), p.items()], ['SI-1', had]);
		}
		p.go('create-order');
		if (change) p.asked.pop().yes();
		assert.strictEqual(p.asked.length, 0);
		assert.deepStrictEqual([p.editing(), p.items()], [null, []]);
	}
});

test('a saved edit and Exit without saving ask nothing', async () => {
	const p = await routed();
	p.go('create-order', 'edit', 'SI-1');
	await p.edit('SI-1');
	typeInForm(p);
	p.app.$body.find('#edit-exit').click();
	assert.deepStrictEqual([p.at(), p.editing(), p.asked.length], ['create-order', null, 0]);
	await tick();

	p.go('create-order', 'edit', 'SI-1');
	await p.edit('SI-1');
	typeInForm(p);
	p.app._submitEdit();
	await tick();
	await p.desk.take(/update_order$/).reply({ ok: true, replaced: 'SI-1', sales_invoice: 'SI-3' });
	p.go('create-order');
	assert.deepStrictEqual([p.editing(), p.asked.length], [null, 0]);
});

test('a draft opened by address waits for the answer, and still loads after a no', async () => {
	const p = await routed();
	await p.phoneOrder();
	p.go('create-order', 'draft', 'D-1');
	p.asked.pop().no();
	assert.deepStrictEqual([p.at(), p.items()], ['create-order', ['ACC']]);
	p.go('create-order', 'draft', 'D-1');
	p.asked.pop().yes();
	await p.draft();
	assert.deepStrictEqual(p.items(), ['OLD']);
	p.go('create-order', 'draft', 'D-1');
	assert.strictEqual(p.desk.count(/get_order_draft$/), 0, 'loaded once per address');
});

test('an order saved as a draft can be left without a question until it is changed again', async () => {
	const p = await routed();
	await p.phoneOrder();
	typeInForm(p);
	p.app._saveDraft();
	await p.desk.take(/save_order_draft$/).reply({ name: 'D-1', title: 'Alice' });
	assert.strictEqual(p.app._unsaved(), false);
	typeInForm(p);
	assert.strictEqual(p.app._unsaved(), true);
	p.app._saveDraft();
	await p.desk.take(/save_order_draft$/).reply({ name: 'D-1', title: 'Alice' });
	p.app._addLine(line('NEW'));
	assert.strictEqual(p.app._unsaved(), true);
});

test('a question the clerk walks away from does not pull them back', async () => {
	const p = await routed();
	await p.phoneOrder();
	p.go('create-order', 'edit', 'SI-1');
	p.go('pending-dispositions');   // Back: Frappe closes the open question
	p.asked.pop().no();
	assert.strictEqual(p.at(), 'pending-dispositions');
	assert.deepStrictEqual(p.items(), ['ACC']);
});

test('Verify FFL says verified only when the ATF answered', async () => {
	const p = await open();
	const verify = async (message) => {
		p.desk.messages.length = 0;
		p.app._verify({ get_value: () => '1-99-888-01-XX-65432' });
		await p.desk.take(/verify_ffl$/).reply(message);
		return p.said();
	};
	assert.strictEqual(await verify({ ok: true, status: 'Verified', error: null }), 'alert: FFL verified.');
	assert.match(await verify({ ok: true, status: 'Failed', error: 'down' }), /^alert: No answer from the ATF/);
});

// Books an order the server answers with `answer`: what the Order Created dialog says.
async function created(p, answer) {
	p.app._addLine(line('ACC'));
	await p.set('customer', 'ALICE');
	p.submit();
	await tick();
	await p.desk.take(CREATE).reply({ ...booked, email_to: 'alice@x.test', ...answer });
	return p.desk.dialogs.at(-1).$body.html();
}

test('Order Created says a receipt was emailed only when one went out', async () => {
	const p = await open();
	assert.match(await created(p, { receipt_queued: true }), /Receipt emailed to alice@x\.test/);
	assert.doesNotMatch(await created(p, { outstanding: 20, paid_amount: 0, receipt_queued: false }), /Receipt/);
});

test('Order Created sends the clerk to Pending Order only for an order that waits there', async () => {
	const p = await open();
	assert.match(await created(p, { complete: false }), /waits on .*Pending Order/);
	const done = await created(p, { complete: true });
	assert.match(done, /taken out of stock/);
	assert.doesNotMatch(done, /waits/);
});
