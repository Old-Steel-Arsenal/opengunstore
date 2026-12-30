'use strict';
// The Pending Order page as the clerk sees it: its real class, with the four order lists answered by the test.
const test = require('node:test');
const assert = require('node:assert');
const { openPage, tick } = require('./desk_page_harness.js');

const COUNTER = 'ffl_core.api.manual_order.list_pending_dispositions';
const WEB = 'ffl_woo_sync.woocommerce.fulfillment.list_pending_web_orders';
const GUNBROKER = 'ffl_integrations.gunbroker.fulfillment.list_pending_gb_orders';
const PREORDERS = 'ffl_core.preorder.list_preorders';
const LISTS = [COUNTER, WEB, GUNBROKER, PREORDERS];
const counterOrder = { source: 'sales_invoice', sales_invoice: 'SI-1', customer: 'ANN', customer_name: 'Ann', stage: 'ready_ship',
	paid: true, posting_date: '2026-01-02' };

// answers: {method: rows, or 'fail'}; a list left out answers with no rows.
async function open(answers = {}, versions) {
	const p = await openPage('pending_dispositions', 'PendingDispositionsApp', {
		auto: { 'ffl_core.customer_flags.banned_order_rows': () => ({}) } });
	Object.assign(globalThis.frappe.ui, { badge: { html: ({ label }) => `[${label}]` } });
	p.answer = async (now) => {
		for (const method of LISTS) {
			const call = p.desk.take(new RegExp(`${method.replaceAll('.', '\\.')}$`));
			if (call && now[method] === 'fail') await call.fail(true);
			else if (call) await call.reply(now[method] || []);
		}
		await tick();
	};
	p.reload = async (now) => { p.app._load(); await p.answer(now); };
	p.page = () => p.app.$body.find('#list').html();
	await p.answer({});
	if (versions) globalThis.frappe.boot.versions = versions;
	if (Object.keys(answers).length || versions) await p.reload(answers);
	return p;
}

test('a list that could not be loaded is named, never shown as no orders', async () => {
	const p = await open({ [COUNTER]: [counterOrder], [WEB]: 'fail' });
	assert.match(p.page(), /Could not load: web orders\./);
	assert.match(p.page(), /Ann/, 'the lists that answered are there');

	await p.reload({ [WEB]: 'fail', [GUNBROKER]: 'fail' });
	assert.match(p.page(), /Could not load: web orders, GunBroker orders\./);
	assert.doesNotMatch(p.page(), /No open orders/);

	await p.reload(Object.fromEntries(LISTS.map((m) => [m, 'fail'])));
	assert.match(p.page(), /Could not load: counter orders, web orders, GunBroker orders, pre-orders\./);
	assert.doesNotMatch(p.page(), /No open orders/);

	await p.reload({ [COUNTER]: [counterOrder], [WEB]: 'fail' });
	p.app.filter = 'woo';
	p.app._render(p.app.rows);
	assert.doesNotMatch(p.page(), /No orders match/);
	p.app.filter = 'all';

	await p.reload({});
	assert.doesNotMatch(p.page(), /Could not load/);
	assert.match(p.page(), /No open orders/);
});

test('a store without the GunBroker or web app has no such list, not a failed one', async () => {
	const p = await open({}, { frappe: '16', ffl_core: '1' });
	p.app._load();
	assert.strictEqual(p.desk.count(/list_pending_web_orders|list_pending_gb_orders/), 0);
	await p.answer({});
	assert.match(p.page(), /No open orders/);
});

// A web order's card: the buttons that can be pressed and what the card says above the facts.
const webOrder = { source: 'woo', woo_online_order: 'WOO-1', woo_order_id: '1001', customer: 'BO', customer_name: 'Bo', stage: 'blocked',
	paid: true, needs_disposition: true, pending_serials: [{ item_code: 'GUN', serial: 'SN1' }], destination_ffl: '1-23',
	posting_date: '2026-01-02' };
const dispose = (p) => (/<button class="[^"]*btn-dispose"[^>]*>/.exec(p.page()) || [''])[0];
const why = (p) => /<div class="why">([\s\S]*?)<div class="meta facts">/.exec(p.page())[1].replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();

