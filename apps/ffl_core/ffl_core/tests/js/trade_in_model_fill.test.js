'use strict';
// The POS Trade-in dialog: picking an Item filed before fills the gun's maker / model / caliber / type from it
// (ffl.tradeInModelFill in ffl_core.bundle.js; the picker rows come from receive_goods.search_items), and picking a
// seller fills in theirs. The bundle is desk code that does not load under Node, so each part is run alone.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const BUNDLE = fs.readFileSync(path.join(__dirname, '../../public/js/ffl_core.bundle.js'), 'utf8');
const [helper] = BUNDLE.match(/ffl\.TRADE_IN_MODEL_FIELDS = [\s\S]*?\n};\n/);
const ctx = { ffl: {} };
vm.runInNewContext(helper, ctx);
// Out of the vm realm into this one, so deepStrictEqual compares plain arrays.
const fill = (item) => JSON.parse(JSON.stringify(ctx.ffl.tradeInModelFill(item)));

test('a picked model fills the firearm fields', () => {
	const row = { item_code: 'GLOCK19-USED', manufacturer: 'Glock', model_name: '19', caliber: '9mm',
		firearm_type: 'Pistol', importer: 'X' };
	assert.deepStrictEqual(fill(row), [
		['manufacturer', 'Glock'], ['model_name', '19'], ['caliber', '9mm'], ['firearm_type', 'Pistol']]);
});

test('blank facts leave the typed values alone, and no pick fills nothing', () => {
	assert.deepStrictEqual(fill({ item_code: 'X', manufacturer: '', model_name: null, caliber: '45 ACP' }),
		[['caliber', '45 ACP']]);
	assert.deepStrictEqual(fill(null), []);
});

test('the dialog applies the fill on pick', () => {
	assert.match(BUNDLE, /ffl\.tradeInModelFill\(item\)\.forEach\(\(\[f, v\]\) => dialog\.set_value\(f, v\)\)/);
});

test('a "no serial" word plus a short number is asked about, a real serial is not', () => {
	const [code] = BUNDLE.match(/ffl\.madeUpSerials = [\s\S]*?\n};\n/);
	vm.runInNewContext(code, ctx);
	const words = ['none', 'none marked', 'nsn', 'no serial', 'n/a', 'unknown'];
	const odd = (list) => [...ctx.ffl.madeUpSerials(list, words)];
	const made = ['NSN0', 'nsn-1', 'NONE2', 'None Marked 3', 'NO SERIAL #12', 'N/A-1', 'NSN 0001'];
	assert.deepStrictEqual(odd(made), made);
	assert.deepStrictEqual(odd(['NSN', 'N12345', 'NS1234', 'NONE5A', 'ANSN1', 'NSN12345', 'NO1234', '12345', '', 'NSN (POS 0001)']), []);
	assert.deepStrictEqual(odd(undefined), []);
});

// The dialog itself, its fields as plain values; answers[customer] is held until the test sends it.
async function tradeInDialog(customer) {
	const [code] = BUNDLE.match(/\tasync function openTradeInDialog\(prefill\) {[\s\S]*?\n\t}\n/);
	const tick = () => new Promise((r) => { setTimeout(r, 2); });
	const asked = [];
	const wrapper = { find: () => wrapper, on: () => wrapper, val: () => wrapper };
	let dialog;
	class Dialog {
		constructor(config) {
			dialog = this;
			this.fields_dict = { item_code_picker: { $wrapper: wrapper } };
			this.values = {};
			config.fields.filter((f) => f.fieldname).forEach((f) => {
				this.values[f.fieldname] = f.default || '';
				this.fields_dict[f.fieldname] = this.fields_dict[f.fieldname] || { df: f };
			});
		}
		show() {}
		get_value(f) { return this.values[f]; }
		async set_value(f, v) {
			await null;
			this.values[f] = v;
			await (this.fields_dict[f].df.change || (() => {}))();
		}
	}
	const box = {
		__: (s) => s, setTimeout,
		frappe: { ui: { Dialog }, boot: {}, user: { has_role: () => true }, datetime: {},
			call: (o) => { asked.push({ customer: o.args.customer, reply: (message) => { o.callback({ message }); return tick(); } }); } },
		ffl: { FIREARM_TYPE_OPTIONS: '', FirearmItemPicker: class {} },
	};
	box.window = box;
	if (customer) box.cur_pos = { frm: { doc: { customer } } };
	vm.runInNewContext(`${code}; this.open = openTradeInDialog;`, box);
	await box.open();
	return { dialog, asked, async set(f, v) { dialog.set_value(f, v); await tick(); },
		answer: (name, message) => asked.splice(asked.findIndex((a) => a.customer === name), 1)[0].reply(message),
		seller: () => Object.fromEntries(Object.entries(dialog.values)
			.filter(([f, v]) => /^(source|id)_/.test(f) && v)) };
}
const SMITH = { source_first_name: 'John', source_middle_name: 'Q', source_last_name: 'Smith', source_address_line1: '1 First St',
	source_city: 'Austin', source_state: 'TX', source_zip: '78701' };
const SMYTH = { source_first_name: 'Jon', source_last_name: 'Smyth', source_city: 'Reno', source_state: 'NV' };

test('another seller picked in the dialog: nothing of the one before stays, ID number included', async () => {
	const d = await tradeInDialog('Smith');   // the register's customer, filled in as the dialog opens
	await d.answer('Smith', SMITH);
	await d.set('id_type', 'Passport');
	await d.set('id_number', 'SMITH-1');
	await d.set('source_name', 'Smyth');
	await d.answer('Smyth', SMYTH);
	assert.deepStrictEqual(d.seller(), { source_name: 'Smyth', source_first_name: 'Jon', source_last_name: 'Smyth',
		source_city: 'Reno', source_state: 'NV', id_type: 'Driver License' });
});

test('a slow answer for the first seller is ignored, and details typed before a seller is picked stay', async () => {
	const d = await tradeInDialog();
	await d.set('source_first_name', 'Jonny');
	await d.set('id_number', 'NV-1');
	await d.set('source_name', 'Smyth');
	await d.answer('Smyth', SMYTH);
	assert.strictEqual(d.seller().source_first_name, 'Jonny');
	assert.strictEqual(d.seller().id_number, 'NV-1');

	const late = await tradeInDialog('Smith');
	await late.set('source_name', 'Smyth');
	await late.answer('Smyth', SMYTH);
	await late.answer('Smith', SMITH);
	assert.deepStrictEqual([late.seller().source_last_name, late.seller().source_state, late.seller().source_zip],
		['Smyth', 'NV', undefined]);
});
