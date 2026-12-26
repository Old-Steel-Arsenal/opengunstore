'use strict';
const test = require('node:test');
const assert = require('node:assert');
const mp = require('../../public/js/member_prices.js');

const listed = { rate: 30, price_list_rate: 30, discount_percentage: 0, discount_amount: 0,
	ffl_member_benefit: null, ffl_membership: null, ffl_benefit_customer: null, ffl_member_rate: 0, ffl_discount_reason: null };
const member = { rate: 24, price_list_rate: 30, discount_percentage: 20, discount_amount: 6,
	ffl_member_benefit: 'b1', ffl_membership: 'MEM-1', ffl_benefit_customer: 'C1', ffl_member_rate: 24,
	ffl_discount_reason: 'Member 20% (Basic)' };

test('rowFix: a line at list price takes the member price; the record goes in silently', () => {
	const fix = mp.rowFix({ ...listed }, member);
	assert.strictEqual(fix.rate, 24);
	assert.deepStrictEqual(fix.silent, { discount_percentage: 20, discount_amount: 6, ffl_member_rate: 24,
		ffl_member_benefit: 'b1', ffl_membership: 'MEM-1', ffl_benefit_customer: 'C1', ffl_discount_reason: 'Member 20% (Basic)' });
});

test('rowFix: nothing to do when the line already reads right; blanks and nulls are the same', () => {
	assert.strictEqual(mp.rowFix({ ...member, rate: '24.0' }, member), null);
	assert.strictEqual(mp.rowFix({ ...listed, ffl_discount_reason: '' }, listed), null);
	assert.strictEqual(mp.rowFix(null, member), null);
	assert.strictEqual(mp.rowFix(member, undefined), null);
});

test('rowFix: a line that lost its member price goes back to the list price', () => {
	const fix = mp.rowFix({ ...member }, listed);
	assert.strictEqual(fix.rate, 30);
	assert.strictEqual(fix.silent.ffl_member_benefit, null);
	assert.strictEqual(fix.silent.discount_amount, 0);
});

test('plan: only the lines whose answer differs, and only lines the answer names', () => {
	const items = [{ name: 'a', ...listed }, { name: 'b', ...member }, { name: 'c', ...listed }];
	const fixes = mp.plan(items, { a: member, b: member });
	assert.deepStrictEqual(fixes.map((f) => f.row.name), ['a']);
	assert.strictEqual(fixes[0].fix.rate, 24);
	assert.deepStrictEqual(mp.plan(items, undefined), []);
	assert.deepStrictEqual(mp.plan(undefined, { a: member }), []);
});

test('changeMessage: nothing when no rate moved; says which way the total went', () => {
	assert.strictEqual(mp.changeMessage([]), null);
	const recordOnly = mp.plan([{ name: 'a', ...member, ffl_discount_reason: 'old' }], { a: member });
	assert.strictEqual(recordOnly.length, 1);
	assert.strictEqual(mp.changeMessage(recordOnly), null, 'a record field alone does not change the total');
	const gained = mp.plan([{ name: 'a', ...listed }], { a: member });
	assert.match(mp.changeMessage(gained), /changed to the member price/);
	const lost = mp.plan([{ name: 'a', ...member }], { a: listed });
	assert.match(mp.changeMessage(lost), /back to the regular price/);
	const both = mp.plan([{ name: 'a', ...listed }, { name: 'b', ...member }], { a: member, b: listed });
	assert.match(mp.changeMessage(both), /member prices were updated/);
	// A member price that moved but stays a member price (another benefit now): still the member price.
	const other = mp.plan([{ name: 'a', ...member }], { a: { ...member, rate: 20, ffl_member_rate: 20 } });
	assert.match(mp.changeMessage(other), /changed to the member price/);
});

// ---- the live look: a price typed while the answer is out ----

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { tick, makeDesk } = require('./register_harness.js');

// The register's cart with the module wired. answers: one per request, each called with the doc as it was sent.
function live(items, answers) {
	const { sandbox, seen } = makeDesk();
	const handlers = {}, sent = [];
	const frm = { doctype: 'POS Invoice', doc: { doctype: 'POS Invoice', name: 'POS-1', docstatus: 0, customer: 'A', items }, refresh_field() {} };
	sandbox.frappe.ui.form = { on: (dt, map) => { handlers[dt] = map; } };
	sandbox.frappe.model = { set_value: async (_dt, name, field, value) => { items.find((r) => r.name === name)[field] = value; } };
	sandbox.frappe.call = async ({ args }) => {
		const asked = JSON.parse(JSON.stringify(args.doc));
		sent.push(asked.items.map((r) => r.rate));
		return { message: await answers[Math.min(sent.length, answers.length) - 1](asked) };
	};
	vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../public/js/member_prices.js'), 'utf8'), sandbox);
	return { frm, sent, seen, sync: () => sandbox.ffl.memberPrices.sync(frm), changed: () => handlers['POS Invoice Item'].qty(frm) };
}

// The server's answer: a member line at 80% of its list price, any other line as it was sent.
const priced = async (doc) => {
	await tick(10);
	return { notices: [], rows: Object.fromEntries(doc.items.map((r) => [r.name, r.member
		? { ...r, rate: r.price_list_rate * 0.8, discount_percentage: 20, ffl_member_benefit: 'b1' } : { ...r }])) };
};
const line = (extra) => ({ name: 'a', doctype: 'POS Invoice Item', item_code: 'HOLSTER', qty: 2, uom: 'Nos', rate: 100, price_list_rate: 100, ...extra });

test('a price typed while the look is out stays, and the cart is looked at again as it stands', async () => {
	const rows = [line(), line({ name: 'b', member: 1 })];
	const r = live(rows, [priced]);
	r.changed();
	await tick(8);   // the request is out
	Object.assign(rows[0], { rate: 90, discount_amount: 10 });
	await tick(60);
	assert.deepStrictEqual(rows.map((x) => x.rate), [90, 80]);
	assert.deepStrictEqual(r.sent, [[100, 100], [90, 100]]);
});

test('Complete Order hears of a member price that moved, also when the first answer came too late', async () => {
	const rows = [line({ member: 1 })];
	const r = live(rows, [async (doc) => { const out = await priced(doc); rows[0].qty = 3; return out; }, priced]);
	const said = await r.sync();
	assert.deepStrictEqual([said.changed, said.failed, rows[0].rate], [true, false, 80]);
	const again = await r.sync();
	assert.deepStrictEqual([again.changed, again.failed], [false, false]);
});

test('a clerk still typing is not chased with requests, nor told that nothing changed', async () => {
	const rows = [line()];
	let typed = 100;
	const typing = async (doc) => { const out = await priced(doc); rows[0].rate = (typed -= 1); return out; };
	const r = live(rows, [typing, typing, priced]);
	const said = await r.sync();
	assert.deepStrictEqual([said.changed, said.failed, r.sent.length], [false, true, 2]);
	await tick(40);
	assert.deepStrictEqual([rows[0].rate, r.sent.length], [98, 3], 'looked at once more when the typing stopped');
});

test('a look the server does not answer says so', async () => {
	const said = await live([line()], [async () => { throw new Error('offline'); }]).sync();
	assert.deepStrictEqual([said.changed, said.failed], [false, true]);
});
