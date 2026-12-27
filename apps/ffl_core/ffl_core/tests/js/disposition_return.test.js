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

function openForm(doc, manager = true, fields = {}) {
	let refresh, dialog;
	const buttons = new Map();
	const requests = [];
	const messages = [];
	const frm = {
		doc, fields_dict: fields,
		set_df_property(fieldname, property, value) { fields[fieldname].df[property] = value; },
		refresh_field() {},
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
		datetime: { str_to_user: date => date },
	};
	vm.runInNewContext(source, {
		frappe, format_currency: value => `$${value}`, __: (text, args = []) => text.replace(/\{(\d+)\}/g, (_, i) => args[i]),
	});
	refresh(frm);
	return { buttons, requests, messages, get dialog() { return dialog; } };
}

test('the type list offers what the server accepts, less what a person never picks', () => {
	const doctype = JSON.parse(fs.readFileSync(path.join(__dirname,
		'../../ffl_core/doctype/ffl_disposition/ffl_disposition.json'), 'utf8'));
	const df = {...doctype.fields.find(field => field.fieldname === 'disposition_type')};
	const accepted = df.options.split('\n');
	const form = openForm({name: 'new', __islocal: 1}, true, {disposition_type: {df}});
	// FastBound's own list may name types the POS cannot save: whatever it answers, the list stands.
	form.requests.forEach(request => request.callback?.({message: ['Sale', 'Return', 'Theft', 'Our Own Type']}));
	assert.deepEqual(df.options.split('\n'), accepted.filter(type => type !== 'Retail Sale'));
	assert.ok(df.options.split('\n').includes('Destroyed'));
	assert.equal(df.options.split('\n')[0], '', 'nothing is picked for the person');
});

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
	form.requests.at(-1).callback({exc: 'No revenue invoice'});
	assert.equal(form.dialog, undefined);
});

test('a refund that cannot be split asks for a hand-made credit note', () => {
	const form = openForm({...returned, woo_online_order: 'WOO-1'});
	form.buttons.get('Resolve Refund')();
	form.requests.at(-1).callback({message: {sales_invoice: 'SI-1', manual: true, editable: false,
		posting_date: null, total: null, lines: [], notes: ['Make the credit note by hand and select it here.']}});
	const credit = form.dialog.fields.find(field => field.fieldname === 'credit_note');
	assert.equal(credit.reqd, 1);
	assert.deepEqual({...credit.get_query().filters}, {docstatus: 1, is_return: 1, update_stock: 0,
		return_against: 'SI-1'});
	form.dialog.primary_action({credit_note: 'CN-1'});
	assert.deepEqual({...form.requests.at(-1).args}, {disposition: 'DISP-1', credit_note: 'CN-1'});
});

test('a web refund shows the synced amounts and books them as they are', () => {
	const form = openForm({...returned, woo_online_order: 'WOO-1'});
	form.buttons.get('Resolve Refund')();
	const preview = form.requests.at(-1);
	assert.equal(preview.method, 'ffl_core.api.return_in_transit.preview_returned_unit_refund');
	assert.equal(preview.type, 'GET');
	preview.callback({message: {sales_invoice: 'SI-1', editable: false, posting_date: '2026-12-01',
		total: 1131.21, lines: [{label: 'Goods', amount: 1000}, {label: 'Sales tax', account: 'ST', amount: 86.21},
			{label: 'Shipping', account: 'SH', amount: 45}], notes: []}});
	assert.match(form.dialog.fields[1].options, /Sales Invoice\/SI-1/);
	assert.match(form.dialog.fields[2].options, /\$1131\.21/);
	assert.ok(!form.dialog.fields.some(field => field.fieldname === 'goods'));
	form.dialog.primary_action({});
	const refund = form.requests.at(-1);
	assert.equal(refund.method, 'ffl_core.api.return_in_transit.resolve_returned_unit_refund');
	assert.deepEqual({...refund.args}, {disposition: 'DISP-1'});
});

test('GunBroker return actions submit the tracking, or the refund amounts as entered', () => {
	const form = openForm({...returned, gunbroker_order: 'GB-1'});
	form.buttons.get('Re-ship Returned Unit')();
	assert.match(form.dialog.fields[0].options, /GunBroker Order\/GB-1/);
	assert.equal(form.dialog.fields.find(field => field.fieldname === 'tracking_number').reqd, 1);
	form.dialog.primary_action({tracking_number: 'TRACK-1', carrier: 'Test Carrier'});
	const reShip = form.requests.at(-1);
	assert.equal(reShip.method, 'ffl_core.api.return_in_transit.reship_returned_unit');
	assert.deepEqual({...reShip.args}, {disposition: 'DISP-1', tracking_number: 'TRACK-1', carrier: 'Test Carrier'});

	form.buttons.get('Resolve Refund')();
	const preview = form.requests.at(-1);
	assert.equal(preview.method, 'ffl_core.api.return_in_transit.preview_returned_unit_refund');
	assert.deepEqual({...preview.args}, {disposition: 'DISP-1'});
	preview.callback({message: {sales_invoice: 'SI-1', editable: true, posting_date: '2026-12-01',
		total: 1145, lines: [{label: 'Goods', amount: 1100}, {label: 'Shipping', account: 'SH', amount: 45}],
		notes: ['Enter the refund check number to record the refund payment now.']}});
	const field = name => form.dialog.fields.find(f => f.fieldname === name);
	assert.equal(field('goods').default, 1100);
	assert.equal(field('shipping').default, 45);
	assert.equal(field('tax').default, 0);
	form.dialog.primary_action({goods: 1100, shipping: 0, tax: 89.99, fee: 0, refund_reference: 'CHK-1'});
	const refund = form.requests.at(-1);
	assert.equal(refund.method, 'ffl_core.api.return_in_transit.resolve_returned_unit_refund');
	assert.deepEqual({...refund.args}, {disposition: 'DISP-1', goods: 1100, shipping: 0, tax: 89.99, fee: 0,
		refund_reference: 'CHK-1'});
});
