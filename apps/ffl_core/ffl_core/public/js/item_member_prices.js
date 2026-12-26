// Member prices on the Item and Item Group forms (server: ffl_core/item_member_prices.py).
//
// A section on a saved Item (under its price fields) or Item Group (on its dashboard) lists the plans' benefit rows that reach it: the plan,
// the deal, the daily limit and days, where the row comes from (this record, a parent item group, a
// price list) and, on an Item, the member price of one unit today. Rows naming this record can be
// changed or removed here (Sales Manager / System Manager: write on Membership Plan); Add member
// price appends one to a plan. Each write saves the plan, so its own checks run. A row that reaches
// the record another way links to where it is set: its item group, else its plan.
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

	// A row that reaches the record another way opens where it can be changed: its item group, else its plan.
	function openLink(r) {
		if (r.source === 'Item Group' && r.via) return '<a href="/app/item-group/' + encodeURIComponent(r.via) + '">Open group</a>';
		return '<a href="/app/membership-plan/' + encodeURIComponent(r.plan) + '">Open plan</a>';
	}

	// out: get_member_prices' answer; opts: {money, item: an Item form}. → the section's HTML.
	// Rows by plan, then the price a member pays first (the lowest wins while its uses last); a column
	// no row fills is left out.
	function rowsHtml(out, opts) {
		var money = opts.money;
		var rows = ((out && out.rows) || []).slice().sort(function (a, b) {
			var pa = String(a.plan_name || a.plan), pb = String(b.plan_name || b.plan);
			if (pa !== pb) return pa < pb ? -1 : 1;
			var d = (a.member_price == null ? Infinity : num(a.member_price)) - (b.member_price == null ? Infinity : num(b.member_price));
			return d || (String(a.name) < String(b.name) ? -1 : String(a.name) > String(b.name) ? 1 : 0);   // the engine's tie-break
		});
		var hasLimit = rows.some(function (r) { return limit(r); });
		var hasFrom = rows.some(function (r) { return source(r); });
		var head = '<tr><th>Plan</th><th>Member price</th>' + (hasLimit ? '<th>Limit</th>' : '') + (hasFrom ? '<th>From</th>' : '')
			+ (opts.item ? '<th class="text-right">Today</th>' : '') + '<th></th></tr>';
		// On an Item (where today's member price is known) the lowest price of a plan is used first; a
		// row after a cheaper one of the same plan and pool (member or guest) that is limited to some
		// uses or days takes over when that one does not apply ("then").
		var body = rows.map(function (r, i) {
			var then = opts.item && r.member_price != null && rows.slice(0, i).some(function (o) {
				return o.plan === r.plan && !num(o.for_guests) === !num(r.for_guests) && o.member_price != null
					&& (num(o.uses_per_day) || o.days);
			});
			var plan = then ? '<span class="text-muted">then</span>'
				: esc(r.plan_name || r.plan) + (num(r.active) ? '' : ' <span class="text-muted">(inactive)</span>');
			var actions = num(r.editable)
				? '<button class="btn btn-xs btn-default" data-act="edit" data-name="' + esc(r.name) + '">Edit</button> '
					+ '<button class="btn btn-xs btn-default" data-act="delete" data-name="' + esc(r.name) + '">Remove</button>'
				: (r.source === 'Direct' ? '' : openLink(r));
			return '<tr><td>' + plan + '</td><td>' + esc(deal(r, money)) + '</td>'
				+ (hasLimit ? '<td>' + esc(limit(r)) + '</td>' : '') + (hasFrom ? '<td>' + esc(source(r)) + '</td>' : '')
				+ (opts.item ? '<td class="text-right">' + (r.member_price == null ? '' : esc(money(r.member_price))) + '</td>' : '')
				+ '<td class="text-right">' + actions + '</td></tr>';
		}).join('');
		var regular = opts.item && out && out.list_rate ? '<div class="text-muted small">Regular price '
			+ esc(money(out.list_rate)) + '</div>' : '';
		var add = out && num(out.can_edit) && (out.plans || []).length
			? '<button class="btn btn-xs btn-default" data-act="add">Add member price</button>' : '';
		var table = rows.length ? '<table class="table table-sm" style="margin-bottom:6px">' + head + body + '</table>' : '';
		return '<div class="ffl-member-prices" style="padding-bottom:16px">' + regular + table + add + '</div>';
	}

	// values: the dialog's; ctx: {doctype, name, row?}. → save_member_price's args.
	function args(values, ctx) {
		return {
			doctype: ctx.doctype, name: ctx.name, plan: ctx.row ? ctx.row.plan : values.plan,
			benefit: ctx.row ? ctx.row.name : null, benefit_type: values.benefit_type, value: num(values.value),
			uses_per_day: Math.max(0, Math.floor(num(values.uses_per_day))),
			days: (Array.isArray(values.days) ? values.days.join(', ') : values.days) || null,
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

	// On an Item the section sits under its price fields (the dashboard is the Connections tab, out
	// of sight); on an Item Group, which has no tabs, at the top of the dashboard.
	function pricesSection(frm) {
		var f = frm.doctype === 'Item' && (frm.fields_dict.msrp || frm.fields_dict.standard_rate);
		var $sec = f && f.$wrapper && f.$wrapper.closest('.form-section');
		return $sec && $sec.length ? $sec : null;
	}

	function show(frm, out) {
		var item = frm.doctype === 'Item';
		var $after = pricesSection(frm);
		var $parent = $after ? $after.parent() : $(frm.dashboard.parent);
		var empty = !out || out.never || (!(out.rows || []).length && !(Number(out.can_edit) && (out.plans || []).length));
		if (empty) { $parent.find('.ffl-member-prices-section').remove(); return; }   // nothing to show or add
		var $body = $parent.find($after ? '.ffl-member-prices-section .form-column' : '.ffl-member-prices-section .section-body');
		if (!$body.length && $after) {
			$body = $('<div class="form-column col-sm-12"></div>');
			$('<div class="form-section card-section visible-section ffl-member-prices-section">').attr('data-doc', frm.doc.name).append('<div class="section-head">' + frappe.utils.escape_html(__('Member prices')) + '</div>')
				.append($('<div class="section-body"></div>').append($body)).insertAfter($after);
		}
		// "custom": the dashboard's reset on each refresh takes the section away with the others.
		if (!$body.length) $body = frm.dashboard.add_section('', __('Member prices'), 'custom ffl-member-prices-section');
		$body.html(api.rowsHtml(out, { money: money, item: item }));
		if (!$after) frm.dashboard.show();
		$body.off('click.fflmp').on('click.fflmp', '[data-act]', function (e) {
			var $b = $(e.currentTarget);
			var row = ((out && out.rows) || []).find(function (r) { return r.name === $b.attr('data-name'); });
			act($b.attr('data-act'), frm, out, row);
		});
	}

	// The section under an Item's price fields outlives the refresh (only the dashboard is reset), so
	// another record's section is taken away before this one loads.
	function load(frm) {
		$(frm.wrapper).find('.ffl-member-prices-section').filter(function () {
			return $(this).attr('data-doc') !== frm.doc.name;
		}).remove();
		if (frm.is_new() || !frappe.user.has_role(READ_ROLES)) return;
		var name = frm.doc.name;
		frappe.call({ method: M + 'get_member_prices', args: { doctype: frm.doctype, name: name } }).then(function (r) {
			if (frm.doc.name === name) show(frm, r && r.message);
		}, function () { $(frm.wrapper).find('.ffl-member-prices-section').remove(); });
	}

	function write(method, a, frm) {
		return frappe.call({ method: M + method, args: a, freeze: true }).then(function (r) {
			if (r && r.message) show(frm, r.message);
		});
	}

	var DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
	var VALUE_LABELS = { 'Percent off': __('Percent off'), 'Amount off': __('Amount off'), 'Fixed price': __('Member price') };
	// As parse_days reads them: any separator, case or spelling that starts with the day's three letters.
	function dayList(row) {
		return String((row && row.days) || '').split(/[\s,;]+/).filter(Boolean).map(function (w) {
			return w.slice(0, 3).charAt(0).toUpperCase() + w.slice(1, 3).toLowerCase();
		});
	}
	// A dialog in Frappe blanks a required 0 (a free price) when it redraws the field, and for any depends_on: so
	// the label is set on its own, and the uses field shows the period.
	function valueLabel(d) {
		d.fields_dict.value.set_label(VALUE_LABELS[d.get_value('benefit_type')] || __('Value'));
	}

	function showPeriod(d) {
		d.set_df_property('uses_period', 'hidden', d.get_value('uses_per_day') > 0 ? 0 : 1);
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
					default: row ? row.benefit_type : 'Percent off', onchange: function () { valueLabel(d); } },
				{ fieldname: 'value', fieldtype: 'Float', label: VALUE_LABELS[row ? row.benefit_type : 'Percent off'], reqd: 1,
					default: row ? row.value : undefined },
				{ fieldname: 'uses_per_day', fieldtype: 'Int', label: __('Uses per member'),
					default: row && Number(row.uses_per_day) ? row.uses_per_day : undefined,
					onchange: function () { showPeriod(d); } },
				{ fieldname: 'uses_period', fieldtype: 'Select', label: __('Uses counted per'),
					options: ['Day', 'Week', 'Month', 'Membership period'], default: row ? (row.uses_period || 'Day') : 'Day' },
				{ fieldname: 'for_guests', fieldtype: 'Check', label: __("For the member's guests"),
					default: row ? row.for_guests : 0 },
				{ fieldname: 'days', fieldtype: 'MultiCheck', label: __('Only on days'), columns: 7, sort_options: false,
					options: DAYS.map(function (day) { return { label: __(day), value: day, checked: dayList(row).indexOf(day) >= 0 }; }) },
				{ fieldname: 'label', fieldtype: 'Data', label: __('Reason shown on the sale'), default: row ? row.label : undefined },
			],
			primary_action_label: __('Save'),
			primary_action: function (values) {
				write('save_member_price', api.args(values, ctx), frm).then(function () { d.hide(); });
			},
		});
		showPeriod(d);   // not `hidden` on the field: Frappe never fills a Select that is first drawn hidden
		d.show();
	}

	['Item', 'Item Group'].forEach(function (dt) {
		frappe.ui.form.on(dt, { refresh: load });
	});
})();
