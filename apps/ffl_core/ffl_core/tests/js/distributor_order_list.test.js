'use strict';
// The Distributor Order list (ffl_integrations .../doctype/distributor_order/distributor_order_list.js).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('the list can be filtered by a distributor that is switched off', () => {
	const frappe = { listview_settings: {} };
	vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../../../ffl_integrations/ffl_integrations/ffl_integrations'
		+ '/doctype/distributor_order/distributor_order_list.js'), 'utf8'), { frappe });
	const df = { fieldtype: 'Link', options: 'Distributor', ignore_link_validation: false };
	frappe.listview_settings['Distributor Order'].onload({ page: { fields_dict: { distributor: { df } } } });
	assert.equal(df.ignore_link_validation, true);
});
