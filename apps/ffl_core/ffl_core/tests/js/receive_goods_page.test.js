'use strict';
// The Receive Goods page as the clerk drives it: its real class, with the server answering when the test says so.
const test = require('node:test');
const assert = require('node:assert');
const { openPage, tick } = require('./desk_page_harness.js');

const RECEIVE = /create_receive$/;
const ammo = (code) => ({ item_code: code, item_name: code, is_firearm: 0, has_serial_no: 0, last_rate: 2 });
const gun = (code) => ({ item_code: code, item_name: code, is_firearm: 1, has_serial_no: 1, last_rate: 500,
	manufacturer: 'Glock', model_name: '19', firearm_type: 'Pistol', caliber: '9mm' });

async function open(opts = {}) {
	const page = await openPage('receive_goods', 'ReceiveGoodsApp', { ...opts, auto: {
		'ffl_integrations.distributor.receive_bridge.list_incoming': () => ({ groups: [] }), ...(opts.auto || {}) } });
	const { app, desk } = page;
	app.fields.supplier.set_value('RSR');
	app.fields.source.set_value('Distributor');
	await tick();
	return Object.assign(page, {
		// Scan an item and fill its card in, without adding it.
		async card(item, serial) {
			app._showPending(item);
			if (serial) await app.pending.serialsCtrl.set_value(serial);
			await tick();
		},
		async add(item, serial) {
			await page.card(item, serial);
			await app._addPending();
			await tick();
		},
		onReceipt: () => app.lines.map((l) => l.item_code),
		sent: (call) => JSON.parse(call.args.payload).items.map((i) => i.item_code),
		said: () => desk.messages.join('\n'),
	});
}

test('a receive under way is sent once: a gun added meanwhile does not turn Submit back on, and stays for the next', async () => {
	const p = await open();
	await p.add(ammo('AMMO'));
	p.submit();
	await tick();
	const first = p.desk.take(RECEIVE);
	assert.deepStrictEqual(p.sent(first), ['AMMO']);

	await p.add(gun('GUN9'), 'S9');
	assert.strictEqual(p.ready(), false, 'Submit stays off while the first receipt is being booked');
	p.app._submitBuckets();
	await tick();
	assert.strictEqual(p.desk.count(RECEIVE), 0, 'nothing is sent twice');

	await first.reply({ ok: true, name: 'PR-1' });
	assert.deepStrictEqual(p.onReceipt(), ['GUN9'], 'the gun added meanwhile is still to receive');
	assert.strictEqual(p.app.fields.source.get_value(), 'Distributor');
	assert.strictEqual(p.ready(), true);
	p.submit();
	await tick();
	assert.deepStrictEqual(p.sent(p.desk.take(RECEIVE)), ['GUN9']);
});

test('a card opened while the receive runs is still there afterwards', async () => {
	const p = await open();
	await p.add(ammo('AMMO'));
	p.submit();
	await tick();
	await p.card(gun('GUN9'), 'S9');
	await p.desk.take(RECEIVE).reply({ ok: true, name: 'PR-1' });
	assert.strictEqual(p.app.pending && p.app.pending.item_code, 'GUN9');
	assert.strictEqual(p.app.$body.find('#pending-area').children().length, 1);
});

test('after a refused receive, or one Frappe reports nowhere but on the promise, the lines stay and Submit works again', async () => {
	for (const silent of [false, true]) {
		const p = await open();
		await p.add(ammo('AMMO'));
		p.submit();
		await tick();
		await p.desk.take(RECEIVE).fail(silent);
		assert.deepStrictEqual(p.onReceipt(), ['AMMO']);
		assert.match(p.said(), /Still on this page/);
		assert.strictEqual(p.ready(), true);
		p.submit();
		await tick();
		await p.desk.take(RECEIVE).reply({ ok: true, name: 'PR-1' });
		assert.deepStrictEqual(p.onReceipt(), []);
	}
});

