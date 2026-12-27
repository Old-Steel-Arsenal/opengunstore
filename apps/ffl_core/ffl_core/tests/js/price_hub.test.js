'use strict';
// Price Hub's chart arithmetic (ffl_integrations .../page/price_hub/price_hub.js):
// round gridlines, the cost a pointer reads at a moment, and the "at its low" mark.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const src = fs.readFileSync(path.join(__dirname,
	'../../../../ffl_integrations/ffl_integrations/ffl_integrations/page/price_hub/price_hub.js'), 'utf8');
const ctx = { module: { exports: {} }, frappe: { pages: { 'price-hub': {} } },
	__: (s, args = []) => s.replace(/\{(\d+)\}/g, (m, i) => args[i]) };
vm.createContext(ctx);
vm.runInContext(src, ctx);
const { ticks, costAt, atLow, orderCell } = ctx.module.exports;

test('gridlines are round and cover the range', () => {
	assert.deepStrictEqual(Array.from(ticks(246.1, 258.5)), [245, 250, 255, 260]);
	assert.deepStrictEqual(Array.from(ticks(0.42, 0.49)), [0.42, 0.44, 0.46, 0.48, 0.5]);
	const flat = ticks(199, 199);
	assert.ok(flat[0] <= 199 && flat[flat.length - 1] >= 199 && flat.length >= 2);
});

test('a cost holds until the next sample and is unknown in a break', () => {
	const s = { segments: [[{ t: 10, cost: 5 }, { t: 20, cost: 4 }], [{ t: 40, cost: 3 }, { t: 50, cost: 3 }]] };
	assert.strictEqual(costAt(s, 10), 5);
	assert.strictEqual(costAt(s, 19), 5);
	assert.strictEqual(costAt(s, 20), 4);
	assert.strictEqual(costAt(s, 30), null);   // between segments: not observed
	assert.strictEqual(costAt(s, 45), 3);
	assert.strictEqual(costAt(s, 5), null);
	assert.strictEqual(costAt({ segments: [[]] }, 1), null);
});

test('at its low only when the window saw the cost move', () => {
	assert.strictEqual(atLow({ last_cost: 9, low_cost: 9, high_cost: 10 }), true);
	assert.strictEqual(atLow({ last_cost: 10, low_cost: 9, high_cost: 10 }), false);
	assert.strictEqual(atLow({ last_cost: 9, low_cost: 9, high_cost: 9 }), false);
	assert.strictEqual(atLow({ last_cost: null, low_cost: null, high_cost: null }), false);
});

test('an offer with no stock cannot be added, only taken back', () => {
	assert.match(orderCell({ qty: 3 }, 0, 2), /value="2"[^]*btn-add/);
	assert.strictEqual(orderCell({ qty: 0 }, 0), '');
	const inCart = orderCell({ qty: 0 }, 4);   // it ran out after it was added
	assert.match(inCart, /4 in cart[^]*btn-undo/);
	assert.doesNotMatch(inCart, /btn-add|<input/);
});

// Read as text (the page needs a desk to run): the two races the page guards against.
test('an Enter or a scan still opens the product when a typed search answers instead', () => {
	assert.match(src, /if \(open\) this\._openNext = true;/);
	assert.match(src, /error: \(\) => \{ this\._openNext = false; \},/);
	assert.match(src, /const opening = this\._openNext;\s+this\._openNext = false;\s+if \(this\.rows\.length && opening\) this\.select/);
});

test('only the latest period asked for is drawn', () => {
	assert.match(src, /const seq = this\._detailSeq = \(this\._detailSeq \|\| 0\) \+ 1;/);
	assert.match(src, /if \(row !== this\.row \|\| seq !== this\._detailSeq\) return;/);
});

// The page's own search() on a page without a desk: the box holds a UPC, the browser's copy says the catalog is off.
function searchWhileOff(answers) {
	let off = true;
	const calls = [];
	const hits = [];
	const page = Object.create(vm.runInContext('PriceHubApp', ctx).prototype);
	Object.assign(page, { rows: [], $box: { val: () => '0123456789012' },
		$body: { find: (sel) => ({ empty() {}, html: (h) => { if (sel === '.hits') hits.push(h); } }) } });
	let asked = 0;
	ctx.window = ctx;
	ctx.ffl = { capabilities: { isOff: () => off, notice: () => 'not set up',
		refresh: async () => { off = answers[Math.min(asked, answers.length - 1)]; asked += 1; } } };
	ctx.frappe.call = (request) => calls.push(request);
	return { page, calls, hits, asked: () => asked };
}
const settled = () => new Promise((resolve) => { setTimeout(resolve, 5); });

test('a product link searches when the catalog was switched on after the desk was loaded', async () => {
	const t = searchWhileOff([false]);
	t.page.search(true);
	await settled();
	assert.strictEqual(t.calls.length, 1);
	assert.strictEqual(t.calls[0].args.query, '0123456789012');
	assert.strictEqual(t.page._openNext, true);
});

test('a catalog that is still off is asked about once, not searched', async () => {
	const t = searchWhileOff([true]);
	t.page.search(true);
	await settled();
	assert.strictEqual(t.calls.length, 0);
	assert.strictEqual(t.asked(), 1);
	assert.strictEqual(t.hits[t.hits.length - 1], 'not set up');
});
