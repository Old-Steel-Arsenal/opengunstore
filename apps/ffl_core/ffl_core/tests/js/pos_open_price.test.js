'use strict';
const test = require('node:test');
const assert = require('node:assert');
const op = require('../../public/js/pos_open_price.js');

const item = { item_code: 'SERVICE', rate: '0' };
const doc = { customer: 'Walk-in', selling_price_list: 'Standard Selling' };
const settings = { allow_rate_change: 1 };

test('mayAsk: an unpriced item on a register that allows a rate change', () => {
	assert.strictEqual(op.mayAsk(item, doc, settings), true);
	assert.strictEqual(op.mayAsk({ item_code: 'SERVICE' }, doc, settings), true);
	assert.strictEqual(op.mayAsk({ ...item, rate: '25' }, doc, settings), false);
	assert.strictEqual(op.mayAsk({ ...item, serial_no: 'SN1' }, doc, settings), false);
	assert.strictEqual(op.mayAsk(item, doc, { allow_rate_change: 0 }), false);
	assert.strictEqual(op.mayAsk(item, { ...doc, customer: '' }, settings), false);
	assert.strictEqual(op.mayAsk(item, { ...doc, is_return: 1 }, settings), false);
	[null, undefined, {}].forEach((v) => assert.strictEqual(op.mayAsk(v, doc, settings), false));
});

test('validPrice: a positive amount in cents, else 0', () => {
	assert.strictEqual(op.validPrice(75), 75);
	assert.strictEqual(op.validPrice('12.345'), 12.35);
	['', null, undefined, 0, -5, 0.001, 'abc'].forEach((v) => assert.strictEqual(op.validPrice(v), 0));
});

test('ask: the typed price, null on cancel or 0, 0 when the server says not to ask', async () => {
	let answer = true;
	let typed;
	global.__ = (s) => s;
	global.frappe = {
		call: async () => ({ message: answer }),
		utils: { escape_html: (s) => s },
		ui: { Dialog: class {
			constructor(o) { this.o = o; }
			show() { if (typed === 'cancel') this.hide(); else this.o.primary_action({ price: typed }); }
			hide() { this.onhide(); }
		} },
	};
	typed = 80;
	const [first, second] = await Promise.all([op.ask(item, doc), op.ask(item, doc)]);
	assert.strictEqual(first, 80);
	assert.strictEqual(second, null, 'a second tap while the box is open adds nothing');
	typed = 'cancel';
	assert.strictEqual(await op.ask(item, doc), null);
	typed = 0;
	assert.strictEqual(await op.ask(item, doc), null);
	answer = false;
	assert.strictEqual(await op.ask(item, doc), 0);
	delete global.frappe;
	delete global.__;
});
