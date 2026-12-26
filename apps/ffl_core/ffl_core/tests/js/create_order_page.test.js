'use strict';
// The Create Order page as the clerk drives it: its real class, with the server answering when the test says so.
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
		// The store's record of a buyer, as the page's lookup answers it.
		buyer: (record) => desk.take(CUSTOMER).reply(record),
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