test('an order bucket and the stock bucket each take only their own lines off the page', async () => {
	const p = await open();
	const order = { do_name: 'DO-1', line_name: 'L1', outstanding: 1, distributor: 'RSR', customer_name: 'Pat' };
	p.app._showPending(gun('GUN1'), order);
	await p.app.pending.serialsCtrl.set_value('S1');
	await tick();
	p.desk.pending.length = 0;   // the serial check against the order
	await p.app._addPending();
	await p.add(ammo('AMMO'));
	p.submit();
	await tick();
	await p.desk.take(/receive_lines$/).reply({ name: 'PR-1' });
	assert.deepStrictEqual(p.onReceipt(), ['AMMO']);
	assert.strictEqual(p.ready(), false);
	await p.desk.take(RECEIVE).fail();
	assert.deepStrictEqual(p.onReceipt(), ['AMMO'], 'the failed bucket stays');
	assert.strictEqual(p.ready(), true);
});

test('a private seller is asked about and paid once per receive', async () => {
	const p = await open();
	await p.app.fields.acquisition_source.set_value('Individual');
	for (const [field, value] of Object.entries({ seller_first_name: 'Pat', seller_last_name: 'Lee', seller_id_type: 'State ID',
		seller_id_number: '1', seller_address_line1: '1 First St', seller_city: 'Reno', seller_state: 'NV', seller_zip: '89501' })) {
		p.app.fields[field].set_value(value);
	}
	p.app.fields.seller_customer.set_value('Pat Lee');
	await tick();
	p.desk.pending.length = 0;   // the seller lookup
	await p.add(ammo('AMMO'));
	p.submit();
	await tick();
	await p.desk.take(/seller_payment_preview$/).reply({ pays: true, amount: 2, methods: ['Cash'] });
	const dialog = p.desk.dialogs.pop();
	globalThis.ffl.payoutProblem = () => '';
	dialog.config.primary_action({ method: 'Cash' });
	await tick();
	const first = p.desk.take(RECEIVE);
	assert.strictEqual(JSON.parse(first.args.payload).seller_payment_method, 'Cash');
	p.app._submitBuckets();
	await tick();
	assert.strictEqual(p.desk.count(RECEIVE), 0);
	await first.fail();
	p.submit();
	await tick();
	assert.strictEqual(p.desk.count(/seller_payment_preview$/), 1, 'the retry asks how the seller is paid again');
});

const SELLERS = {
	Smith: { source_first_name: 'John', source_middle_name: 'Q', source_last_name: 'Smith', source_suffix: 'Jr',
		source_address_line1: '1 First St', source_city: 'Austin', source_state: 'TX', source_zip: '78701' },
	Smyth: { source_first_name: 'John', source_last_name: 'Smyth', source_address_line1: '9 Ninth Ave', source_city: 'Reno',
		source_state: 'NV', source_zip: '89501' },
	Bare: { source_first_name: 'Bo', source_last_name: 'Bare' },
};

async function privateSeller() {
	const p = await open();
	await p.app.fields.acquisition_source.set_value('Individual');
	return Object.assign(p, {
		async set(field, value) { p.app.fields[field].set_value(value); await tick(); },
		answer: (name) => p.desk.take(/seller_defaults$/).reply(SELLERS[name]),
		// What the receipt would say of the seller: the filled-in fields only.
		seller() {
			const out = p.app._stockPayload([]);
			return Object.fromEntries(Object.entries(out).filter(([k, v]) => /^(seller|id)_/.test(k) && v));
		},
	});
}

test('another seller picked: nothing entered for the one before stays, ID and scan included', async () => {
	const p = await privateSeller();
	await p.set('seller_customer', 'Smith');
	await p.answer('Smith');
	await p.set('seller_id_type', 'Driver License');
	await p.set('seller_id_number', 'SMITH-DL');
	await p.set('seller_id_document', '/private/files/smith.jpg');
	await p.set('seller_address_line1', '1 First St Apt 4');   // corrected from Smith's ID
	await p.set('seller_customer', 'Smyth');
	assert.deepStrictEqual(p.seller(), { seller_customer: 'Smyth' }, 'before Smyth\'s own details arrive');
	assert.match(p.readiness(), /Seller \+ ID/);
	await p.answer('Smyth');
	assert.deepStrictEqual(p.seller(), { seller_customer: 'Smyth', seller_first_name: 'John', seller_last_name: 'Smyth',
		seller_address_line1: '9 Ninth Ave', seller_city: 'Reno', seller_state: 'NV', seller_zip: '89501' });

	await p.set('seller_customer', 'Bare');
	await p.answer('Bare');
	assert.deepStrictEqual(p.seller(), { seller_customer: 'Bare', seller_first_name: 'Bo', seller_last_name: 'Bare' },
		'a record without an address leaves it to be typed');
});

