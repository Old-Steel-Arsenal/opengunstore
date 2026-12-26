'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../public/js/item_form.js'), 'utf8');
const tick = () => new Promise((resolve) => { setTimeout(resolve, 5); });

// Opens Adjust Quantity on a saved item. A dialog value set by code runs the field's onchange, as in Frappe;
// a server call waits in `calls` until the test answers it.
async function openAdjust({ posWarehouse }) {
	const buttons = new Map();
	const calls = [];
	let dialog, refresh;
	class Dialog {
		constructor(options) {
			dialog = this;
			this.options = options;
			this.values = {};
			this.fields_dict = {};
			options.fields.forEach((df) => {
				const typing = [];
				if (df.default !== undefined) this.values[df.fieldname] = df.default;
				this.fields_dict[df.fieldname] = { df, input: { focus() {} }, $input: { on: (event, fn) => { if (event === 'input') typing.push(fn); } }, typing };
			});
		}
		show() {}
		hide() {}
		get_value(name) { return this.values[name]; }
		async set_value(name, value) {
			await null;
			if (this.values[name] === value) return;
			this.values[name] = value;
			const { df } = this.fields_dict[name];
			if (df.onchange) df.onchange();
		}
		type(name, text) {
			this.values[name] = text === '' ? null : Number(text);
			this.fields_dict[name].typing.forEach((fn) => fn({ target: { value: text } }));
		}
	}
	const frappe = {
		user: { has_role: () => true },
		defaults: { get_user_default: () => 'Co' },
		db: { get_list: async () => (posWarehouse ? [{ warehouse: posWarehouse }] : []) },
		ui: { form: { on: (doctype, handlers) => { if (doctype === 'Item') refresh = handlers.refresh; } }, Dialog },
		call: (request) => { calls.push(request); },
		show_alert() {},
	};
	vm.runInNewContext(source, {
		frappe, setTimeout, window: { gunstore: { renderPhotoManager() {}, customizeImageGalleryGrid() {} } },
		__: (text, args = []) => text.replace(/\{(\d+)\}/g, (_, i) => args[i]),
	});
	refresh({
		doc: { name: 'AMMO-1', item_code: 'AMMO-1', is_stock_item: 1, actual_qty: 188 },
		is_new: () => false, add_custom_button: (label, fn) => buttons.set(label, fn),
	});
	buttons.get('Adjust Quantity')();
	await tick();
	return {
		dialog, calls,
		async answer(warehouse, qty) {
			const at = calls.findIndex((c) => c.args.warehouse === warehouse);
			assert.ok(at >= 0, `no question about ${warehouse}`);
			calls.splice(at, 1)[0].callback({ message: qty });
			await tick();
		},
		async pick(warehouse) { await dialog.set_value('warehouse', warehouse); await tick(); },
	};
}

test('Adjust Quantity prefills the count of the chosen warehouse, never the total of all of them', async () => {
	const form = await openAdjust({ posWarehouse: 'Stores' });
	assert.equal(form.dialog.get_value('new_qty') ?? null, null);
	await form.answer('Stores', 0);
	assert.equal(form.dialog.get_value('new_qty'), 0);
	await form.pick('Showroom');
	assert.equal(form.dialog.get_value('new_qty'), null, 'the count of the last warehouse is gone at once');
	await form.answer('Showroom', 188);
	assert.equal(form.dialog.get_value('new_qty'), 188);
});

test('Adjust Quantity: no warehouse, no number', async () => {
	const form = await openAdjust({ posWarehouse: null });
	assert.equal(form.dialog.get_value('new_qty') ?? null, null);
	assert.equal(form.calls.length, 0);
});

test('Adjust Quantity keeps the number the clerk typed', async () => {
	const form = await openAdjust({ posWarehouse: 'Stores' });
	form.dialog.type('new_qty', '12');
	await form.answer('Stores', 3);
	assert.equal(form.dialog.get_value('new_qty'), 12);
	await form.pick('Showroom');
	assert.equal(form.dialog.get_value('new_qty'), 12);
	// Emptied again: the prefill is back.
	form.dialog.type('new_qty', '');
	await form.pick('Stores');
	await form.answer('Stores', 3);
	assert.equal(form.dialog.get_value('new_qty'), 3);
});

test('Adjust Quantity: a late answer about another warehouse is dropped', async () => {
	const form = await openAdjust({ posWarehouse: 'Stores' });
	await form.pick('Showroom');
	await form.answer('Showroom', 188);
	await form.answer('Stores', 4);
	assert.equal(form.dialog.get_value('new_qty'), 188);
});
