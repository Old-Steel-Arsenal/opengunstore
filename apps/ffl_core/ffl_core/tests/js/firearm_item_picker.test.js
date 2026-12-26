'use strict';
// The item box of Receive Goods, Create Order and the Trade-in dialog: Enter adds a row of the open list only when
// that list answers what the box says now. A scan types its digits and Enter before the list catches up.
const test = require('node:test');
const assert = require('node:assert');
const { tick, makeDesk, runBlock } = require('./register_harness.js');

const GUNS = [{ item_code: 'G19', item_name: 'Glock 19' }, { item_code: 'G17', item_name: 'Glock 17' }];
const BOX = { item_code: 'AMMO', item_name: 'Ammo box', found: true };

// opts.search(query): what search_items answers. opts.picker: more options for the class.
function picker(opts = {}) {
	const search = opts.search || ((q) => GUNS.filter((g) => g.item_name.toLowerCase().includes(q.toLowerCase())));
	const desk = makeDesk({ server: (method, args) => (method === 'lookup_item'
		? (args.scan === '764503037108' ? BOX : { found: false }) : {}) });
	const { sandbox, seen } = desk;
	sandbox.document.getElementById = () => ({});
	const call = sandbox.frappe.call;
	sandbox.frappe.call = async (o) => {
		const r = o.method.endsWith('search_items')
			? (seen.calls.push({ method: 'search_items', args: o.args }), { message: await search(o.args.query) }) : await call(o);
		if (o.callback) o.callback(r);
		return r;
	};
	runBlock('ffl.FirearmItemPicker = class', sandbox, '\n};');
	const handlers = {};
	const $input = { value: '', val(v) { if (v === undefined) return $input.value; $input.value = v; return $input; },
		on: (evt, fn) => { handlers[evt] = fn; } };
	let open = false;
	const $dropdown = { addClass() {}, is: () => open, html() { return $dropdown; }, show() { open = true; return $dropdown; },
		hide() { open = false; return $dropdown; }, empty() { return $dropdown; }, find: () => ({ length: 0, on() {} }) };
	const added = [], unmatched = [];
	const box = new sandbox.ffl.FirearmItemPicker({ $input, $dropdown, includeRsr: false,
		onSelect: (item) => added.push(item.item_code), ...(opts.picker ? opts.picker(unmatched) : {}) });
	return { ...desk, box, added, unmatched, isOpen: () => open,
		scans: () => seen.calls.filter((c) => c.method === 'lookup_item').map((c) => c.args.scan),
		type(text) { $input.val(text); handlers.input(); },
		async key(key) { handlers.keydown({ key, preventDefault() {} }); await tick(5); } };
}

test('Enter adds the active row of a list that answers the box', async () => {
	const p = picker();
	p.type('glock');
	await tick(20);
	await p.key('ArrowDown');
	await p.key('Enter');
	assert.deepStrictEqual([p.added, p.scans()], [['G17'], []]);
});

test('a scan over an open list looks up the scanned code, not the list\'s first row', async () => {
	const p = picker();
	p.type('glock');
	await tick(20);
	assert.ok(p.isOpen());
	p.type('764503037108');
	await p.key('Enter');
	assert.deepStrictEqual([p.added, p.scans()], [['AMMO'], ['764503037108']]);
	assert.ok(!p.isOpen());
});

test('Enter while the new list is still loading does not add a row of the old one', async () => {
	const p = picker({ search: async (q) => { await tick(q === 'glock 17' ? 40 : 0); return q === 'glock 17' ? [GUNS[1]] : [GUNS[0]]; } });
	p.type('glock');
	await tick(20);
	p.type('glock 17');
	await tick(15);   // the search for it is out, the Glock 19 row still shown
	await p.key('Enter');
	assert.deepStrictEqual([p.added, p.scans()], [[], ['glock 17']]);
	await tick(50);
	assert.ok(p.isOpen(), 'the list for what was typed still opens');
	await p.key('Enter');
	assert.deepStrictEqual(p.added, ['G17']);
});

test('a scanned serial over an open list goes to the serial lookup', async () => {
	const p = picker({ picker: (unmatched) => ({ onNoMatch: (term) => unmatched.push(term) }) });
	p.type('glock');
	await tick(20);
	p.type('SN-1001');
	await p.key('Enter');
	assert.deepStrictEqual([p.added, p.unmatched], [[], ['SN-1001']]);
});
