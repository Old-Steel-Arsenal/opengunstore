'use strict';
// Upload Photos by Serial: the Item form's button names the Item on every visit; the page is loaded only once.
const test = require('node:test');
const assert = require('node:assert');
const { openDesk, node, makeControl, tick } = require('./desk_page_harness.js');

const LIST = 'ffl_core.api.photos.serials_for_item';

test('each visit from an Item lists that Item\'s guns, whatever the last visit left on the page', async () => {
	const desk = openDesk({ auto: { [LIST]: () => [] } });
	const { frappe } = globalThis;
	const fields = {};
	frappe.ui.make_app_page = () => ({ body: node(), add_field(df) {
		fields[df.fieldname] = makeControl({ df });
		return fields[df.fieldname];
	} });
	require('../../ffl_core/page/serial_photos/serial_photos.js');
	const wrapper = frappe.pages['serial-photos'];
	let loaded = false;
	// As Frappe shows a page: loaded once, shown every time. -> the lists asked for, as [Item, Serial contains].
	const visit = async (options) => {
		desk.calls.length = 0;
		frappe.route_options = options;
		if (!loaded) wrapper.on_page_load(wrapper);
		loaded = true;
		if (wrapper.on_page_show) wrapper.on_page_show(wrapper);
		await tick();
		return desk.calls.map((c) => [c.args.item_code, c.args.search]);
	};
	const lists = async (options, item) => {
		const asked = await visit(options);
		assert.ok(asked.length, `${item} is listed`);
		asked.forEach((a) => assert.deepStrictEqual(a, [item, '']));
		assert.strictEqual(fields.item_code.get_value(), item);
		assert.strictEqual(frappe.route_options, null, 'not left for the next page');
	};
	await lists({ item_code: 'ITEM-A' }, 'ITEM-A');
	fields.search.set_value('A-SN');
	await tick();
	await lists({ item_code: 'ITEM-B' }, 'ITEM-B');
	assert.strictEqual(fields.search.get_value(), '');
	await lists({ item_code: 'ITEM-B' }, 'ITEM-B');

	fields.search.set_value('B-SN');
	await tick();
	assert.deepStrictEqual(await visit(null), [], 'from the Serial No list: the page is as it was left');
	assert.deepStrictEqual([fields.item_code.get_value(), fields.search.get_value()], ['ITEM-B', 'B-SN']);
});
