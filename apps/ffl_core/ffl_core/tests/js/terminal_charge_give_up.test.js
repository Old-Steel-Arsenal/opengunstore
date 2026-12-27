'use strict';
// ffl.terminalCharge giving up on a charge (the poll failed): its cancel may answer that the card was approved
// after all. Then the approval is the outcome, and the screen never says "cancelled, please retry".
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const BUNDLE = fs.readFileSync(path.join(__dirname, '../../public/js/ffl_core.bundle.js'), 'utf8');

function charge(cancelAnswer) {
	const msgprints = [];
	class Dialog {
		constructor() {
			// Any jQuery call chains; is(':visible') is false.
			const $ = new Proxy({}, { get: (_t, k) => (k === 'is' ? () => false : () => $) });
			this.$wrapper = $;
		}
		show() {}
		hide() {}
	}
	const sandbox = {
		frappe: {
			ui: { Dialog }, utils: { escape_html: String }, provide() {}, show_alert() {},
			msgprint: (m) => { msgprints.push(m.message || m); },
			call: async ({ method }) => {
				if (method === 'start') return { message: { ok: true, instruction_id: 'PI-1', status: 'IN_PROGRESS' } };
				if (method === 'cancel') return { message: cancelAnswer };
				throw new Error('lost contact');
			},
		},
		__: (s) => s, flt: (v) => parseFloat(v) || 0, cint: (v) => parseInt(v, 10) || 0,
		format_currency: String, setTimeout, document: { readyState: 'complete' }, location: { hash: '', pathname: '' },
		ffl: { cardReader: require('../../public/js/card_reader.js') },
	};
	sandbox.window = sandbox;
	const start = BUNDLE.indexOf('(function setupCardPosHook() {');
	vm.runInNewContext(BUNDLE.slice(start, BUNDLE.indexOf('\n})();', start) + '\n})();'.length), sandbox);
	return sandbox.ffl.terminalCharge({ amount: 106, start: { method: 'start' }, poll: { method: 'poll' },
		cancel: { method: 'cancel' } }).then((res) => ({ res, msgprints }));
}

test('an approval the cancel recorded is the outcome', async () => {
	const { res, msgprints } = await charge({ ok: true, status: 'COMPLETED', reconciled: true, paid: true,
		payment_entry: 'PE-1', amount: 106 });
	assert.deepStrictEqual([res.ok, res.payment_entry, msgprints], [true, 'PE-1', []]);
});

test('an approval that is still not booked is never called cancelled', async () => {
	const { res, msgprints } = await charge({ ok: true, status: 'COMPLETED', reconciled: true, paid: false,
		payment_entry: null, amount: 106 });
	assert.deepStrictEqual([res.ok, msgprints], [false, []]);
});

test('a plain cancel still says so', async () => {
	const { res, msgprints } = await charge({ ok: true, status: 'CANCELED' });
	assert.strictEqual(res.ok, false);
	assert.match(msgprints.join(), /was cancelled/);
});

test('a dialog whose answer beat its opening is closed once it is open', () => {
	const start = BUNDLE.indexOf('function hideDialog(dlg)');
	const sandbox = {};
	vm.runInNewContext(`${BUNDLE.slice(start, BUNDLE.indexOf('\n\t}', start) + 3)}; this.hideDialog = hideDialog;`, sandbox);
	const events = {};
	let hidden = 0;
	const dlg = { display: false, hide() { hidden += 1; }, $wrapper: { is: () => true, one: (e, fn) => { events[e] = fn; } } };
	sandbox.hideDialog(dlg);
	assert.strictEqual(hidden, 0);
	events['shown.bs.modal']();
	assert.strictEqual(hidden, 1);
	sandbox.hideDialog({ ...dlg, display: true });
	assert.strictEqual(hidden, 2);
});
