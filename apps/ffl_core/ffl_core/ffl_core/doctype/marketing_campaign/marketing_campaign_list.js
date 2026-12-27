// Marketing Campaign list: the status in its colour, who it goes to, when, and for each row its numbers
// (ffl_core.api.marketing_campaigns.campaign_list): a progress bar while it is being sent, sent / opened /
// clicked once it went out. One that is held, stopped or missed its time has a red dot with the reason.
(function () {
	'use strict';

	var COLOURS = { Draft: 'gray', Scheduled: 'purple', Sending: 'blue', Paused: 'orange', Sent: 'green', Cancelled: 'gray' };
	var esc = function (value) { return frappe.utils.escape_html(String(value == null ? '' : value)); };

	function pct(part, whole) {
		return whole ? Math.round((100 * part) / whole) + '%' : '';
	}

	function audience(doc) {
		if (doc.not_opened) return __('Did not open {0}', [doc.not_opened]);
		if (Number(doc.all_subscribed)) return __('Everyone subscribed');
		return (doc.include_tags || '').split(',').filter(Boolean).join(', ');
	}

	function when(doc) {
		var value = { Scheduled: doc.scheduled_at, Draft: doc.scheduled_at, Sending: doc.started_at, Paused: doc.started_at }[doc.status]
			|| doc.finished_at || doc.started_at;
		return value ? moment(value).format('MMM D, h:mm A') : '';
	}

	function numbers(row) {
		var s = row.stats || {};
		if (row.status === 'Sending' || row.status === 'Paused') {
			var total = (s.sent || 0) + (s.skipped || 0) + (s.remaining || 0);
			var done = total ? Math.round((100 * ((s.sent || 0) + (s.skipped || 0))) / total) : 0;
			return '<span class="mkt-meter" role="progressbar" aria-valuenow="' + done + '" aria-valuemin="0" aria-valuemax="100">'
				+ '<span style="width:' + done + '%"></span></span> ' + esc(__('{0} / {1}', [format_number(s.sent || 0, null, 0),
					format_number(total, null, 0)]));
		}
		if (row.status === 'Sent' || (row.status === 'Cancelled' && s.sent)) {
			return esc(__('{0} sent', [format_number(s.sent || 0, null, 0)])) + ' · ' + esc(__('{0} opened', [pct(s.opened || 0, s.sent)]))
				+ ' · ' + esc(__('{0} clicked', [pct(s.clicked || 0, s.sent)]));
		}
		return '';
	}

	// Desk pins the list's columns in pixels once they are drawn, so the right side of a row must not change
	// width when the numbers arrive: every row gets a slot of one width first, and the numbers go into it.
	function slots(listview) {
		listview.$result.find('.list-row-container .list-row-activity').each(function () {
			if (!$(this).children('.mkt-numbers').length) $(this).prepend('<span class="mkt-numbers"></span>');
		});
		if (listview.sync_right_width) listview.sync_right_width();   // the columns to the left line up again
	}

	// lazy: one read of the latest 200 campaigns for the visible rows; upgrade path: read the visible keys only.
	function decorate(listview) {
		var names = (listview.data || []).map(function (d) { return d.name; });
		if (!names.length) return;
		slots(listview);
		frappe.call({
			method: 'ffl_core.api.marketing_campaigns.campaign_list', type: 'GET',
			args: { limit: Math.min(names.length + 20, 200) },
		}).then(function (r) {
			var rows = {};
			(r.message || []).forEach(function (row) { rows[row.campaign] = row; });
			listview.$result.find('.list-row-container').each(function () {
				var $row = $(this);
				var row = rows[$row.find('[data-name]').first().attr('data-name')];
				var html = row ? numbers(row) : '';
				if (row && row.status !== 'Cancelled' && row.last_error) {
					html = '<span class="mkt-dot" title="' + esc(row.last_error) + '" aria-label="' + esc(row.last_error) + '"></span>' + html;
				}
				$row.find('.mkt-numbers').html(html);
			});
		});
	}

	function style() {
		if (document.getElementById('mkt-campaign-list-style')) return;
		$('<style id="mkt-campaign-list-style">'
			+ '.mkt-numbers{display:inline-block;width:300px;margin-right:16px;text-align:right;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--text-color)}'
			+ '.mkt-meter{display:inline-block;width:80px;height:6px;border-radius:3px;background:var(--control-bg);vertical-align:middle;overflow:hidden}'
			+ '.mkt-meter span{display:block;height:100%;background:var(--blue-500)}'
			+ '.mkt-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--red-500);margin-right:6px;vertical-align:middle}'
			// A Desk list is as wide as its content and scrolls sideways under its right side when that is wider than
			// the window: every column takes the width of the widest one. Desk also keeps the left at 80% of the row,
			// which with the numbers on the right always overflows, so here the left gives way. Where the numbers
			// show, the four columns are capped at what is left beside them (806px = app sidebar, page padding, the
			// right side and the gaps between the columns); in a narrower window the numbers are left out.
			+ 'body[data-route^="List/Marketing Campaign"] .frappe-list .list-row-head .level-left,'
			+ 'body[data-route^="List/Marketing Campaign"] .frappe-list .list-row .level-left{min-width:0}'
			// (the selector is Desk's own for a column's 400px cap, so that this cap is the one that counts)
			+ '@media (min-width:1366px){body[data-route^="List/Marketing Campaign"] .layout-main-section-wrapper:not(.disable-scrolling)'
			+ ' .frappe-list .result-container .result .level-left .list-row-col{max-width:calc((100vw - 806px) / 4)}}'
			+ '@media (max-width:1365px){.frappe-list .list-row .list-row-activity > .mkt-numbers{display:none}}'
			+ '</style>').appendTo(document.head);
	}

	frappe.listview_settings['Marketing Campaign'] = {
		add_fields: ['status', 'all_subscribed', 'include_tags', 'not_opened', 'scheduled_at', 'started_at', 'finished_at'],
		hide_name_column: true,
		get_indicator: function (doc) {
			return [__(doc.status), COLOURS[doc.status] || 'gray', 'status,=,' + doc.status];
		},
		formatters: {
			include_tags: function (value, df, doc) { return esc(audience(doc)); },
			scheduled_at: function (value, df, doc) { return esc(when(doc)); },
		},
		onload: function (listview) {
			style();
			listview.page.set_title(__('Campaigns'));
		},
		refresh: function (listview) {
			listview.page.set_primary_action(__('New campaign'), function () { listview.make_new_doc(); }, 'add');
			decorate(listview);
		},
	};
})();
