// Marketing Import: attach a CSV → Preview (a dry run of ffl_core.api.marketing.import_contacts) → Import N
// contacts (the same call for real). Changing the file, the consent answer or the tags throws the preview
// away, and with it the Import button.
(function () {
	'use strict';

	var IMPORT = 'ffl_core.api.marketing.import_contacts';
	var CHANNELS = {   // the consent answer -> where they agreed, as the contact's consent channel says it
		'Yes, on a sign-up sheet': 'sign-up sheet',
		'Yes, in store': 'in store',
		'Yes, on another list': 'another list',
	};
	var SHOWN = 20;   // preview rows on the page; the download has them all
	var CHUNK = 500;  // rows per call, when their statuses are read and when they are imported
	var esc = function (value) { return frappe.utils.escape_html(String(value == null ? '' : value)); };

	// ── reading the file ────────────────────────────────────────────────────────────────────────────────

	function column(header, names) {
		for (var i = 0; i < header.length; i++) {
			if (names.indexOf(header[i]) !== -1) return i;
		}
		return -1;
	}

	// [{email, first_name, last_name}] from CSV text. A header row names the columns (email, first name,
	// last name, or one name column); without one the first column is the address.
	function parse(text) {
		var table = frappe.utils.csv_to_array(text.replace(/^﻿/, '')).filter(function (row) {
			return row.some(function (cell) { return String(cell || '').trim(); });
		});
		if (!table.length) return [];
		var header = table[0].map(function (cell) { return String(cell || '').trim().toLowerCase().replace(/[\s_-]+/g, ' '); });
		var email = column(header, ['email', 'e mail', 'email address', 'e mail address']);
		var first = column(header, ['first name', 'firstname', 'first']);
		var last = column(header, ['last name', 'lastname', 'last', 'surname']);
		var full = column(header, ['name', 'full name']);
		var body = table;
		if (email !== -1) {
			body = table.slice(1);
		} else {
			email = 0;
		}
		return body.map(function (row) {
			var cell = function (i) { return i === -1 ? '' : String(row[i] == null ? '' : row[i]).trim(); };
			var out = { email: cell(email), first_name: cell(first), last_name: cell(last) };
			if (!out.first_name && !out.last_name && full !== -1) {
				var parts = cell(full).split(/\s+/);
				out.first_name = parts.shift() || '';
				out.last_name = parts.join(' ');
			}
			return out;
		});
	}

	function readFile(url) {
		return fetch(url, { credentials: 'same-origin' }).then(function (r) {
			if (!r.ok) throw new Error(__('The file could not be read.'));
			return r.text();
		});
	}

	// The status each address has now, read in chunks (who is on file, and as what).
	function statuses(emails) {
		var chunks = [];
		for (var i = 0; i < emails.length; i += CHUNK) chunks.push(emails.slice(i, i + CHUNK));
		return Promise.all(chunks.map(function (chunk) {
			// A POST: frappe.db.get_list puts the addresses in the URL, which the server refuses past about 100.
			return frappe.xcall('frappe.desk.reportview.get_list', {
				doctype: 'Marketing Contact', filters: { name: ['in', chunk] }, fields: ['name', 'status'], limit: chunk.length,
			});
		})).then(function (parts) {
			var out = {};
			parts.forEach(function (rows) { rows.forEach(function (r) { out[r.name] = r.status; }); });
			return out;
		});
	}

	function normal(email) {
		var value = String(email || '').trim().toLowerCase();
		return /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value) ? value : '';
	}

	// One line per row: what it is now and what the import does to it.
	function outcomes(rows, current, report, frm) {
		var seen = {};
		var invalid = {};
		(report.invalid || []).forEach(function (v) { invalid[String(v)] = true; });
		var agreed = !!CHANNELS[frm.doc.agreed];
		var tagging = !!(frm.doc.tags || '').trim();
		return rows.map(function (row) {
			var email = normal(row.email);
			var name = [row.first_name, row.last_name].filter(Boolean).join(' ');
			var now, after, colour;
			if (!email || invalid[row.email]) {
				now = __('Invalid email'); colour = 'red'; after = __('Not imported');
			} else if (seen[email]) {
				now = __('Listed twice'); colour = 'gray'; after = __('Not imported');
			} else {
				var status = current[email];
				if (!status) {
					now = __('New'); colour = 'green'; after = agreed ? __('Subscribed') : __('Not Subscribed');
				} else if (status === 'Unsubscribed') {
					now = __(status); colour = 'orange'; after = __('Stays unsubscribed');
				} else if (status === 'Bounced' || status === 'Complained') {
					now = __(status); colour = 'red'; after = status === 'Bounced' ? __('Stays bounced') : __('Stays complained');
				} else {
					now = __('On list'); colour = 'gray';
					after = status === 'Not Subscribed' && agreed ? __('Subscribed') : (tagging ? __('Tags added') : __('No change'));
				}
			}
			seen[email] = true;
			return { email: row.email, name: name, now: now, colour: colour, after: after };
		});
	}

	// ── the page ───────────────────────────────────────────────────────────────────────────────────────

	// Nothing on this form needs saving but the file: no "Not saved", no prompt on leaving.
	function quiet(frm) {
		frm.doc.__unsaved = 0;
		frm.page.clear_indicator();
	}

	function area(frm) {
		return frm.get_field('result').$wrapper;
	}

	function reset(frm) {
		frm.mkt_preview = null;
		area(frm).empty();
		draw(frm);
	}

	function tile(n, label, colour) {
		var tone = colour ? ' style="color:var(--text-on-' + colour + ', var(--text-color))"' : '';
		return '<div class="mkt-tile"><div class="mkt-tile-n"' + tone + '>' + esc(format_number(n, null, 0)) + '</div>'
			+ '<div class="mkt-tile-l">' + esc(label) + '</div></div>';
	}

	function render(frm) {
		var p = frm.mkt_preview;
		if (!p) return;
		var r = p.report;
		var notImported = p.rows.length - r.created - r.existing - r.kept_suppressed;
		var lines = p.lines.slice(0, SHOWN).map(function (l) {
			return '<tr><td>' + esc(l.email) + '</td><td>' + esc(l.name) + '</td><td><span class="indicator-pill '
				+ l.colour + '">' + esc(l.now) + '</span></td><td>' + esc(l.after) + '</td></tr>';
		}).join('');
		area(frm).html(
			'<div class="mkt-tiles">' + tile(r.created, __('New')) + tile(r.existing, __('Already on list'))
			+ tile(r.kept_suppressed, __('Stay unsubscribed or bounced'), r.kept_suppressed ? 'orange' : '')
			+ tile(notImported, __('Not imported'), notImported ? 'red' : '') + '</div>'
			+ '<table class="table table-sm mkt-import-table"><thead><tr><th>' + esc(__('Email')) + '</th><th>' + esc(__('Name'))
			+ '</th><th>' + esc(__('Now')) + '</th><th>' + esc(__('After import')) + '</th></tr></thead><tbody>' + lines + '</tbody></table>'
			+ '<div class="text-muted mkt-import-foot">' + esc(__('{0} of {1}', [Math.min(SHOWN, p.lines.length), p.lines.length]))
			+ ' <a href="#" class="mkt-download">' + esc(__('Download full preview')) + '</a></div>');
		area(frm).find('.mkt-download').on('click', function (e) {
			e.preventDefault();
			download(p.lines);
		});
	}

	function download(lines) {
		var cell = function (v) { return '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"'; };
		var text = [['Email', 'Name', 'Now', 'After import'].join(',')].concat(lines.map(function (l) {
			return [l.email, l.name, l.now, l.after].map(cell).join(',');
		})).join('\n');
		var a = document.createElement('a');
		a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
		a.download = 'import-preview.csv';
		a.click();
		URL.revokeObjectURL(a.href);
	}

	function args(frm, rows, dryRun) {
		var file = (frm.doc.csv_file || '').split('/').pop().replace(/\.[^.]*$/, '');
		var out = { contacts: rows, tags: frm.doc.tags || '', dry_run: dryRun ? 1 : 0, source: file };
		if (CHANNELS[frm.doc.agreed]) out.consent_channel = CHANNELS[frm.doc.agreed];
		return out;
	}

	function preview(frm) {
		var asked = [frm.doc.csv_file, frm.doc.agreed, frm.doc.tags].join('\n');
		frappe.dom.freeze(__('Checking every row...'));
		readFile(frm.doc.csv_file).then(function (text) {
			var rows = parse(text);
			return frappe.call({ method: IMPORT, args: args(frm, rows, true) }).then(function (r) {
				return statuses(rows.map(function (row) { return normal(row.email); }).filter(Boolean)).then(function (current) {
					return { rows: rows, report: r.message, current: current };
				});
			});
		}).then(function (out) {
			frappe.dom.unfreeze();
			if ([frm.doc.csv_file, frm.doc.agreed, frm.doc.tags].join('\n') !== asked) return;   // changed meanwhile
			frm.mkt_preview = { asked: asked, rows: out.rows, report: out.report, lines: outcomes(out.rows, out.current, out.report, frm) };
			render(frm);
			draw(frm);
		}, function (error) {
			frappe.dom.unfreeze();
			if (!error) frappe.msgprint(__('The list was not checked. Click Preview again.'));
			else if (error.message) frappe.msgprint(esc(error.message));
		});
	}

	// CHUNK rows a call, one after another: a call has to end before the web server's timeout.
	function run(frm) {
		var p = frm.mkt_preview;
		var seen = {};
		var rows = p.rows.filter(function (row) {   // an address in two parts would count twice
			var email = normal(row.email);
			if (email && seen[email]) return false;
			seen[email] = true;
			return true;
		});
		var done = 0;
		var next = function (from) {
			if (from >= rows.length) return null;
			return frappe.call({ method: IMPORT, args: args(frm, rows.slice(from, from + CHUNK), false) }).then(function (r) {
				done += (r.message.created || 0) + (r.message.existing || 0);
				return next(from + CHUNK);
			});
		};
		frappe.dom.freeze(__('Importing...'));
		next(0).then(function () {
			frappe.dom.unfreeze();
			frm.mkt_preview = null;
			// The list has done its work: it is not kept on the form.
			var leave = function () {
				frappe.set_route('List', 'Marketing Contact').then(function () {
					frappe.show_alert({ message: __('{0} imported', [format_number(done, null, 0)]), indicator: 'green' });
				});
			};
			frappe.call({ method: 'ffl_core.ffl_core.doctype.marketing_import.marketing_import.forget_file' }).then(leave, leave);
		}, function () {
			frappe.dom.unfreeze();
			frappe.msgprint(__('{0} of {1} imported. Import again to add the rest.',
				[format_number(done, null, 0), format_number(p.report.created + p.report.existing, null, 0)]));
		});
	}

	function draw(frm) {
		frm.clear_custom_buttons();
		frm.add_custom_button(__('Cancel'), function () { frappe.set_route('List', 'Marketing Contact'); });
		if (!frm.doc.csv_file) return;
		var p = frm.mkt_preview;
		var current = p && p.asked === [frm.doc.csv_file, frm.doc.agreed, frm.doc.tags].join('\n');
		var ready = current ? p.report.created + p.report.existing : 0;
		if (ready) {
			frm.add_custom_button(__('Import {0} contacts', [format_number(ready, null, 0)]), function () { run(frm); }, null, 'primary');
		} else if (!current) {
			frm.add_custom_button(__('Preview'), function () { preview(frm); }, null, 'primary');
		}
	}

	function style() {
		if (document.getElementById('mkt-import-style')) return;
		$('<style id="mkt-import-style">'
			+ 'body[data-route^="Form/Marketing Import"] .frappe-control[data-fieldname="result"]{container-type:inline-size}'
			+ '.mkt-tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:4px 0 16px}'
			+ '@container (max-width:560px){.mkt-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}'
			+ '.mkt-tile{border:1px solid var(--border-color);border-radius:var(--border-radius-md);padding:12px 14px}'
			+ '.mkt-tile-n{font-size:var(--text-2xl);font-weight:600}'
			+ '.mkt-tile-l{color:var(--text-muted)}'
			+ '.mkt-import-table{margin-bottom:8px}.mkt-import-table td{overflow-wrap:anywhere}.mkt-import-table td .indicator-pill{white-space:nowrap}.mkt-import-table th:first-child,.mkt-import-table td:first-child{padding-left:0}'
			+ '.mkt-import-foot{margin-bottom:16px}'
			+ '</style>').appendTo(document.head);
	}

	frappe.ui.form.on('Marketing Import', {
		setup: function (frm) {
			style();
			frappe.call({ method: 'ffl_core.api.marketing.tag_counts', type: 'GET' }).then(function (r) {
				frm.set_df_property('tags', 'options', (r.message || []).map(function (t) { return t.tag; }).join('\n'));
			});
		},
		refresh: function (frm) {
			frm.disable_save();
			frm.set_intro('');
			frm.page.set_title(__('Import'));
			quiet(frm);
			if (!frm.mkt_preview) area(frm).empty();
			draw(frm);
		},
		// The file is kept (it is attached to this form); the answer and the tags only live on the screen,
		// with the preview they belong to.
		csv_file: function (frm) {
			var agreed = frm.doc.agreed, tags = frm.doc.tags;
			frm.save().then(function () {
				frm.doc.agreed = agreed;   // the save stores neither: back on the screen as they were
				frm.doc.tags = tags;
				frm.refresh_field('agreed');
				frm.refresh_field('tags');
				reset(frm);
			});
		},
		agreed: function (frm) { quiet(frm); reset(frm); },
		tags: function (frm) { quiet(frm); reset(frm); },
	});
})();
