// Marketing Settings: four cards on top (the marketing switch, whether bounces and complaints come back,
// the sender, store customers), the Automatic emails table (one row per automatic email: its mode, its
// template, the last seven days; Add email makes a Marketing Custom Email, whose name links to it), then the sending fields. The cards and the table are drawn from
// ffl_core.api.marketing_automations.overview; the switches and modes are the form's own fields
// (enabled, auto_subscribe_customers, the automations child table), saved with Save. Turning an email
// Live asks once before the save. "Send test to me" queues a test email for the logged-in employee
// through the whole sending path (ffl_core.api.marketing_mail.send_test_email).
(function () {
	'use strict';

	var MODES = ['Off', 'Dry run', 'Live'];

	frappe.ui.form.on('Marketing Settings', {
		refresh: function (frm) {
			frm.add_custom_button(__('Send test to me'), function () { sendTestEmail(frm); });
			frm.__saved_modes = modesOf(frm);
			frm.__live_confirmed = false;
			load(frm);
		},
		enabled: function (frm) { drawCards(frm); },
		auto_subscribe_customers: function (frm) { drawCards(frm); },
		validate: function (frm) {
			if (frm.__live_confirmed) return;
			var turning = (frm.__overview ? frm.__overview.automations : []).filter(function (a) {
				return modeOf(frm, a.key) === 'Live' && (frm.__saved_modes[a.key] || 'Off') !== 'Live';
			});
			if (!turning.length) return;
			frappe.validated = false;
			var names = turning.map(function (a) { return a.label; }).join(', ');
			frappe.confirm(__('Turn on {0}? It emails customers from now on.', [frappe.utils.escape_html(names)]),
				function () { frm.__live_confirmed = true; frm.save(); });
		},
	});

	function load(frm) {
		frappe.call({
			method: 'ffl_core.api.marketing_automations.overview',
			type: 'GET',
			callback: function (r) {
				frm.__overview = (r && r.message) || null;
				drawCards(frm);
				drawTable(frm);
			},
		});
	}

	function modesOf(frm) {
		var out = {};
		(frm.doc.automations || []).forEach(function (row) { out[row.key] = row.mode; });
		return out;
	}

	function modeOf(frm, key) {
		var row = (frm.doc.automations || []).find(function (r) { return r.key === key; });
		return row ? row.mode : 'Off';
	}

	function setMode(frm, key, mode) {
		var row = (frm.doc.automations || []).find(function (r) { return r.key === key; });
		if (!row) row = frm.add_child('automations', { key: key });
		frappe.model.set_value(row.doctype, row.name, 'mode', mode);
		frm.dirty();
	}

	function card(title, inner) {
		return '<div style="flex:1 1 160px;padding:12px 14px;border:1px solid var(--border-color);border-radius:var(--border-radius-md)">'
			+ '<div class="text-muted" style="margin-bottom:4px">' + title + '</div>' + inner + '</div>';
	}

	function checkbox(field, label, checked) {
		return '<label style="display:flex;align-items:flex-start;gap:8px;margin:0">'
			+ '<input type="checkbox" style="flex:none;margin-top:3px" data-field="' + field + '"' + (checked ? ' checked' : '') + '> ' + label + '</label>';
	}

	function drawCards(frm) {
		var field = frm.get_field('overview_html');
		if (!field) return;
		var o = frm.__overview || {};
		var esc = frappe.utils.escape_html;
		var feedback = o.connected
			? __('Connected')
				+ (o.verified_at ? ' <span class="text-muted" style="margin-left:6px;white-space:nowrap">'
					+ esc(frappe.datetime.prettyDate(o.verified_at)) + '</span>' : '')
			: frappe.ui.badge.html({ label: __('Not connected'), theme: 'amber' });
		var html = '<div style="display:flex;flex-wrap:wrap;gap:12px;max-width:960px;margin-bottom:16px">'
			+ card(__('Marketing email'), checkbox('enabled', __('Enabled'), frm.doc.enabled))
			+ card(__('Bounces and complaints'), feedback)
			+ card(__('From'), o.sender ? esc(o.sender) : frappe.ui.badge.html({ label: __('Not set'), theme: 'amber' }))
			+ card(__('Store customers'), checkbox('auto_subscribe_customers', __('Subscribe store customers'),
				frm.doc.auto_subscribe_customers))
			+ '</div>';
		var $wrap = $(field.wrapper).html(html);
		$wrap.find('input[data-field]').on('change', function () {
			frm.set_value($(this).attr('data-field'), this.checked ? 1 : 0);
		});
	}

	function drawTable(frm) {
		var field = frm.get_field('automations_html');
		if (!field) return;
		var esc = frappe.utils.escape_html;
		var rows = (frm.__overview && frm.__overview.automations) || [];
		var body = rows.map(function (a) {
			var options = MODES.map(function (m) {
				return '<option value="' + m + '"' + (modeOf(frm, a.key) === m ? ' selected' : '') + '>' + __(m) + '</option>';
			}).join('');
			return '<tr data-key="' + esc(a.key) + '">'
				+ '<td>' + (a.custom
					? '<a style="text-decoration:underline" href="/app/marketing-custom-email/' + encodeURIComponent(a.key) + '">' + esc(a.label) + '</a>'
					: esc(a.label)) + '</td>'
				+ '<td><select class="form-control input-xs" aria-label="' + esc(a.label + ' mode') + '">' + options + '</select></td>'
				+ '<td><a style="text-decoration:underline" href="/app/marketing-template/' + encodeURIComponent(a.template) + '">' + esc(a.template) + '</a></td>'
				+ '<td>' + lastWeek(a) + '</td></tr>';
		}).join('');
		var html = '<div class="mkt-auto" style="overflow-x:auto;max-width:960px;margin-bottom:16px"><style>.mkt-auto td{vertical-align:middle}.mkt-auto a[data-kind]{white-space:nowrap}</style>'
			+ '<table class="table table-bordered" style="margin:0">'
			+ '<thead><tr><th style="width:30%">' + __('Email') + '</th><th style="width:20%">' + __('Mode') + '</th>'
			+ '<th style="width:25%">' + __('Template') + '</th><th style="width:25%">' + __('Last 7 days') + '</th></tr></thead>'
			+ '<tbody>' + body + '</tbody></table>'
			+ '<button type="button" class="btn btn-default btn-xs mkt-auto-add" style="margin-top:8px">' + __('Add email') + '</button></div>';
		var $wrap = $(field.wrapper).html(html);
		$wrap.find('select').on('change', function () {
			setMode(frm, $(this).closest('tr').attr('data-key'), $(this).val());
		});
		$wrap.find('.mkt-auto-add').on('click', function () {
			if (frm.is_dirty()) {
				frappe.msgprint(__('Save the settings first.'));
				return;
			}
			frappe.new_doc('Marketing Custom Email');
		});
		$wrap.find('a[data-kind]').on('click', function (e) {
			e.preventDefault();
			frappe.route_options = { mail: $(this).closest('tr').attr('data-key'), kind: $(this).attr('data-kind'),
				occurred_at: ['>=', frm.__overview.window_start] };
			frappe.set_route('List', 'Marketing Event');
		});
	}

	// The last seven days: "N sent", then what came of them (opened, clicks, orders and their amount),
	// each a link to its events; "N would send" in a dry run. Blank when there is nothing.
	function lastWeek(a) {
		function link(kind, text) { return '<a href="#" style="text-decoration:underline" data-kind="' + kind + '">' + text + '</a>'; }
		if (a.mode === 'Dry run' && a.would_send) return link('Would send', __('{0} would send', [a.would_send]));
		var parts = [];
		if (a.sent) parts.push(link('Sent', __('{0} sent', [a.sent])));
		if (a.opened) parts.push(link('Opened', __('{0} opened', [a.opened])));
		if (a.clicks) parts.push(link('Clicked', ffl.count(a.clicks, 'click', 'clicks')));
		if (a.orders) {
			parts.push(link('Purchased', ffl.count(a.orders, 'order', 'orders') + ', '
				+ frappe.utils.escape_html(format_currency(a.revenue))));
		}
		return parts.join('<br>');
	}

	function sendTestEmail(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__('Save the settings first.'));
			return;
		}
		frappe.call({
			method: 'ffl_core.api.marketing_mail.send_test_email',
			freeze: true,
			freeze_message: __('Sending...'),
			silent: true,   // messages are shown below, so a missing method is not a stack-trace dialog
			callback: function (r) {
				if (showServerMessages(r)) return;
				var out = (r && r.message) || {};
				var address = out.email || frappe.session.user_email || frappe.session.user;
				if (out.queued) {
					frappe.show_alert({ message: __('Test email queued for {0}.', [address]), indicator: 'green' });
				} else if (out.status) {
					// Not queued: the address is suppressed (Unsubscribed, Bounced or Complained).
					frappe.show_alert({ message: __('Not sent: {0} is {1}.', [address, __(out.status)]), indicator: 'orange' });
				} else {
					frappe.show_alert({ message: __('Not sent: the test email was not queued.'), indicator: 'orange' });
				}
			},
			error: function (r) {
				var raw = (r && r._server_messages) || '';
				if (/Failed to get method|No module named|has no attribute/i.test(raw) || (r && r.exc_type === 'AppNotInstalledError')) {
					frappe.msgprint({ title: __('Not available'), message: __('This POS version cannot send a test email.'), indicator: 'red' });
				} else if (!showServerMessages(r)) {
					frappe.msgprint({ title: __('Test email failed'), message: __('The test email was not sent. See the Error Log.'), indicator: 'red' });
				}
			},
		});
	}

	// Show what the server said; true when it said anything.
	function showServerMessages(r) {
		if (!r || !r._server_messages) return false;
		frappe.msgprint(JSON.parse(r._server_messages));
		return true;
	}
})();
