'use strict';
// Several drafts paid one after another at the register: which ticket New Order opens next.
const test = require('node:test');
const assert = require('node:assert');
const { fromRoute, after, MAX } = require('../../public/js/pos_ticket_queue.js');

test('one ticket and nowhere to go back to is no queue', () => {
	assert.strictEqual(fromRoute({ ffl_pos_invoice: 'A' }), null);
	assert.strictEqual(fromRoute({ ffl_pos_queue: 'B,C' }), null, 'no first ticket');
	assert.strictEqual(fromRoute(null), null);
});

test('the queue from a list or from the URL, each ticket once', () => {
	const fromList = fromRoute({ ffl_pos_invoice: 'A', ffl_pos_queue: ['B', 'C', 'A', ' '], ffl_return_route: 'range-board' });
	assert.deepStrictEqual(fromList, { tickets: ['A', 'B', 'C'], at: 0, back: 'range-board' });
	assert.deepStrictEqual(fromRoute({ ffl_pos_invoice: 'A', ffl_pos_queue: 'B, C,,B' }).tickets, ['A', 'B', 'C']);
	const long = fromRoute({ ffl_pos_invoice: 'T0', ffl_pos_queue: Array.from({ length: 30 }, (_, i) => 'T' + (i + 1)) });
	assert.strictEqual(long.tickets.length, MAX);
});

test('the way back is a page name only', () => {
	assert.strictEqual(fromRoute({ ffl_pos_invoice: 'A', ffl_return_route: 'range-board' }).back, 'range-board');
	for (const bad of ['https://x.example', '/app/x', 'a b', '../x', 'javascript:alert(1)']) {
		assert.strictEqual(fromRoute({ ffl_pos_invoice: 'A', ffl_return_route: bad }), null, bad);
		assert.strictEqual(fromRoute({ ffl_pos_invoice: 'A', ffl_pos_queue: 'B', ffl_return_route: bad }).back, null, bad);
	}
});

test('New Order after each queued ticket: the next, then back', () => {
	const q = fromRoute({ ffl_pos_invoice: 'A', ffl_pos_queue: 'B,C', ffl_return_route: 'range-board' });
	assert.deepStrictEqual(after(q, 'A'), { next: 'B', n: 2, of: 3 });
	assert.strictEqual(after(q, 'B'), null, 'not the ticket in front');
	q.at = 2;
	assert.deepStrictEqual(after(q, 'C'), { back: 'range-board' });
	const noBack = fromRoute({ ffl_pos_invoice: 'A', ffl_pos_queue: 'B' });
	noBack.at = 1;
	assert.strictEqual(after(noBack, 'B'), null, 'the last one and nowhere to go: New Order as usual');
	assert.strictEqual(after(null, 'A'), null);
});
