'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname,
	'../../ffl_core/doctype/ffl_disposition/ffl_disposition.js'), 'utf8');

const returned = {
	name: 'DISP-1', serial: 'SERIAL-1', disposition_type: 'FFL Transfer',
	docstatus: 2, return_stock_entry: 'MAT-REC-1',
};

function openForm(doc, manager = true) {
	let refresh, dialog;
	const buttons = new Map();
	const requests = [];
	const messages = [];
	const frm = {
		doc, fields_dict: {},
		add_custom_button(label, callback) { buttons.set(label, callback); },
	};
	const frappe = {
		user: { has_role: () => manager },
		utils: {
			escape_html: text => text,
			get_form_link: (doctype, name) => `${doctype}/${name}`,
		},
		ui: {
			form: { on(doctype, handlers) { refresh = handlers.refresh; } },
			Dialog: class {
				constructor(options) { dialog = options; }
				show() {}
				get_primary_btn() {}
			},
		},
		call: request => requests.push(request),
		msgprint: message => messages.push(message),
	};
	vm.runInNewContext(source, {
		frappe, __: (text, args = []) => text.replace(/\{(\d+)\}/g, (_, i) => args[i]),
	});
	refresh(frm);
	return { buttons, requests, messages, get dialog() { return dialog; } };
}

test('only managers can resolve an unresolved channel return', () => {
	const wooReturn = {...returned, woo_online_order: 'WOO-1'};
	const reship = 'Re-ship Returned Unit', refund = 'Resolve Refund';
	const form = openForm(wooReturn);
	const {buttons} = form;
	assert.ok(buttons.has(reship));
	assert.ok(buttons.has(refund));
	for (const form of [openForm(wooReturn, false), openForm(returned),
		openForm({...wooReturn, return_stock_entry: ''}),
		openForm({...wooReturn, return_reship_disposition: 'DISP-2'}),
		openForm({...wooReturn, return_credit_note: 'CN-1'})]) {
		assert.ok(!form.buttons.has(reship));
		assert.ok(!form.buttons.has(refund));
	}
	buttons.get(refund)();
	form.requests.at(-1).callback({message: {sales_invoice: null}});
	assert.equal(form.dialog, undefined);
	assert.match(form.messages.at(-1), /no submitted revenue invoice/);
});

test('GunBroker return actions submit the disposition with the selected tracking or credit note', () => {
	const form = openForm({...returned, gunbroker_order: 'GB-1'});
	form.buttons.get('Re-ship Returned Unit')();
	assert.match(form.dialog.fields[0].options, /GunBroker Order\/GB-1/);
	assert.equal(form.dialog.fields.find(field => field.fieldname === 'tracking_number').reqd, 1);
	form.dialog.primary_action({tracking_number: 'TRACK-1', carrier: 'Test Carrier'});
	const reShip = form.requests.at(-1);
	assert.equal(reShip.method, 'ffl_core.api.return_in_transit.reship_returned_unit');
	assert.deepEqual({...reShip.args}, {disposition: 'DISP-1', tracking_number: 'TRACK-1', carrier: 'Test Carrier'});

	form.buttons.get('Resolve Refund')();
	const loadInvoice = form.requests.at(-1);
	assert.equal(loadInvoice.method, 'ffl_core.api.return_in_transit.returned_unit_invoice');
	assert.equal(loadInvoice.type, 'GET');
	assert.deepEqual({...loadInvoice.args}, {disposition: 'DISP-1'});
	loadInvoice.callback({message: {sales_invoice: 'SI-1'}});
	assert.match(form.dialog.fields[1].options, /Sales Invoice\/SI-1/);
	const creditNote = form.dialog.fields.find(field => field.fieldname === 'credit_note');
	assert.deepEqual({...creditNote.get_query().filters}, {
		docstatus: 1, is_return: 1, update_stock: 0, return_against: 'SI-1',
	});
	form.dialog.primary_action({credit_note: 'CN-1'});
	const refund = form.requests.at(-1);
	assert.equal(refund.method, 'ffl_core.api.return_in_transit.resolve_returned_unit_refund');
	assert.deepEqual({...refund.args}, {disposition: 'DISP-1', credit_note: 'CN-1'});
});
