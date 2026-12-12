'use strict';
// The Featured products page's kernel: picking, paging, when a campaign can be made, what a card says.
const test = require('node:test');
const assert = require('node:assert');
const {
	narrEsc, narrToggle, narrMerge, narrCanCreate, narrDay, narrChip,
} = require('../../ffl_core/page/new_arrivals/new_arrivals.js');

const p = (id, extra = {}) => ({ id, name: `P${id}`, ...extra });
const view = { can_create: true, answered: true, coupon_error: null, max: 2 };

test('a click picks and unpicks, never past the most; picks keep the product as it was shown', () => {
	assert.deepStrictEqual(narrToggle([], p(1), 2), [p(1)]);
	assert.deepStrictEqual(narrToggle([p(1)], p(1), 2), []);
	assert.deepStrictEqual(narrToggle([p(1), p(3)], p(8), 2), [p(1), p(3)]);
	assert.deepStrictEqual(narrToggle([p(1), p(3)], p(3), 2), [p(1)]);
	assert.deepStrictEqual(narrToggle([p(1, { name: 'Old' })], p(1, { name: 'New' }), 2), []);
});

test('the first page replaces what is shown; a later one is added, each product once', () => {
	assert.deepStrictEqual(narrMerge([p(1), p(2)], 1, [p(3)]), [p(3)]);
	assert.deepStrictEqual(narrMerge([p(1), p(2)], 2, [p(2), p(3)]), [p(1), p(2), p(3)]);
	assert.deepStrictEqual(narrMerge([], 1, []), []);
});

test('a campaign can be made from one to the most products, while the website answers and takes the coupon', () => {
	assert.strictEqual(narrCanCreate(view, [p(1)]), true);
	assert.strictEqual(narrCanCreate(view, [p(1), p(3)]), true);
	assert.strictEqual(narrCanCreate(view, []), false);
	assert.strictEqual(narrCanCreate(view, [p(1), p(3), p(8)]), false);
	assert.strictEqual(narrCanCreate({ ...view, coupon_error: 'The website has no coupon NOPE.' }, [p(1)]), false);
	assert.strictEqual(narrCanCreate({ ...view, can_create: false }, [p(1)]), false);
	assert.strictEqual(narrCanCreate({ ...view, answered: false }, [p(1)]), false);
});

test('a card says when it was last featured, else whether the coupon leaves it out', () => {
	assert.strictEqual(narrChip(p(1, { featured_at: '2026-12-05 14:03:11', no_coupon: true })), 'Featured Dec 5');
	assert.strictEqual(narrChip(p(1, { featured_at: null, no_coupon: true })), 'No coupon');
	assert.strictEqual(narrChip(p(1, { featured_at: null, no_coupon: false })), '');
});

test('dates and text as the page prints them', () => {
	assert.strictEqual(narrDay('2026-12-05 14:03:11'), 'Dec 5');
	assert.strictEqual(narrDay(null), '');
	assert.strictEqual(narrEsc('<b>"A" & \'B\'</b>'), '&lt;b&gt;&quot;A&quot; &amp; &#39;B&#39;&lt;/b&gt;');
});
