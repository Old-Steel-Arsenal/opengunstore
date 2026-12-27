// Customer list and form header: a Banned customer (Profile tab) shows red Banned, not "Enabled". Active, a
// blank status and a disabled customer keep Frappe's own Enabled / Disabled. The list gives the whole name
// room. ERPNext's own settings for this list are extended, not replaced.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else {
		root.ffl = root.ffl || {};
		root.ffl.customerStatusIndicator = api;
		api.install(root.frappe);
	}
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	var COLORS = { Banned: 'red' };
	var ADD_FIELDS = ['customer_status', 'disabled'];

	// [label, colour, filter] for Banned, else null so Frappe shows
	// Enabled / Disabled. `L` is the translation function (identity in tests).
	function indicator(doc, L) {
		L = L || function (s) { return s; };
		if (!doc || doc.disabled) return null;
		var colour = COLORS[doc.customer_status];
		if (!colour) return null;
		return [L(doc.customer_status), colour, 'customer_status,=,' + doc.customer_status];
	}

	// Merge into frappe.listview_settings['Customer']; returns the settings.
	function install(frappeObj) {
		if (!frappeObj) return null;
		var all = frappeObj.listview_settings = frappeObj.listview_settings || {};
		var s = all.Customer = all.Customer || {};
		var fields = (s.add_fields || []).slice();
		ADD_FIELDS.forEach(function (f) { if (fields.indexOf(f) < 0) fields.push(f); });
		s.add_fields = fields;
		var previous = s.get_indicator;
		s.get_indicator = function (doc) {
			var mine = indicator(doc, typeof __ === 'function' ? __ : null);
			if (mine) return mine;
			return typeof previous === 'function' ? previous(doc) : null;
		};
		var onload = s.onload;
		s.onload = function (listview) {
			if (onload) onload(listview);
			if (listview.list_view_settings && listview.list_view_settings.fields) return;   // someone picked the columns
			listview.columns = listview.columns.filter(function (c) { return !c.df || ['territory', 'default_currency'].indexOf(c.df.fieldname) < 0; });
			listview.column_max_widths.customer_name = 280;
		};
		return s;
	}

	return { indicator: indicator, install: install, COLORS: COLORS, ADD_FIELDS: ADD_FIELDS };
});