test('a slow answer for the seller picked first does not fill in the one picked after', async () => {
	const p = await privateSeller();
	await p.set('seller_customer', 'Smith');
	const slow = p.desk.take(/seller_defaults$/);
	await p.set('seller_customer', 'Smyth');
	await p.answer('Smyth');
	await slow.reply(SELLERS.Smith);
	assert.strictEqual(p.seller().seller_last_name, 'Smyth');
	assert.strictEqual(p.seller().seller_city, 'Reno');
});

test('details typed before any seller was picked stay, and so does everything when the same one is picked again', async () => {
	const p = await privateSeller();
	await p.set('seller_first_name', 'Jon');
	await p.set('seller_last_name', 'Smyth');
	await p.set('seller_id_number', 'NV-1');
	await p.set('seller_customer', 'Smyth');
	assert.strictEqual(p.desk.count(/seller_defaults$/), 0);
	await p.set('seller_customer', 'Smyth');   // a Link reports one pick more than once
	assert.deepStrictEqual(p.seller(), { seller_customer: 'Smyth', seller_first_name: 'Jon', seller_last_name: 'Smyth',
		id_number: 'NV-1' });
});

test('the seller picked first after a receive starts from a clean form', async () => {
	const p = await privateSeller();
	await p.set('seller_customer', 'Smith');
	await p.answer('Smith');
	p.app._resetForNext();
	await tick();
	await p.set('seller_first_name', 'Bo');
	await p.set('seller_customer', 'Bare');
	assert.deepStrictEqual(p.seller(), { seller_customer: 'Bare', seller_first_name: 'Bo' });
});

// Someone types in the open card, or in the open line: the event reaches the area around it, as in the browser.
const typeInCard = (p) => p.app.$body.find('#pending-area').trigger('input');
const typeInLine = (p) => p.app.$body.find('#lines-tbody').trigger('input');

test('Submit waits for the open item card: added or cancelled, never dropped', async () => {
	const p = await open();
	await p.add(gun('GUN1'), 'S1');
	assert.strictEqual(p.ready(), true);
	await p.card(gun('GUN2'), 'S2');
	assert.strictEqual(p.ready(), false);
	assert.match(p.readiness(), /Add or cancel the open item/);
	p.app.$body.find('#pending-area').find('#btn-cancel-pending').click();
	assert.strictEqual(p.ready(), true);
	await p.card(gun('GUN2'), 'S2');
	await p.app._addPending();
	assert.strictEqual(p.ready(), true);
	p.submit();
	await tick();
	assert.deepStrictEqual(p.sent(p.desk.take(RECEIVE)), ['GUN1', 'GUN2']);
});

test('a scan does not replace a card someone has typed in, and does replace an untouched one', async () => {
	const p = await open();
	await p.card(gun('GUN1'));
	p.desk.picker.onSelect(gun('GUN2'));
	await tick();
	await p.desk.take(/match_incoming$/).reply({ candidates: [] });
	assert.strictEqual(p.app.pending.item_code, 'GUN2');

	typeInCard(p);
	p.desk.picker.onSelect(gun('GUN3'));
	await tick();
	assert.strictEqual(p.desk.count(/match_incoming$/), 0);
	assert.strictEqual(p.app.pending.item_code, 'GUN2');
	assert.match(p.said(), /not on the receipt yet/);

	p.app._cancelPending();
	p.app._showPending(gun('GUN3'));
	assert.strictEqual(p.app.pending.item_code, 'GUN3');
	typeInCard(p);
	p.app._showPending(gun('GUN4'));   // an order lookup that answers after the card was filled in
	assert.strictEqual(p.app.pending.item_code, 'GUN3');
});

test('Submit waits for the open line, and one editor is open at a time', async () => {
	const p = await open();
	await p.add(ammo('A'));
	await p.add(ammo('B'));
	p.app._expandLineEdit(0);
	assert.strictEqual(p.ready(), false);
	assert.match(p.readiness(), /Save or cancel the open line/);
	p.app._expandLineEdit(1);
	await p.app._editing[1].qty.set_value(3);
	await p.app._editing[1].rate.set_value(2);
	await p.app._saveLineEdit(1);
	assert.strictEqual(p.app.lines[1].qty, 3);
	assert.strictEqual(p.ready(), true, 'the first editor closed when the second opened');
	p.app._expandLineEdit(0);
	p.app._collapseLineEdit(0);
	assert.strictEqual(p.ready(), true);
});

