// Member prices on the Item and Item Group forms (server: ffl_core/item_member_prices.py).
//
// A section on a saved record's dashboard lists the plans' benefit rows that reach it: the plan,
// the deal, the daily limit and days, where the row comes from (this record, a parent item group, a
// price list) and, on an Item, the member price of one unit today. Rows naming this record can be
// changed or removed here (Sales Manager / System Manager: write on Membership Plan); Add member
// price appends one to a plan. Each write saves the plan, so its own checks run. A row that reaches
// the record another way links to its plan.
//
// The pure half (deal, source, rowsHtml, args) is Node-tested.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.itemMemberPrices = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	var TYPES = ['Percent off', 'Amount off', 'Fixed price'];

	function esc(s) {
		return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
			return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
		});
	}
	function num(v) { var n = Number(v); return isFinite(n) ? n : 0; }
	function plain(n) { return String(Math.round(num(n) * 10000) / 10000); }

	// row: a benefit row; money: formats an amount. → "10% off", "$5.00 off", "$20.00", "Price list X".
	function deal(row, money) {
		if (row.benefit_type === 'Percent off') return plain(row.value) + '% off';
		if (row.benefit_type === 'Amount off') return money(row.value) + ' off';
		if (row.benefit_type === 'Fixed price') return money(row.value);
		return 'Price list ' + (row.price_list || '');
	}

	// → "" for a row naming this record, else "Item group X" / "Price list Y".
	function source(row) {
		if (row.source === 'Item Group') return 'Item group ' + (row.via || '');
		if (row.source === 'Price List') return 'Price list ' + (row.via || '');
		return '';
	}

	function limit(row) {
		var bits = [];
		var per = { Week: ' a week', Month: ' a month', 'Membership period': ' a membership period' }[row.uses_period] || ' a day';
		if (num(row.uses_per_day)) bits.push(plain(row.uses_per_day) + per);
		if (num(row.for_guests)) bits.push('for guests');
		if (row.days) bits.push(row.days);
		return bits.join(' · ');
	}

	// out: get_member_prices' answer; opts: {money, item: an Item form}. → the section's HTML.
	function rowsHtml(out, opts) {
		var money = opts.money;
		var rows = (out && out.rows) || [];
		var head = '<tr><th>Plan</th><th>Member price</th><th>Limit</th><th>From</th>'
			+ (opts.item ? '<th class="text-right">Today</th>' : '') + '<th></th></tr>';
		var body = rows.map(function (r) {
			var plan = esc(r.plan_name || r.plan) + (num(r.active) ? '' : ' <span class="text-muted">(inactive)</span>');
			var actions = num(r.editable)
				? '<button class="btn btn-xs btn-default" data-act="edit" data-name="' + esc(r.name) + '">Edit</button> '
					+ '<button class="btn btn-xs btn-default" data-act="delete" data-name="' + esc(r.name) + '">Remove</button>'
				: (r.source === 'Direct' ? '' : '<a href="/app/membership-plan/' + encodeURIComponent(r.plan) + '">Open plan</a>');
			return '<tr><td>' + plan + '</td><td>' + esc(deal(r, money)) + '</td><td>' + esc(limit(r)) + '</td><td>'
				+ esc(source(r)) + '</td>'
				+ (opts.item ? '<td class="text-right">' + (r.member_price == null ? '' : esc(money(r.member_price))) + '</td>' : '')
				+ '<td class="text-right">' + actions + '</td></tr>';
		}).join('');
		var regular = opts.item && out && out.list_rate ? '<div class="text-muted small">Regular price '
			+ esc(money(out.list_rate)) + '</div>' : '';
		var add = out && num(out.can_edit) && (out.plans || []).length
			? '<button class="btn btn-xs btn-default" data-act="add">Add member price</button>' : '';
		var table = rows.length ? '<table class="table table-sm" style="margin-bottom:6px">' + head + body + '</table>' : '';
		return '<div class="ffl-member-prices">' + regular + table + add + '</div>';
	}

	// values: the dialog's; ctx: {doctype, name, row?}. → save_member_price's args.
	function args(values, ctx) {
		return {
			doctype: ctx.doctype, name: ctx.name, plan: ctx.row ? ctx.row.plan : values.plan,
			benefit: ctx.row ? ctx.row.name : null, benefit_type: values.benefit_type, value: num(values.value),
			uses_per_day: Math.max(0, Math.floor(num(values.uses_per_day))), days: values.days || null,
			label: values.label || null, uses_period: values.uses_period || 'Day', for_guests: num(values.for_guests) ? 1 : 0,
		};
	}

	return { TYPES: TYPES, deal: deal, source: source, rowsHtml: rowsHtml, args: args };
});

