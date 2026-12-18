'use strict';
// Register quick access: reorder, add without duplicates up to the cap, stock text, the save
// payload, and when the tiles stand in for ERPNext's item list.
const test = require('node:test');
const assert = require('node:assert');
const qa = require('../../public/js/pos_quick_access.js');

const t = (code) => ({ item_code: code });

test('moveItem moves one tile and leaves the rest in order; out of range changes nothing', () => {
	const codes = (xs) => xs.map((x) => x.item_code);
	assert.deepStrictEqual(codes(qa.moveItem([t('a'), t('b'), t('c')], 0, 2)), ['b', 'c', 'a']);
	assert.deepStrictEqual(codes(qa.moveItem([t('a'), t('b'), t('c')], 2, 0)), ['c', 'a', 'b']);
	assert.deepStrictEqual(codes(qa.moveItem([t('a'), t('b')], 0, 5)), ['a', 'b']);
});

test('addItems skips what the tab has and stops at the cap', () => {
	assert.deepStrictEqual(qa.addItems([t('a')], [t('a'), t('b'), t('b')]).map((x) => x.item_code), ['a', 'b']);
	const full = Array.from({ length: qa.MAX_TILES }, (_, i) => t('x' + i));
	assert.strictEqual(qa.addItems(full, [t('new')]).length, qa.MAX_TILES);
});

test('stock text: none for a non-stock item, K past 999; low at 5 and under', () => {
	assert.strictEqual(qa.stockLabel(null), '');
	assert.strictEqual(qa.stockLabel(4), '4');
	assert.strictEqual(qa.stockLabel(2400), '2.4K');
	assert.ok(qa.isLow(5) && qa.isLow(0) && !qa.isLow(6) && !qa.isLow(null));
});

test('payload keeps tab and tile order as codes', () => {
	assert.deepStrictEqual(qa.payload([{ name: 'Ammo', items: [t('b'), t('a')] }]), [{ name: 'Ammo', items: ['b', 'a'] }]);
});

test('tiles show on a tab until a search is typed; All items and editing as expected', () => {
	assert.strictEqual(qa.showTiles(0, '', false), true);
	assert.strictEqual(qa.showTiles(0, ' 9mm', false), false);
	assert.strictEqual(qa.showTiles(-1, '', false), false);
	assert.strictEqual(qa.showTiles(0, '9mm', true), true);
});