test('changes typed in a line are not lost to another line, a new item or a removal', async () => {
	const p = await open();
	await p.add(ammo('A'));
	await p.add(ammo('B'));
	p.app._expandLineEdit(0);
	const editor = p.app._editing[0];
	typeInLine(p);
	const kept = () => assert.strictEqual(p.app._editing[0], editor);
	p.app._expandLineEdit(1);
	kept();
	const $remove = p.app.$body.find('#lines-tbody').find('.btn-remove');
	$remove.dataset = { idx: '1' };
	$remove.click();
	kept();
	await p.add(ammo('C'));
	kept();
	assert.deepStrictEqual(p.onReceipt(), ['A', 'B']);
	assert.strictEqual(p.desk.messages.filter((m) => /not saved/.test(m)).length, 3);

	await editor.qty.set_value(5);
	await editor.rate.set_value(2);
	await p.app._saveLineEdit(0);
	await p.app._addPending();
	assert.deepStrictEqual(p.app.lines.map((l) => [l.item_code, l.qty]), [['A', 5], ['B', 1], ['C', 1]]);
	assert.strictEqual(p.desk.messages.filter((m) => /not saved/.test(m)).length, 3);
});

// The Receive button of a Distributor Order opens this page, which may have been loaded hours ago.
const INCOMING = 'ffl_integrations.distributor.receive_bridge.list_incoming';
const onTheWay = (name) => ({ groups: [{ label: 'Restock', orders: [{ do_name: name, distributor: 'RSR', outstanding: 1,
	lines: [{ line_name: `${name}-L1`, item_code: 'GUN9', item_name: 'GUN9', is_firearm: 1, has_serial_no: 1, outstanding: 1,
		unit_cost: 400, serials: ['S9'] }] }] }] });

test('an order placed after the page opened is staged from a fresh list', async () => {
	const p = await open();
	delete p.desk.auto[INCOMING];
	globalThis.frappe.route_options = { distributor_order: 'DO-NEW' };
	p.app._stageFromRoute();
	assert.deepStrictEqual(p.desk.messages, [], 'nothing is said before the list is in');
	await p.desk.take(/list_incoming$/).reply(onTheWay('DO-NEW'));
	assert.deepStrictEqual(p.onReceipt(), ['GUN9']);
	assert.match(p.said(), /DO-NEW is on the receipt/);

	globalThis.frappe.route_options = { distributor_order: 'DO-DONE' };
	p.app._stageFromRoute();
	await p.desk.take(/list_incoming$/).reply({ groups: [] });
	assert.match(p.said(), /DO-DONE has no outstanding lines/);
});

test('a list that does not load is not an order with nothing to receive, and a later refresh stages nothing', async () => {
	for (const silent of [false, true]) {
		const p = await open();
		delete p.desk.auto[INCOMING];
		globalThis.frappe.route_options = { distributor_order: 'DO-NEW' };
		p.app._stageFromRoute();
		await p.desk.take(/list_incoming$/).fail(silent);
		assert.doesNotMatch(p.said(), /no outstanding lines/);
		if (!silent) assert.match(p.said(), /DO-NEW is not on the receipt/);
		p.app._loadIncoming();
		await p.desk.take(/list_incoming$/).reply(onTheWay('DO-NEW'));
		assert.deepStrictEqual(p.onReceipt(), []);
	}
});

test('goods submitted the day after they were staged are dated that day, a picked date stays', async () => {
	const order = { do_name: 'DO-1', line_name: 'L1', outstanding: 1, distributor: 'RSR', customer_name: 'Pat' };
	for (const [picked, dated] of [[null, '2026-01-03'], ['2025-12-30', '2025-12-30']]) {
		const p = await open();
		p.app._showPending(gun('GUN1'), order);
		await p.app.pending.serialsCtrl.set_value('S1');
		await tick();
		p.desk.pending.length = 0;   // the serial check against the order
		await p.app._addPending();
		await p.add(ammo('AMMO'));
		if (picked) await p.app.fields.posting_date.set_value(picked);

		globalThis.frappe.datetime.now_date = () => '2026-01-03';   // the tab stayed open overnight
		p.submit();
		await tick();
		const held = p.desk.take(/receive_lines$/);
		assert.strictEqual(held.args.posting_date, dated);
		await held.reply({ name: 'PR-1' });
		assert.strictEqual(JSON.parse(p.desk.take(RECEIVE).args.payload).posting_date, dated);
	}
});

