'use strict';
// The FFL menu on a dealer's Customer and Supplier form (ffl_dealer_atf_form.js). The file is a form script, not a
// module, so it is run in a context of its own.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SCRIPT = fs.readFileSync(path.join(__dirname, '../../public/js/ffl_dealer_atf_form.js'), 'utf8');

function form(roles) {
	const alerts = [];
	const events = {};
	const ctx = { __: (s) => s, window: {}, frappe: {
		user: { has_role: (any) => [].concat(any).some((r) => roles.includes(r)) },
		ui: { form: { on: (doctype, handlers) => Object.assign(events, handlers) } },
		show_alert: (a) => alerts.push(a.message) } };
	vm.runInNewContext(SCRIPT, ctx);
	ctx.fflWireAtfDealerForm('Customer', 'verify', 'customer_name');
	const menu = [];
	const frm = { doc: { is_ffl_dealer: 1 }, is_new: () => false, set_value() {}, add_custom_button: (label) => menu.push(label) };
	events.refresh(frm);
	ctx.applyRow(frm, { ffl_number: '1-23' });
	return { menu, said: alerts[0] };
}

test('Verify FFL is offered, and named as the next step, to the roles the server lets run it', () => {
	for (const role of ['Stock Manager', 'System Manager']) {
		const { menu, said } = form([role]);
		assert.deepStrictEqual(menu, ['Search ATF', 'Verify FFL'], role);
		assert.match(said, /Press Verify FFL/);
	}
	const { menu, said } = form(['Sales User', 'Sales Manager']);
	assert.deepStrictEqual(menu, ['Search ATF']);
	assert.match(said, /A Stock Manager/);
});
