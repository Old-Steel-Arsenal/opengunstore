// Recent Orders › a draft's summary › Merge Orders: pick the customer's other parked tickets and
// fold them into one (ffl_core.api.merge_tickets), so the customer pays once and takes one 4473.
//
// Upgrade-safe, the pos_recycle_bin.js way: ERPNext's PastOrderSummary is wrapped on its
// prototype (ffl.installClassHook from pos_tender_guard.js), never edited. The DOM-free half
// below is Node-tested.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.posMergeTickets = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	var BUTTON = 'Merge Orders';   // add_summary_btns turns it into class "merge-btn"
	var LIST_METHOD = 'ffl_core.api.merge_tickets.mergeable_tickets';
	var MERGE_METHOD = 'ffl_core.api.merge_tickets.merge_tickets';

	function isParkedSale(doc) {
		return !!(doc && doc.doctype === 'POS Invoice' && doc.docstatus === 0 && !doc.is_return && doc.name);
	}

	// The stock button map plus Merge Orders on a parked sale.
	function withMergeButton(map, doc) {
		if (!isParkedSale(doc)) return map;
		return (map || []).concat([{ condition: true, visible_btns: [BUTTON] }]);
	}

	// One row per other ticket: a checkbox, or the reason it cannot merge. Everything through esc.
	function pickerHtml(rows, env) {
		if (!rows.length) return '<div class="text-muted">' + env.esc(env.__('No other parked orders for this customer.')) + '</div>';
		return rows.map(function (r) {
			var left = '<span>' + env.esc(r.name) + '</span>'
				+ '<span class="text-muted" style="margin-left:8px">' + env.esc(env.date(r.posting_date)) + '</span>';
			var right = '<span>' + env.esc(env.fmt(r.grand_total, r.currency)) + '</span>';
			var control = r.reason
				? '<div class="text-muted small">' + env.esc(r.reason) + '</div>'
				: '';
			return '<label class="ffl-merge-row" style="display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid var(--border-color)">'
				+ '<input type="checkbox" class="ffl-merge-pick" value="' + env.esc(r.name) + '"' + (r.reason ? ' disabled' : '') + '>'
				+ '<div style="flex:1"><div style="display:flex;justify-content:space-between">' + left + right + '</div>' + control + '</div>'
				+ '</label>';
		}).join('');
	}

	function applyPastOrderSummaryPatch(S, env) {
		if (!S || S.prototype.__fflMergePatched) return false;
		var stockMap = S.prototype.get_condition_btn_map;
		var stockBind = S.prototype.bind_events;
		if (typeof stockMap !== 'function' || typeof stockBind !== 'function') return false;
		S.prototype.get_condition_btn_map = function fflMergeBtnMap(afterSubmission) {
			var map = stockMap.apply(this, arguments);
			return afterSubmission ? map : withMergeButton(map, this.doc);
		};
		S.prototype.bind_events = function fflMergeBind() {
			stockBind.apply(this, arguments);
			var summary = this;
			if (summary.$summary_container) {
				summary.$summary_container.on('click', '.merge-btn', function () {
					if (isParkedSale(summary.doc)) openPicker(summary, env);
				});
			}
		};
		S.prototype.__fflMergePatched = true;
		return true;
	}

	function openPicker(summary, env) {
		var current = summary.doc.name;
		return env.call({
			method: LIST_METHOD, type: 'GET', args: { invoice: current },
			callback: function (r) {
				var rows = (r && r.message) || [];
				env.dialog({
					title: env.__('Merge into one order'),
					html: pickerHtml(rows, env),
					canMerge: rows.some(function (x) { return !x.reason; }),
					onMerge: function (picked) {
						if (!picked.length) return false;
						merge(summary, env, [current].concat(picked));
						return true;
					},
				});
			},
		});
	}

	function merge(summary, env, names) {
		return env.call({
			method: MERGE_METHOD, freeze: true, args: { invoices: names },
			callback: function (r) {
				var out = (r && r.message) || {};
				if (!out.name) return;
				env.alert(env.__('{0} orders merged into {1}.', [names.length, out.name]));
				env.reopen(summary, out.name);
			},
		});
	}

	return {
		BUTTON: BUTTON, LIST_METHOD: LIST_METHOD, MERGE_METHOD: MERGE_METHOD,
		withMergeButton: withMergeButton, pickerHtml: pickerHtml,
		applyPastOrderSummaryPatch: applyPastOrderSummaryPatch, merge: merge,
	};
});

(function fflMergeTicketsWire() {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	var env = {
		call: function (opts) { return frappe.call(opts); },
		esc: function (s) { return frappe.utils.escape_html(s == null ? '' : String(s)); },
		fmt: function (v, c) { return format_currency(v, c) || String(v); },
		date: function (d) { return d ? frappe.datetime.str_to_user(d) : ''; },
		__: function (s, a) { return __(s, a); },
		alert: function (msg) { frappe.show_alert({ message: msg, indicator: 'green' }); },
		dialog: function (o) {
			var d = new frappe.ui.Dialog({
				title: o.title,
				fields: [{ fieldtype: 'HTML', fieldname: 'rows' }],
				primary_action_label: o.canMerge ? __('Merge') : null,
				primary_action: o.canMerge ? function () {
					var picked = d.$wrapper.find('.ffl-merge-pick:checked').map(function () { return this.value; }).get();
					if (o.onMerge(picked)) d.hide();
				} : null,
			});
			d.fields_dict.rows.$wrapper.html(o.html);
			d.show();
		},
		reopen: function (summary, name) {
			var pos = window.cur_pos;
			if (pos && pos.recent_order_list) pos.recent_order_list.refresh_list();
			frappe.db.get_doc('POS Invoice', name).then(function (doc) { summary.load_summary_of(doc); });
		},
	};
	function apply(S) { ffl.posMergeTickets.applyPastOrderSummaryPatch(S, env); }
	function fallbackRetry(left) {
		var ns = window.erpnext && erpnext.PointOfSale;
		if (ns && ns.PastOrderSummary) { apply(ns.PastOrderSummary); return; }
		if (left > 0) setTimeout(function () { fallbackRetry(left - 1); }, 250);
	}
	function wire() {
		if (!window.frappe || typeof frappe.provide !== 'function') return;
		frappe.provide('erpnext.PointOfSale');
		var hook = window.ffl && ffl.installClassHook;
		if (hook && hook(erpnext.PointOfSale, 'PastOrderSummary', apply)) return;
		fallbackRetry(60);
	}
	if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
	else wire();
})();
