'use strict';
// The New arrivals page's kernel: which products can be ticked, how many, and when a campaign can be made.
const test = require('node:test');
const assert = require('node:assert');
const {
	narrEsc, narrSelectable, narrChip, narrToggle, narrKeep, narrCanCreate, narrDay, narrTime,
} = require('../../ffl_core/page/new_arrivals/new_arrivals.js');

const products = [
	{ id: 1, state: 'listable' }, { id: 2, state: 'out_of_stock' }, { id: 3, state: 'listable' },
	{ id: 4, state: 'unpublished' }, { id: 5, state: 'dropship' }, { id: 6, state: 'missing' }, { id: 7, state: '' },
	{ id: 8, state: 'listable' },
];
const view = { can_create: true, answered: true, coupon_error: null, max: 2 };

test('only a product the website says can be announced can be ticked', () => {
	assert.deepStrictEqual(products.filter(narrSelectable).map((p) => p.id), [1, 3, 8]);
	assert.deepStrictEqual(products.map(narrChip), ['', 'Sold', '', 'Unpublished', 'Drop-ship', 'Deleted', '', '']);
});

test('a click ticks and unticks, never past the most and never a product that cannot be announced', () => {
	assert.deepStrictEqual(narrToggle([], 1, products, 2), [1]);
	assert.deepStrictEqual(narrToggle([1], 1, products, 2), []);
	assert.deepStrictEqual(narrToggle([1, 3], 8, products, 2), [1, 3]);
	assert.deepStrictEqual(narrToggle([1, 3], 3, products, 2), [1]);
	for (const id of [2, 4, 5, 6, 7, 99]) assert.deepStrictEqual(narrToggle([1], id, products, 2), [1]);
});

test('after a reload: the offered picks until staff change them, then theirs without what is gone', () => {
	const offered = { products, picked: [1, 3], max: 8 };
	assert.deepStrictEqual(narrKeep(null, offered), [1, 3]);
	assert.deepStrictEqual(narrKeep([1, 2, 3, 99, 8], offered), [1, 3, 8]);
	assert.deepStrictEqual(narrKeep([1, 3, 8], { ...offered, max: 2 }), [1, 3]);
	assert.deepStrictEqual(narrKeep([], offered), []);   // staff unticked everything: it stays so
	assert.deepStrictEqual(narrKeep([1], { products: [], picked: [], max: 8 }), []);
	assert.deepStrictEqual(narrKeep(null, { products: [], picked: [], max: 8 }), []);
});

test('a campaign can be made from one to the most products, while the website answers and takes the coupon', () => {
	assert.strictEqual(narrCanCreate(view, [1]), true);
	assert.strictEqual(narrCanCreate(view, [1, 3]), true);
	assert.strictEqual(narrCanCreate(view, []), false);
	assert.strictEqual(narrCanCreate(view, [1, 3, 8]), false);
	assert.strictEqual(narrCanCreate({ ...view, answered: false }, [1]), false);
	assert.strictEqual(narrCanCreate({ ...view, coupon_error: 'The website has no coupon NOPE.' }, [1]), false);
	assert.strictEqual(narrCanCreate({ ...view, can_create: false }, [1]), false);
});

test('dates, times and text as the page prints them', () => {
	assert.strictEqual(narrDay('2026-12-05 14:03:11'), 'Dec 5');
	assert.strictEqual(narrDay(null), '');
	assert.strictEqual(narrTime('2026-12-09 14:40:11.123456'), '2:40 PM');
	assert.strictEqual(narrTime('2026-12-09 00:05:00'), '12:05 AM');
	assert.strictEqual(narrTime(''), '');
	assert.strictEqual(narrEsc('<b>"A" & \'B\'</b>'), '&lt;b&gt;&quot;A&quot; &amp; &#39;B&#39;&lt;/b&gt;');
});
