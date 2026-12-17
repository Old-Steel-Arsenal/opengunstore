'use strict';
const test = require('node:test');
const assert = require('node:assert');
const imp = require('../../public/js/item_member_prices.js');

const money = (v) => '$' + Number(v).toFixed(2);

const direct = { name: 'b1', plan: 'Basic', plan_name: 'Basic', active: 1, applies_to: 'Item', item: 'AMMO-9',
	benefit_type: 'Percent off', value: 10, uses_per_day: 0, days: null, source: 'Direct', via: null, editable: 1,
	member_price: 18 };
const viaGroup = { name: 'b2', plan: 'Premium', plan_name: 'Premium', active: 1, applies_to: 'Item Group',
	item_group: 'Ammunition', benefit_type: 'Amount off', value: 1.5, uses_per_day: 2, days: 'Sat, Sun',
	source: 'Item Group', via: 'Ammunition', editable: 0, member_price: 18.5 };

test('deal: each benefit type reads as the plan table would', () => {
	assert.strictEqual(imp.deal(direct, money), '10% off');
	assert.strictEqual(imp.deal(viaGroup, money), '$1.50 off');
	assert.strictEqual(imp.deal({ benefit_type: 'Fixed price', value: 0 }, money), '$0.00');
	assert.strictEqual(imp.deal({ benefit_type: 'Price-list price', price_list: 'Member' }, money), 'Price list Member');
});

test('source: blank for a row naming this record, else where it comes from', () => {
	assert.strictEqual(imp.source(direct), '');
	assert.strictEqual(imp.source(viaGroup), 'Item group Ammunition');
	assert.strictEqual(imp.source({ source: 'Price List', via: 'Member' }), 'Price list Member');
});

test('rowsHtml: a row naming the item has Edit and Remove; one from its group links to the group', () => {
	const html = imp.rowsHtml({ rows: [direct, viaGroup], plans: [{ name: 'Basic' }], can_edit: 1, list_rate: 20 },
		{ money, item: true });
	assert.match(html, /data-act="edit" data-name="b1"/);
	assert.match(html, /data-act="delete" data-name="b1"/);
	assert.doesNotMatch(html, /data-name="b2"/);
	assert.match(html, /href="\/app\/item-group\/Ammunition">Open group/);
	const viaList = imp.rowsHtml({ rows: [{ ...viaGroup, source: 'Price List', via: 'Member' }] }, { money, item: true });
	assert.match(viaList, /href="\/app\/membership-plan\/Premium">Open plan/);
	assert.match(html, /Regular price \$20\.00/);
	assert.match(html, /\$18\.50/);
	assert.match(html, /2 a day · Sat, Sun/);
	const monthly = imp.rowsHtml({ rows: [{ ...direct, uses_per_day: 2, uses_period: 'Month', for_guests: 1 }] },
		{ money: (v) => '$' + v, item: false });
	assert.match(monthly, /2 a month · for guests/);
	assert.match(html, /data-act="add"/);
});

test('rowsHtml: read-only — no buttons, no Add; an Item Group form has no Today column', () => {
	const html = imp.rowsHtml({ rows: [{ ...direct, editable: 0 }], plans: [], can_edit: 0 }, { money, item: false });
	assert.doesNotMatch(html, /data-act=/);
	assert.doesNotMatch(html, /Today/);
	assert.doesNotMatch(html, /Regular price/);
});

test('rowsHtml: rows by plan, then the lowest member price; columns no row fills are left out', () => {
	const rows = [{ ...direct, name: 'z', plan: 'Z', plan_name: 'Zeta', member_price: 1 },
		{ ...direct, name: 'a2', member_price: 15 }, { ...direct, name: 'a1', member_price: 12 }];
	const html = imp.rowsHtml({ rows }, { money, item: true });
	assert.deepStrictEqual([...html.matchAll(/data-name="(\w+)">Edit/g)].map((m) => m[1]), ['a1', 'a2', 'z']);
	assert.doesNotMatch(html, /<th>Limit<\/th>|<th>From<\/th>/);
});

test('rowsHtml: a row after a limited one of the same plan and pool reads "then"', () => {
	const limited = { ...direct, name: 'a1', uses_per_day: 2, member_price: 5 };
	const after = { ...direct, name: 'a2', member_price: 15 };
	const then = imp.rowsHtml({ rows: [after, limited] }, { money, item: true });
	assert.match(then, /<td><span class="text-muted">then<\/span><\/td>/);
	assert.ok(then.indexOf('data-name="a1"') < then.indexOf('data-name="a2"'));
	const byDay = imp.rowsHtml({ rows: [{ ...limited, uses_per_day: 0, days: 'Sat' }, after] }, { money, item: true });
	assert.match(byDay, />then</);
	// Never claimed: after an unlimited row, across the guest pool, or without today's prices (Item Group).
	assert.doesNotMatch(imp.rowsHtml({ rows: [{ ...limited, uses_per_day: 0 }, after] }, { money, item: true }), />then</);
	assert.doesNotMatch(imp.rowsHtml({ rows: [limited, { ...after, for_guests: 1 }] }, { money, item: true }), />then</);
	assert.doesNotMatch(imp.rowsHtml({ rows: [{ ...limited, member_price: undefined }, { ...after, member_price: undefined }] },
		{ money, item: false }), />then</);
	// Equal prices: the engine's order, by row name.
	const tie = imp.rowsHtml({ rows: [{ ...after, name: 'b2', member_price: 5 }, { ...limited, name: 'b1' }] }, { money, item: true });
	assert.ok(tie.indexOf('data-name="b1"') < tie.indexOf('data-name="b2"'));
});

test('rowsHtml: names are escaped; an inactive plan says so', () => {
	const html = imp.rowsHtml({ rows: [{ ...viaGroup, plan_name: '<b>x</b>', active: 0 }], can_edit: 0 }, { money, item: true });
	assert.match(html, /&lt;b&gt;x&lt;\/b&gt;/);
	assert.match(html, /\(inactive\)/);
});

test('args: a new row takes the picked plan; an edit keeps its row and plan', () => {
	const values = { plan: 'Basic', benefit_type: 'Fixed price', value: '12.5', uses_per_day: '2.7', days: '', label: '' };
	assert.deepStrictEqual(imp.args(values, { doctype: 'Item', name: 'AMMO-9' }), { doctype: 'Item', name: 'AMMO-9',
		plan: 'Basic', benefit: null, benefit_type: 'Fixed price', value: 12.5, uses_per_day: 2, days: null, label: null,
		uses_period: 'Day', for_guests: 0 });
	const edit = imp.args({ ...values, plan: 'Other', uses_per_day: -1 }, { doctype: 'Item', name: 'AMMO-9', row: direct });
	assert.strictEqual(edit.plan, 'Basic');
	assert.strictEqual(edit.benefit, 'b1');
	assert.strictEqual(edit.uses_per_day, 0);
	assert.strictEqual(imp.args({ ...values, days: ['Sat', 'Sun'] }, { doctype: 'Item', name: 'AMMO-9' }).days, 'Sat, Sun');
	assert.strictEqual(imp.args({ ...values, days: [] }, { doctype: 'Item', name: 'AMMO-9' }).days, null);
});