(function fflItemMemberPricesWire() {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	if (!(window.frappe && frappe.ui && frappe.ui.form && frappe.ui.form.on)) return;
	var M = 'ffl_core.item_member_prices.';
	var READ_ROLES = ['Sales User', 'Sales Manager', 'Stock Manager', 'System Manager', 'Accounts User', 'Accounts Manager'];
	var api = ffl.itemMemberPrices;
	var money = function (v) { return format_currency(v); };

	function show(frm, out) {
		var item = frm.doctype === 'Item';
		var $parent = $(frm.dashboard.parent);
		var empty = !out || out.never || (!(out.rows || []).length && !(Number(out.can_edit) && (out.plans || []).length));
		if (empty) { $parent.find('.ffl-member-prices-section').remove(); return; }   // nothing to show or add
		var $body = $parent.find('.ffl-member-prices-section .section-body');
		// "custom": the dashboard's reset on each refresh takes the section away with the others.
		if (!$body.length) $body = frm.dashboard.add_section('', __('Member prices'), 'custom ffl-member-prices-section');
		$body.html(api.rowsHtml(out, { money: money, item: item }));
		frm.dashboard.show();
		$body.off('click.fflmp').on('click.fflmp', '[data-act]', function (e) {
			var $b = $(e.currentTarget);
			var row = ((out && out.rows) || []).find(function (r) { return r.name === $b.attr('data-name'); });
			act($b.attr('data-act'), frm, out, row);
		});
	}

	function load(frm) {
		if (frm.is_new() || !frappe.user.has_role(READ_ROLES)) return;
		var name = frm.doc.name;
		frappe.call({ method: M + 'get_member_prices', args: { doctype: frm.doctype, name: name } }).then(function (r) {
			if (frm.doc.name === name) show(frm, r && r.message);
		}, function () { /* nothing to show */ });
	}

	function write(method, a, frm) {
		return frappe.call({ method: M + method, args: a, freeze: true }).then(function (r) {
			if (r && r.message) show(frm, r.message);
		});
	}

	function act(what, frm, out, row) {
		var ctx = { doctype: frm.doctype, name: frm.doc.name, row: row };
		if (what === 'delete' && row) {
			frappe.confirm(__('Remove this member price from {0}?', [frappe.utils.escape_html(row.plan_name || row.plan)]),
				function () { write('delete_member_price', { doctype: ctx.doctype, name: ctx.name, plan: row.plan, benefit: row.name }, frm); });
			return;
		}
		if (what !== 'add' && what !== 'edit') return;
		var d = new frappe.ui.Dialog({
			title: __('Member price'),
			fields: [
				{ fieldname: 'plan', fieldtype: 'Select', label: __('Plan'), reqd: !row, read_only: !!row,
					options: row ? [row.plan] : (out.plans || []).map(function (p) { return { value: p.name, label: p.plan_name || p.name }; }),
					default: row ? row.plan : undefined },
				{ fieldname: 'benefit_type', fieldtype: 'Select', label: __('Benefit'), reqd: 1, options: api.TYPES,
					default: row ? row.benefit_type : 'Percent off' },
				{ fieldname: 'value', fieldtype: 'Float', label: __('Percent, Amount or Price'), reqd: 1,
					default: row ? row.value : undefined },
				{ fieldname: 'uses_per_day', fieldtype: 'Int', label: __('Uses per Member (0 = No Limit)'),
					default: row ? row.uses_per_day : 0 },
				{ fieldname: 'uses_period', fieldtype: 'Select', label: __('Uses Counted per'),
					options: ['Day', 'Week', 'Month', 'Membership period'], default: row ? (row.uses_period || 'Day') : 'Day',
					depends_on: 'eval:doc.uses_per_day>0' },
				{ fieldname: 'for_guests', fieldtype: 'Check', label: __("For the Member's Guests"),
					default: row ? row.for_guests : 0 },
				{ fieldname: 'days', fieldtype: 'Data', label: __('Only on Days'), default: row ? row.days : undefined },
				{ fieldname: 'label', fieldtype: 'Data', label: __('Reason Shown on the Sale'), default: row ? row.label : undefined },
			],
			primary_action_label: __('Save'),
			primary_action: function (values) {
				write('save_member_price', api.args(values, ctx), frm).then(function () { d.hide(); });
			},
		});
		d.show();
	}

	['Item', 'Item Group'].forEach(function (dt) {
		frappe.ui.form.on(dt, { refresh: load });
	});
})();