test('the date box itself moves on when the page is shown again with goods still on it', async () => {
	const p = await open();
	await p.add(ammo('AMMO'));
	globalThis.frappe.datetime.now_date = () => '2026-01-03';
	p.app._freshenDate();
	await tick();
	assert.strictEqual(p.app.fields.posting_date.get_value(), '2026-01-03');
});

// Receive whole order: an accessory is one staged row with every unit due, a gun one row per unit.
const parcel = (...lines) => ({ do_name: 'DO-1', distributor: 'RSR', lines: lines.map((l, i) => ({ line_name: `L${i}`, unit_cost: 2, serials: [], ...l })) });
const pmags = { item_code: 'PMAG', item_name: 'PMAG', is_firearm: 0, has_serial_no: 0, outstanding: 10 };
const glocks = { item_code: 'GUN1', item_name: 'GUN1', is_firearm: 1, has_serial_no: 1, outstanding: 2, serials: ['S1', 'S2'] };
const heldFor = (p, i) => p.app.lines[i].do_meta;

test('the card of a staged accessory opens with the units on its line', async () => {
	const p = await open();
	const order = parcel(pmags);
	p.app._loadOrderLines(order, order.lines);
	p.app._showPending(ammo('PMAG'), heldFor(p, 0));
	await tick();
	assert.strictEqual(p.app.pending.qtyCtrl.get_value(), 10);
	await p.app._addPending();
	assert.deepStrictEqual(p.app.lines.map((l) => [l.item_code, l.qty, l.ticked]), [['PMAG', 10, true]]);

	p.app._showPending(ammo('PMAG'), heldFor(p, 0));
	assert.strictEqual(p.app.pending.qty, 1, 'nothing left on the line to check: one more unit');
	p.app._cancelPending();
	p.app._showPending(ammo('AMMO'));
	assert.strictEqual(p.app.pending.qty, 1);
});

test('a staged row saved in the line editor is checked, and the next gun scanned leaves it alone', async () => {
	const p = await open();
	const order = parcel(glocks);
	p.app._loadOrderLines(order, order.lines);
	const unchecked = () => (p.app.$body.find('#lines-tbody').html().match(/Not checked yet/g) || []).length;
	assert.strictEqual(unchecked(), 2);

	p.app._expandLineEdit(0);
	await tick();
	const editor = p.app._editing[0];
	for (const [field, value] of Object.entries({ manufacturer: 'Glock', model_name: '19', firearm_type: 'Pistol', caliber: '9mm' })) {
		await editor[field].set_value(value);
	}
	await p.app._saveLineEdit(0);
	assert.strictEqual(unchecked(), 1);

	p.app._showPending(gun('GUN1'), heldFor(p, 0));
	await p.app.pending.serialsCtrl.set_value('S2');
	await p.app._addPending();
	assert.deepStrictEqual(p.app.lines.map((l) => l.serials), [['S1'], ['S2']]);
	assert.strictEqual(unchecked(), 0);
});

test('Add to Receipt straight from the serial box: the serial is read and checked against the open orders first', async () => {
	const other = { kind: 'do', do_name: 'DO-2', line_name: 'L2', serials: ['S2'] };
	const p = await open({ auto: { 'ffl_integrations.distributor.receive_bridge.match_incoming': () => ({ candidates: [other] }) } });
	await p.card(gun('GUN9'));
	p.app.pending.do_meta = { kind: 'do', do_name: 'DO-1', line_name: 'L1', serials: ['S1'] };
	const box = p.app.pending.serialsCtrl;
	const change = box.df.change;
	box.df.change = () => {};          // the browser runs it after the click
	await box.set_value('S2');
	await p.app._addPending();
	await tick();
	assert.deepStrictEqual(p.app.lines.map((l) => [l.serials, l.do_line]), [[['S2'], 'L2']]);
	assert.doesNotThrow(change);
});
