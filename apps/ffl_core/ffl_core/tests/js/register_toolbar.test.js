'use strict';
// The register's toolbar buttons are put back whenever ERPNext redraws the page: one page observer for the life of the
// Desk, one look per frame, and none while another page is open.
const test = require('node:test');
const assert = require('node:assert');
const { makeDesk, runBlock } = require('./register_harness.js');

function desk() {
	const { sandbox } = makeDesk();
	const made = {}, observers = [], frames = [], routed = [];
	const toolbar = { firstChild: null, insertBefore: (b) => { made[b.id] = b; }, appendChild: (b) => { made[b.id] = b; } };
	const looks = { n: 0 };
	const element = () => ({ style: {}, dataset: {}, setAttribute() {}, addEventListener() {} });
	Object.assign(sandbox.document, { body: {}, head: { appendChild() {} }, createElement: element,
		getElementById: (id) => (id === 'ffl-lang-toggle' ? {} : made[id] || null),
		querySelector: (sel) => { if (sel !== '#page-point-of-sale .page-actions') return null; looks.n += 1; return toolbar; } });
	Object.assign(sandbox, { requestAnimationFrame: (fn) => frames.push(fn),
		MutationObserver: class { constructor(fn) { observers.push(fn); } observe() {} } });
	Object.assign(sandbox.frappe, { router: { on: (_evt, fn) => routed.push(fn) }, get_route: () => [] });
	runBlock("(function () {\n\t'use strict';\n\n\t// --- 1. Default-landing", sandbox);
	return { made, looks, observers,
		go(page) { Object.assign(sandbox.location, { hash: '', pathname: `/desk/${page}` }); routed.forEach((fn) => fn()); },
		redraw(times) {
			for (let i = 0; i < times; i++) observers.forEach((fn) => fn([{ addedNodes: [{}] }, { addedNodes: [{}] }]));
			frames.splice(0).forEach((fn) => fn());
		} };
}

test('coming back to the register all day adds no observers, and a redraw is one look', () => {
	const d = desk();
	for (let i = 0; i < 30; i++) { d.go('customer'); d.go('point-of-sale'); }
	assert.strictEqual(d.observers.length, 1);
	d.looks.n = 0;
	d.redraw(10);
	assert.strictEqual(d.looks.n, 1);
});

test('a register ERPNext redrew gets its buttons back', () => {
	const d = desk();
	const id = 'ffl-customer-display-btn';
	assert.ok(d.made[id], 'there on the first paint');
	delete d.made[id];
	d.redraw(1);
	assert.ok(d.made[id]);
});

test('nothing is looked for while another page is open', () => {
	const d = desk();
	d.go('customer');
	d.looks.n = 0;
	d.redraw(3);
	assert.strictEqual(d.looks.n, 0);
});
