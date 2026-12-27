'use strict';
// "Reconcile to FastBound" on FFL Acquisition and FFL Disposition (ffl_integrations public/js/fastbound_link.js).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname,
	'../../../../ffl_integrations/ffl_integrations/public/js/fastbound_link.js'), 'utf8');

function open(doctype, doc, roles = ['Stock Manager']) {
	const form = { buttons: new Map(), calls: [], alerts: [], reloads: 0, hidden: false };
	const refresh = {};
	const frappe = {
		user: { has_role: (names) => names.some((r) => roles.includes(r)) },
		utils: { escape_html: (s) => String(s) },
		ui: {
			form: { on: (name, handlers) => { refresh[name] = handlers.refresh; } },
			Dialog: class {
				constructor(options) { form.dialog = options; }
				show() {}
				hide() { form.hidden = true; }
			},
		},
		call: (request) => form.calls.push(request),
		show_alert: (alert) => form.alerts.push(alert),
	};
	vm.runInNewContext(source, { frappe, __: (text, args = []) => text.replace(/\{(\d+)\}/g, (_, i) => args[i]) });
	refresh[doctype]({ doctype, doc: { name: 'REC-1', docstatus: 1, fastbound_id: null, ...doc },
		add_custom_button: (label, fn, group) => form.buttons.set(`${group} > ${label}`, fn),
		reload_doc: () => { form.reloads += 1; } });
	return form;
}
const BUTTON = 'Actions > Reconcile to FastBound';
const FAILED = { fastbound_sync_error: '[TERMINAL] already disposed (#01173)' };

test('a submitted record that FastBound refused can be linked by its item number', () => {
	for (const doctype of ['FFL Acquisition', 'FFL Disposition']) {
		const form = open(doctype, FAILED);
		form.buttons.get(BUTTON)();
		const [field] = form.dialog.fields;
		assert.equal(field.reqd, 1);
		form.dialog.primary_action({ [field.fieldname]: '01173' });
		const [request] = form.calls;
		assert.equal(request.method, 'ffl_integrations.fastbound.reconcile.reconcile_record_to_fastbound');
		assert.deepEqual({ ...request.args }, { doctype, name: 'REC-1', fastbound_ref: '01173' });
		request.callback({ message: { ok: true, fb_item_number: '01173' } });
		assert.ok(form.hidden);
		assert.equal(form.reloads, 1);
		assert.match(form.alerts[0].message, /#01173/);
	}
});

test('a refusal leaves the dialog open and the record alone', () => {
	const form = open('FFL Acquisition', FAILED);
	form.buttons.get(BUTTON)();
	form.dialog.primary_action({ fastbound_ref: '9' });
	form.calls[0].callback({ exc: 'refused' });
	assert.ok(!form.hidden);
	assert.equal(form.reloads, 0);
});

test('no button where there is nothing to link, or no right to', () => {
	const none = (doc, roles) => assert.ok(!open('FFL Disposition', doc, roles).buttons.size);
	none({});                                                                   // no error
	none({ ...FAILED, docstatus: 0 });
	none({ ...FAILED, docstatus: 2 });
	none({ ...FAILED, fastbound_id: 'fb-1' });
	none({ fastbound_sync_error: '[NOT A&D] Antique, not a GCA firearm' });      // a person took it off the book
	none(FAILED, ['Sales User', 'Stock User']);
});