test('Dispose waits for a receiving FFL and for a refused serial, and the card says which', async () => {
	const p = await open({ [WEB]: [{ ...webOrder, stage: 'ready_ship' }] });
	assert.doesNotMatch(dispose(p), /disabled/);

	const noFfl = 'Add the receiving FFL on the WooCommerce order';
	await p.reload({ [WEB]: [{ ...webOrder, destination_ffl: null, ffl_missing: true, blocked_reason: noFfl }] });
	assert.match(dispose(p), /disabled/);
	assert.strictEqual(why(p), noFfl);

	const refused = 'Entered serial SN9 is not in the POS. If SN1 ships, save that serial on the WooCommerce order.';
	await p.reload({ [WEB]: [{ ...webOrder, serial_errors: [{ error: refused }], blocked_reason: refused }] });
	assert.match(dispose(p), /disabled/);
	assert.strictEqual(why(p), refused);
});

test('a serial problem is told once, in the server\'s words', async () => {
	const waiting = { ...webOrder, needs_disposition: false, awaiting_serial: true, awaiting_serial_lanes: ['local'], pending_serials: [] };
	const antique = 'This antique is awaiting its serial. Enter it on the WooCommerce order.';
	const p = await open({ [WEB]: [{ ...waiting, serial_errors: [{ error: antique }], blocked_reason: antique }] });
	assert.strictEqual(why(p), antique);

	await p.reload({ [WEB]: [{ ...waiting, serial_errors: [{ error: antique }], blocked_reason: 'RSR short-shipped SKU-1' }] });
	assert.strictEqual(why(p), `${antique} RSR short-shipped SKU-1`, 'another reason is not hidden by it');

	await p.reload({ [WEB]: [{ ...waiting, serial_errors: [{}], blocked_reason: 'Serial rejected' }] });
	assert.strictEqual(why(p), 'Serial rejected. Correct it on the WooCommerce order.');

	await p.reload({ [WEB]: [waiting] });
	assert.strictEqual(why(p), 'Awaiting serial from WooCommerce.');
});

test('Dispose on a GunBroker order with a line that matched no gun stays: it looks for the gun again', async () => {
	const p = await open({ [GUNBROKER]: [{ source: 'gunbroker', gunbroker_order: 'GB-1', gb_order_id: '7', customer_name: 'Cy',
		stage: 'blocked', paid: true, needs_disposition: true, destination_ffl: '1-23', posting_date: '2026-01-02',
		serial_errors: [{ error: 'No gun here matches SKU X.' }] }] });
	assert.doesNotMatch(dispose(p), /disabled/);
	assert.strictEqual(why(p), 'No gun here matches SKU X. Clear the serial problem, then dispose.');
});

test('an FFL nobody has checked is not called valid', async () => {
	const p = await open({ [WEB]: [{ ...webOrder, stage: 'ready_ship', ffl_checked: false }] });
	assert.match(p.page(), /to 1-23, FFL not checked/);
	assert.doesNotMatch(dispose(p), /disabled/);
	await p.reload({ [WEB]: [{ ...webOrder, stage: 'ready_ship', ffl_checked: true }] });
	assert.match(p.page(), /to 1-23, <span class="pd-good">FFL valid<\/span>/);
	await p.reload({ [COUNTER]: [{ ...counterOrder, destination_ffl: '1-23' }] });   // a counter order's FFL always has its record
	assert.match(p.page(), /to 1-23, <span class="pd-good">FFL valid<\/span>/);
});

test('a distributor problem is told once, in the same words on a counter and a web card', async () => {
	const legs = { trouble: [{ kind: 'killed', distributor: 'RSR', detail: 'SKU-1', do_name: 'DO-1' }], distributor_orders: [], local: {} };
	const stuck = { stage: 'blocked', legs, blocked_reason: 'the same in the server\'s words' };
	const p = await open({ [COUNTER]: [{ ...counterOrder, ...stuck }] });
	assert.strictEqual(why(p), 'RSR cancelled SKU-1 (DO-1)');
	await p.reload({ [WEB]: [{ ...webOrder, ...stuck }] });
	assert.strictEqual(why(p), 'RSR cancelled SKU-1 (DO-1)');
});
