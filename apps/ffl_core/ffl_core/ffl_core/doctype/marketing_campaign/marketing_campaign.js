// Marketing Campaign form, one shape per status.
//
// Draft: the content, the audience (with who it reaches now), when, and the email as its first recipient
// gets it. Preview asks ffl_core.api.marketing_campaigns.campaign_preview and puts a confirmation bar at the
// top: how many, to whom, now or when, who is skipped and why, when it was counted. The bar's button sends
// (campaign_send) or schedules (campaign_schedule) with the preview's code; any change to the form takes the
// bar away, so nothing is sent that was not previewed as it stands. The server refuses a stale code anyway.
// Scheduled: read-only; Back to draft and Cancel campaign. Sending / Paused / Cancelled: progress and
// numbers; Pause, or Cancel the rest and Resume. Sent: the results, and a draft of a resend to those who
// did not open.
(function () {
	'use strict';

	var API = 'ffl_core.api.marketing_campaigns.';
	var MANAGER_ROLES = ['Sales Manager', 'System Manager'];
	var MARKETING_ROLES = ['Marketing User'].concat(MANAGER_ROLES);
	var POLL = 10000;   // ms between progress reads while a campaign is being sent
	var SKIP_TEXT = {
		not_subscribed: 'not subscribed',
		unsubscribed: 'unsubscribed',
		bounced: 'bounced',
		complained: 'complained',
		already_done: 'already got it',
		status: 'No longer subscribed at send time',
		suppressed_before_send: 'Unsubscribed before it went out',
		dropped_by_queue: 'Dropped by the mail queue',
	};
	var esc = function (value) { return frappe.utils.escape_html(String(value == null ? '' : value)); };
	var num = function (n) { return format_number(n || 0, null, 0); };

	function hasAny(roles) {
		return roles.some(function (role) { return frappe.user.has_role(role); });
	}

	function tags(value) {
		return String(value || '').split(',').map(function (t) { return t.trim(); }).filter(Boolean);
	}

	function json(value) {
		try {
			var out = value ? JSON.parse(value) : {};
			return out && typeof out === 'object' && !Array.isArray(out) ? out : {};
		} catch (e) {
			return {};
		}
	}

	function zone() {
		var tz = frappe.boot.time_zone && frappe.boot.time_zone.system;
		try {
			return new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'short' }).formatToParts(new Date())
				.filter(function (p) { return p.type === 'timeZoneName'; })[0].value;
		} catch (e) {
			return tz || '';
		}
	}

	function sendTime(value) {
		return moment(value).format('MMM D, h:mm A');
	}

	function audienceText(doc) {
		var out = Number(doc.all_subscribed) ? __('everyone subscribed') : __('tagged {0}', [tags(doc.include_tags).join(', ')]);
		if (doc.not_opened) out += ', ' + __('did not open {0}', [doc.not_opened]);
		return out;
	}

	// Why it is held, stopped or was not sent.
	function errorLine(doc) {
		return doc.last_error ? '<div class="text-danger mkt-error">' + esc(doc.last_error) + '</div>' : '';
	}

	function skipLine(doc, skipped) {
		var parts = [];
		var total = 0;
		Object.keys(skipped || {}).forEach(function (reason) {
			var n = skipped[reason];
			if (!n) return;
			total += n;
			var text = reason === 'excluded_tag' ? __('tagged {0}', [tags(doc.exclude_tags).join(', ')]) : __(SKIP_TEXT[reason] || reason);
			parts.push(num(n) + ' ' + text);
		});
		return total ? __('{0} skipped', [num(total)]) + ': ' + parts.join(', ') : '';
	}

	// ── the confirmation bar ───────────────────────────────────────────────────────────────────────────

	function clearBar(frm) {
		if (!frm.mkt_preview) return;
		frm.mkt_preview = null;
		frm.dashboard.clear_headline();
		drawButtons(frm);
	}

	function drawBar(frm) {
		var p = frm.mkt_preview;
		var doc = frm.doc;
		var at = doc.scheduled_at;
		var lines = [];
		var canSend = !p.cannot_send && p.recipients > 0 && hasAny(MANAGER_ROLES);
		var html;
		if (p.cannot_send) {
			html = '<div class="mkt-bar mkt-bar-warn" role="alert"><div>' + esc(p.cannot_send) + '</div>'
				+ '<div class="mkt-bar-actions"><button class="btn btn-default btn-sm mkt-keep">' + esc(__('Keep editing')) + '</button></div></div>';
		} else {
			lines.push('<span><span class="mkt-count">' + esc(num(p.recipients)) + '</span> '
				+ esc(p.recipients === 1 ? __('recipient') : __('recipients')) + ', ' + esc(audienceText(doc)) + '</span>');
			lines.push('<strong>' + esc(at ? __('Sends {0}', [sendTime(at) + ' ' + zone()]) : __('Sends now')) + '</strong>');
			var skip = skipLine(doc, p.skipped);
			if (skip) lines.push('<span class="text-muted">' + esc(skip) + '</span>');
			lines.push('<span class="text-muted">' + esc(__('Counted {0}', [moment(p.counted).format('h:mm A')])) + '</span>');
			var flight = (p.in_flight || []).map(function (c) {
				return '<div class="mkt-flight">' + esc(__('{0} is still sending to some of these people.', [c.campaign])) + '</div>';
			}).join('');
			var sendButton = canSend
				? '<button class="btn btn-primary btn-sm mkt-send">' + esc(at
					? __('Schedule for {0}', [sendTime(at)]) : __('Send now to {0}', [num(p.recipients)])) + '</button>'
				: '';
			html = '<div class="mkt-bar"><div class="mkt-bar-line">' + lines.join('') + '</div>' + flight
				+ '<div class="mkt-bar-actions"><button class="btn btn-default btn-sm mkt-keep">' + esc(__('Keep editing')) + '</button>'
				+ sendButton + '</div></div>';
		}
		var $bar = frm.dashboard.set_headline(html, 'white', true).find('.mkt-bar');
		$bar.find('.mkt-keep').on('click', function () { clearBar(frm); });
		$bar.find('.mkt-send').on('click', function () { send(frm); });
		setTimeout(function () { $bar.find('.mkt-keep').trigger('focus'); }, 300);
	}

	function preview(frm) {
		var go = function () {
			frappe.call({ method: API + 'campaign_preview', type: 'GET', args: { campaign: frm.doc.name }, freeze: true })
				.then(function (r) {
					frm.mkt_preview = Object.assign({ counted: frappe.datetime.now_datetime() }, r.message);   // the site's clock, as every other time here
					frm.mkt_preview_seq = (frm.mkt_preview_seq || 0) + 1;   // a quiet preview still on its way is older
					drawPreview(frm, r.message);
					drawButtons(frm);
					drawBar(frm);
				});
		};
		if (frm.is_dirty() || frm.is_new()) frm.save().then(go);
		else go();
	}

	function send(frm) {
		var p = frm.mkt_preview;
		if (!p || frm.is_dirty()) return;
		var method = frm.doc.scheduled_at ? 'campaign_schedule' : 'campaign_send';
		frappe.call({
			method: API + method, args: { campaign: frm.doc.name, confirm: p.confirm }, freeze: true,
			error: function () {
				// A stale code ("Preview again"): show what it is now.
				frm.mkt_preview = null;
				frm.dashboard.clear_headline();
				frm.reload_doc().then(function () { if (frm.doc.status === 'Draft') preview(frm); });
			},
		}).then(function (r) {
			if (!r || !r.message) return;
			frm.mkt_preview = null;
			frm.dashboard.clear_headline();
			frappe.show_alert({ message: r.message.status === 'Scheduled' ? __('Scheduled') : __('Sending'), indicator: 'green' });
			frm.reload_doc();
		});
	}

	// ── the draft ──────────────────────────────────────────────────────────────────────────────────────

	function templateSample(frm) {
		if (!frm.doc.template) return Promise.resolve({});
		if (frm.mkt_sample && frm.mkt_sample.name === frm.doc.template) return Promise.resolve(frm.mkt_sample.sample);
		return frappe.call({ method: API + 'template_get', type: 'GET', args: { template: frm.doc.template } }).then(function (r) {
			frm.mkt_sample = { name: frm.doc.template, sample: (r.message && r.message.sample) || {} };
			return frm.mkt_sample.sample;
		});
	}

	// One box per value of the template's sample that is a word or a number; anything else (a list of
	// items, say) is edited in Variables.
	function drawContent(frm) {
		var $w = frm.get_field('content_html').$wrapper.empty();
		if (frm.doc.status !== 'Draft' || !frm.doc.template) return Promise.resolve();
		if (frm.doc.content) {   // made from New arrivals: what it shows is the website's, changed there and not here
			var cards = json(frm.doc.variables).cards;
			if (frm.doc.content === 'new-arrivals' && Array.isArray(cards)) {
				$w.html('<div class="mkt-from"><a href="/app/new-arrivals"></a></div>');
				$w.find('a').text(cards.length === 1 ? __('1 item from Featured products') : __('{0} items from Featured products', [cards.length]));
			}
			return Promise.resolve();
		}
		return templateSample(frm).then(function (sample) {
			var values = json(frm.doc.variables);
			var filled = Promise.resolve();
			if (!frm.doc.variables && Object.keys(sample).length) {
				filled = frm.set_value('variables', JSON.stringify(sample, null, 2));
				values = sample;
			}
			var keys = Object.keys(sample).filter(function (k) {
				return ['string', 'number'].indexOf(typeof sample[k]) !== -1;
			});
			if (!keys.length) return filled;
			$w.html('<div class="mkt-content"></div>');
			keys.forEach(function (key) {
				var control = frappe.ui.form.make_control({
					parent: $w.find('.mkt-content'),
					df: { fieldtype: 'Data', fieldname: 'mkt_var_' + key, label: frappe.unscrub(key),
						change: function () {
							var now = json(frm.doc.variables);
							var value = control.get_value();
							if (now[key] === value) return;
							now[key] = value;
							frm.set_value('variables', JSON.stringify(now, null, 2));
						} },
					render_input: true,
				});
				control.set_value(values[key] == null ? '' : values[key]);
			});
			return filled;
		});
	}

	// A new campaign is saved as a draft once it has a name and a template, so the email shows at once: on picking
	// the template, or on leaving the name field (not while typing it: the key is made from the name).
	function saveNew(frm) {
		if (frm.is_new() && frm.doc.title && frm.doc.template && !frm.mkt_saving) {
			frm.mkt_saving = true;
			frm.save().finally(function () { frm.mkt_saving = false; });
		}
	}

	function sentCampaigns(frm) {
		return frappe.db.get_list('Marketing Campaign', {
			filters: { status: ['in', ['Sent', 'Sending', 'Paused', 'Cancelled']], name: ['!=', frm.doc.name || ''] },
			fields: ['name', 'title'], order_by: 'modified desc', limit: 50,
		});
	}

	function drawAudience(frm) {
		var $w = frm.get_field('audience_html').$wrapper.empty();
		var draft = frm.doc.status === 'Draft';
		if (!draft) return;
		var everyone = Number(frm.doc.all_subscribed) === 1;
		var name = 'mkt-aud-' + frappe.utils.get_random(6);
		$w.html('<fieldset class="mkt-box"><legend>' + esc(__('Audience')) + '</legend><div class="mkt-recipients"></div>'
			+ '<label class="mkt-radio"><input type="radio" name="' + name + '" value="all"' + (everyone ? ' checked' : '') + '> '
			+ esc(__('Everyone subscribed')) + '</label>'
			+ '<div class="mkt-radio-row"><label class="mkt-radio"><input type="radio" name="' + name + '" value="tags"'
			+ (everyone ? '' : ' checked') + '> ' + esc(__('With any of these tags')) + '</label><div class="mkt-include"></div></div>'
			+ '<div class="mkt-two"><div class="mkt-exclude"></div><div class="mkt-notopened"></div></div></fieldset>');
		var options = (frm.mkt_tags || []).map(function (t) { return t.tag; }).join('\n');
		frm.mkt_drawing = true;
		var include = frappe.ui.form.make_control({
			parent: $w.find('.mkt-include'),
			df: { fieldtype: 'MultiSelect', fieldname: 'mkt_include', label: __('With any of these tags'), options: options,
				change: function () { setIf(frm, 'include_tags', include.get_value()); } },
			render_input: true,
		});
		include.$wrapper.find('.control-label').addClass('sr-only');
		var filled = [include.set_value(frm.doc.include_tags || '')];
		include.$input.prop('disabled', everyone);
		var exclude = frappe.ui.form.make_control({
			parent: $w.find('.mkt-exclude'),
			df: { fieldtype: 'MultiSelect', fieldname: 'mkt_exclude', label: __('Except tags'), options: options,
				change: function () { setIf(frm, 'exclude_tags', exclude.get_value()); } },
			render_input: true,
		});
		filled.push(exclude.set_value(frm.doc.exclude_tags || ''));
		var notOpened = frappe.ui.form.make_control({
			parent: $w.find('.mkt-notopened'),
			df: { fieldtype: 'Select', fieldname: 'mkt_not_opened', label: __('Only if they did not open'), options: [''],
				change: function () { setIf(frm, 'not_opened', notOpened.get_value()); } },
			render_input: true,
		});
		filled.push(sentCampaigns(frm).then(function (rows) {
			var current = frm.doc.not_opened;
			if (current && !rows.some(function (r) { return r.name === current; })) rows.unshift({ name: current, title: current });
			var seen = {};
			rows.forEach(function (r) { seen[r.title || r.name] = (seen[r.title || r.name] || 0) + 1; });
			notOpened.df.options = [{ label: '—', value: '' }].concat(rows.map(function (r) {
				var label = r.title || r.name;
				return { label: seen[label] > 1 ? label + ' · ' + r.name : label, value: r.name };
			}));
			notOpened.refresh();
			return notOpened.set_value(current || '');
		}));
		Promise.all(filled).then(function () { setTimeout(function () { frm.mkt_drawing = false; }, 0); });
		frm.mkt_audience = { name: frm.doc.name, $w: $w, include: include, exclude: exclude, notOpened: notOpened };
		$w.find('input[type=radio]').on('change', function () {
			var all = $w.find('input[type=radio]:checked').val() === 'all';
			include.$input.prop('disabled', all);
			setIf(frm, 'all_subscribed', all ? 1 : 0);
		});
		drawRecipients(frm);
	}

	function setIf(frm, field, value) {
		if (frm.mkt_drawing) return;   // the controls being filled in, not someone changing them
		if (field === 'include_tags' || field === 'exclude_tags') value = tags(value).join(',');
		var old = frm.doc[field];
		if (field === 'include_tags' || field === 'exclude_tags') old = tags(old).join(',');
		if ((old || '') === (value || '') || (field === 'all_subscribed' && Number(old) === Number(value))) return;
		// The draft is saved at once, so that the recipient count is of what is on the screen.
		frm.set_value(field, value).then(function () { if (!frm.is_new()) saveAudience(frm); });
	}

	// One save at a time: a change made while one is on its way is saved after it, from what the controls show
	// (the first save's answer replaces the form's values with what it saved).
	function saveAudience(frm) {
		if (frm.mkt_audience_saving) {
			frm.mkt_audience_again = true;
			return;
		}
		frm.mkt_audience_saving = true;
		frm.save().finally(function () {
			frm.mkt_audience_saving = false;
			if (!frm.mkt_audience_again) return;
			frm.mkt_audience_again = false;
			var a = frm.mkt_audience;
			if (!a || a.name !== frm.doc.name) return;
			setIf(frm, 'include_tags', a.include.get_value());
			setIf(frm, 'exclude_tags', a.exclude.get_value());
			setIf(frm, 'not_opened', a.notOpened.get_value());
			setIf(frm, 'all_subscribed', a.$w.find('input[type=radio]:checked').val() === 'all' ? 1 : 0);
		});
	}

	// Whether the audience controls on the page show this draft's saved audience: then a refresh leaves them as they
	// are, with the cursor in them (a second tag can be typed after the first); otherwise they are drawn again.
	function audienceShown(frm) {
		var a = frm.mkt_audience;
		if (!a || a.name !== frm.doc.name || !$.contains(document, a.$w[0]) || !a.$w.find('.mkt-box').length) return false;
		return tags(a.include.get_value()).join(',') === tags(frm.doc.include_tags).join(',')
			&& tags(a.exclude.get_value()).join(',') === tags(frm.doc.exclude_tags).join(',')
			&& (a.notOpened.get_value() || '') === (frm.doc.not_opened || '')
			&& (a.$w.find('input[type=radio]:checked').val() === 'all') === (Number(frm.doc.all_subscribed) === 1);
	}

	// How many it reaches now, top right of the audience: read from the saved draft.
	function drawRecipients(frm) {
		var $r = frm.get_field('audience_html').$wrapper.find('.mkt-recipients').empty();
		if (frm.is_new() || frm.is_dirty() || !(Number(frm.doc.all_subscribed) || tags(frm.doc.include_tags).length)) return;
		frappe.call({ method: API + 'campaign_audience', type: 'GET', args: { campaign: frm.doc.name } }).then(function (r) {
			var n = (r.message || {}).recipients || 0;
			$r.html('<span class="mkt-count">' + esc(num(n)) + '</span> ' + esc(n === 1 ? __('recipient') : __('recipients')));
		});
	}

	function drawWhen(frm) {
		var $w = frm.get_field('when_html').$wrapper.empty();
		if (frm.doc.status !== 'Draft') return;
		var at = !!(frm.doc.scheduled_at || frm.doc.__mkt_at);
		var name = 'mkt-when-' + frappe.utils.get_random(6);
		$w.html('<fieldset class="mkt-box mkt-when"><legend>' + esc(__('When')) + '</legend>'
			+ '<label class="mkt-radio"><input type="radio" name="' + name + '" value="now"' + (at ? '' : ' checked') + '> ' + esc(__('Now')) + '</label>'
			+ '<label class="mkt-radio"><input type="radio" name="' + name + '" value="at"' + (at ? ' checked' : '') + '> ' + esc(__('At')) + '</label>'
			+ (at ? '<span class="text-muted mkt-zone">' + esc(zone()) + '</span>' : '') + errorLine(frm.doc) + '</fieldset>');
		$w.find('input[type=radio]').on('change', function () {
			var later = $w.find('input[type=radio]:checked').val() === 'at';
			clearBar(frm);
			frm.doc.__mkt_at = later ? 1 : 0;
			if (!later && frm.doc.scheduled_at) frm.set_value('scheduled_at', '');
			frm.refresh_field('scheduled_at');
			drawWhen(frm);
		});
	}

	function drawPreview(frm, p) {
		var $w = frm.get_field('preview_html').$wrapper;
		if (!p || !p.html) {
			// Before a template is picked, an empty email: the form has its two columns from the start.
			$w.html(frm.doc.template ? '' : '<div class="mkt-frame-wrap"><div class="mkt-frame mkt-frame-empty"></div></div>');
			return;
		}
		$w.html('<div class="mkt-frame-wrap"><div class="mkt-meta"><div class="text-muted">' + esc(p.to ? __('To {0}', [p.to]) : '')
			+ '</div><div class="mkt-subject">' + esc(p.subject || '') + '</div></div><iframe class="mkt-frame" sandbox="allow-same-origin" title="' + esc(__('Preview')) + '"></iframe></div>');
		var $f = $w.find('iframe');
		$f.on('load', function () {
			var d = $f[0].contentDocument;
			if (d && d.documentElement) $f.css('height', Math.max(400, d.documentElement.scrollHeight + 8) + 'px');
		});
		$f.attr('srcdoc', p.html);
	}

	// The email as it stands, without a confirmation bar: drawn when the draft opens.
	function quietPreview(frm) {
		var seq = frm.mkt_preview_seq = (frm.mkt_preview_seq || 0) + 1;
		var draw = function (p) { if (seq === frm.mkt_preview_seq) drawPreview(frm, p); };
		if (!frm.doc.template) {
			drawPreview(frm, null);
			return;
		}
		if (frm.is_new() || !(Number(frm.doc.all_subscribed) || tags(frm.doc.include_tags).length)) {
			// No audience yet: the template with this campaign's values, for a sample contact.
			frappe.call({ method: API + 'template_preview', args: { template: frm.doc.template, sample: frm.doc.variables || null },
				error: function () { draw(null); } })
				.then(function (r) { if (r && r.message && r.message.html) draw({ subject: r.message.subject, html: r.message.html }); });
			return;
		}
		frappe.call({ method: API + 'campaign_preview', type: 'GET', args: { campaign: frm.doc.name }, async: true,
			error: function () { draw(null); } })
			.then(function (r) { if (r && r.message) draw(r.message); });
	}

	function sendTest(frm) {
		var go = function () {
			frappe.call({ method: API + 'campaign_test', args: { campaign: frm.doc.name }, freeze: true }).then(function (r) {
				var out = r.message || {};
				if (out.queued) frappe.show_alert({ message: __('Test sent to {0}', [esc(out.email)]), indicator: 'green' });
				else frappe.msgprint(['Unsubscribed', 'Bounced', 'Complained'].indexOf(out.status) !== -1
					? __('No test was sent: {0} is {1}.', [esc(out.email), esc(__(out.status))])
					: __('No test was sent: the mail queue holds an unsubscribe for {0} (Email Unsubscribe).', [esc(out.email)]));
			});
		};
		if (frm.is_dirty() || frm.is_new()) frm.save().then(go);
		else go();
	}

	// ── after it was confirmed ─────────────────────────────────────────────────────────────────────────

	function tile(n, label, extra, red) {
		return '<div class="mkt-tile"><div class="mkt-tile-n' + (red ? ' text-danger' : '') + '">' + esc(num(n))
			+ (extra ? ' <span class="mkt-tile-x">' + esc(extra) + '</span>' : '') + '</div><div class="mkt-tile-l">' + esc(label) + '</div></div>';
	}

	function pct(part, whole) {
		return whole ? Math.round((100 * part) / whole) + '%' : '';
	}

	function footer(frm) {
		var doc = frm.doc;
		var span = '';
		if (doc.started_at) {
			span = moment(doc.started_at).format('MMM D, h:mm A');
			if (doc.finished_at) span += ' – ' + moment(doc.finished_at).format(
				moment(doc.finished_at).isSame(doc.started_at, 'day') ? 'h:mm A' : 'MMM D, h:mm A');
		}
		return '<div class="mkt-foot"><span>' + esc(__('Template')) + ' <a href="/app/marketing-template/' + encodeURIComponent(doc.template)
			+ '">' + esc(doc.template) + '</a></span><span>' + esc(__('Audience')) + ' ' + esc(audienceText(doc)) + '</span>'
			+ (span ? '<span>' + esc(span) + '</span>' : '') + '</div>';
	}

	function drawProgress(frm, stats, cancelled) {
		var doc = frm.doc;
		var s = stats || {};
		var left = doc.status === 'Cancelled' ? (cancelled || 0) : (s.remaining || 0);
		var total = (s.sent || 0) + (s.skipped || 0) + left;
		var done = total ? Math.round((100 * ((s.sent || 0) + (s.skipped || 0))) / total) : 0;
		var right = doc.status === 'Sending'
			? __('Started {0}', [doc.started_at ? moment(doc.started_at).format('h:mm A') : ''])
			: doc.status === 'Paused' ? __('{0} not sent', [num(left)]) : __('{0} cancelled', [num(left)]);
		var error = doc.status === 'Cancelled' ? '' : errorLine(doc);
		frm.get_field('results_html').$wrapper.html('<div class="mkt-run">'
			+ '<div class="mkt-run-head"><div><span class="mkt-big">' + esc(num(s.sent)) + '</span> ' + esc(__('of {0} sent', [num(total)]))
			+ '</div><div class="text-muted">' + esc(right) + '</div></div>'
			+ '<div class="mkt-progress' + (doc.status === 'Sending' ? '' : ' mkt-held') + '" role="progressbar" aria-valuenow="' + done
			+ '" aria-valuemin="0" aria-valuemax="100"><span style="width:' + done + '%"></span></div>' + error
			+ '<div class="mkt-tiles mkt-tiles-4">' + tile(s.opened, __('Opened')) + tile(s.clicked, __('Clicked'))
			+ tile(s.skipped, __('Skipped')) + tile(s.failed, __('Failed'), '', s.failed > 0) + '</div>' + footer(frm) + '</div>');
	}

	function drawSent(frm, s, resend) {
		var reasons = Object.keys(s.skip_reasons || {}).map(function (r) {
			return '<tr><td>' + esc(__(SKIP_TEXT[r] || frappe.unscrub(r))) + '</td><td>' + esc(num(s.skip_reasons[r])) + '</td></tr>';
		}).join('');
		frm.get_field('results_html').$wrapper.html('<div class="mkt-run">'
			+ '<div class="mkt-tiles mkt-tiles-4">'
			+ tile(s.sent, __('Sent'), s.delivered ? __('{0} delivered', [pct(s.delivered, s.sent)]) : '')
			+ tile(s.opened, __('Opened'), pct(s.opened, s.sent)) + tile(s.clicked, __('Clicked'), pct(s.clicked, s.sent))
			+ tile(s.orders, __('Orders'), s.orders ? format_currency(s.revenue || 0) : '')
			+ tile(s.unsubscribed, __('Unsubscribed')) + tile(s.bounced, __('Bounced')) + tile(s.complained, __('Complained'))
			+ tile(s.failed, __('Failed'), '', s.failed > 0) + '</div>'
			+ (reasons ? '<div class="mkt-skipped"><div class="mkt-h">' + esc(__('Skipped')) + '</div><table class="table table-sm"><thead><tr><th>'
				+ esc(__('Reason')) + '</th><th>' + esc(__('People')) + '</th></tr></thead><tbody>' + reasons + '</tbody></table></div>' : '')
			+ (resend ? '<div class="mkt-resend">' + esc(__('Resend')) + ' <a href="/app/marketing-campaign/' + encodeURIComponent(resend)
				+ '">' + esc(resend) + '</a></div>' : '')
			+ footer(frm) + '</div>');
	}

	function draftResend(frm) {
		var doc = frm.doc;
		frappe.call({
			method: API + 'campaign_save', freeze: true,
			args: { title: __('{0} (resend)', [doc.title || doc.name]), template: doc.template, variables: doc.variables || '',
				all_subscribed: doc.all_subscribed, include_tags: doc.include_tags || '', exclude_tags: doc.exclude_tags || '',
				not_opened: doc.name },
		}).then(function (r) {
			if (r && r.message) frappe.set_route('Form', 'Marketing Campaign', r.message.campaign);
		});
	}

	function poll(frm) {
		clearTimeout(frm.mkt_poll);
		if (frm.doc.status !== 'Sending') return;
		frm.mkt_poll = setTimeout(function () {
			if (!frm.doc || frappe.get_route_str() !== 'Form/Marketing Campaign/' + frm.doc.name) return;
			frappe.call({ method: API + 'campaign_get', type: 'GET', args: { campaign: frm.doc.name } }).then(function (r) {
				var got = r.message || {};
				if (got.status !== frm.doc.status) frm.reload_doc();
				else {
					frm.doc.last_error = got.last_error;
					drawProgress(frm, got.stats);
					poll(frm);
				}
			});
		}, POLL);
	}

	function drawRun(frm) {
		var doc = frm.doc;
		var $r = frm.get_field('results_html').$wrapper.empty();
		if (doc.status === 'Draft' || frm.is_new()) return;
		if (doc.status === 'Scheduled') {
			$r.html('<div class="mkt-run"><div class="mkt-big-line">' + esc(__('Sends {0}', [sendTime(doc.scheduled_at) + ' ' + zone()]))
				+ '</div>' + errorLine(doc) + footer(frm) + '</div>');
			return;
		}
		frappe.call({ method: API + 'campaign_get', type: 'GET', args: { campaign: doc.name } }).then(function (r) {
			var stats = (r.message && r.message.stats) || {};
			frm.mkt_stats = stats;
			if (doc.status === 'Sent') {
				frappe.db.get_list('Marketing Campaign', { filters: { not_opened: doc.name }, pluck: 'name', limit: 1 }).then(function (rows) {
					frm.mkt_resend = rows[0] || null;
					drawSent(frm, stats, frm.mkt_resend);
					drawButtons(frm);
				});
			} else if (doc.status === 'Cancelled') {
				if (!doc.started_at) { $r.html(footer(frm)); return; }
				drawProgress(frm, stats, doc.cancelled_remaining || 0);   // counted when it was cancelled
			} else {
				drawProgress(frm, stats);
				drawButtons(frm);
				poll(frm);
			}
		});
	}

	function call(frm, method, done) {
		return frappe.call({ method: API + method, args: { campaign: frm.doc.name }, freeze: true }).then(function (r) {
			if (r && r.message && done) frappe.show_alert({ message: done, indicator: 'green' });
			frm.reload_doc();
		});
	}

	// ── buttons ────────────────────────────────────────────────────────────────────────────────────────

	function drawButtons(frm) {
		var doc = frm.doc;
		var manager = hasAny(MANAGER_ROLES);
		var staff = hasAny(MARKETING_ROLES);
		frm.clear_custom_buttons();
		frm.remove_custom_button(__('Review & send'));
		if (frm.is_new()) return;
		if (doc.status === 'Draft') {
			if (staff) frm.add_custom_button(__('Send test to me'), function () { sendTest(frm); });
			if (!frm.mkt_preview) {
				frm.add_custom_button(__('Review & send'), function () { preview(frm); }, null, 'primary');
			}
		} else if (doc.status === 'Scheduled' && manager) {
			frm.add_custom_button(__('Back to draft'), function () { call(frm, 'campaign_back_to_draft', __('Back to draft')); });
			frm.add_custom_button(__('Cancel campaign'), function () {
				frappe.confirm(__('Cancel {0}? It will not be sent, and it cannot be brought back.', [esc(doc.title || doc.name)]),
					function () { call(frm, 'campaign_cancel', __('Cancelled')); }, null, __('Cancel campaign'), __('Keep it'));
			});
		} else if (doc.status === 'Sending' && staff) {
			frm.add_custom_button(__('Pause'), function () { call(frm, 'campaign_pause', __('Paused')); });
		} else if (doc.status === 'Paused' && manager) {
			var left = (frm.mkt_stats && frm.mkt_stats.remaining) || 0;
			frm.add_custom_button(__('Cancel the rest'), function () {
				frappe.confirm(__('Cancel the {0} not sent? This cannot be undone.', [num(left)]),
					function () { call(frm, 'campaign_cancel', __('Cancelled')); }, null, __('Cancel {0}', [num(left)]), __('Keep paused'));
			});
			frm.add_custom_button(__('Resume'), function () { call(frm, 'campaign_resume', __('Sending')); });
		} else if (doc.status === 'Sent' && staff && !frm.mkt_resend && frm.mkt_stats) {
			// Offered only where opens were recorded: without that, "did not open" is not known.
			var unopened = Math.max((frm.mkt_stats.sent || 0) - (frm.mkt_stats.opened || 0), 0);
			if (unopened && (Number(doc.opens_tracked) || frm.mkt_stats.opened)) {
				frm.add_custom_button(__('Draft a resend to {0} who did not open', [num(unopened)]), function () { draftResend(frm); });
			}
		}
	}

	function style() {
		if (document.getElementById('mkt-campaign-style')) return;
		$('<style id="mkt-campaign-style">'
			+ '.form-message:has(.mkt-bar){background:transparent;border:0;padding:12px 30px 0}'
			// The bar keeps the edges of the fields below it: Desk centres a form's sections at --page-max-width
			// (unless the user chose full width), 15px of which on each side is the column's own padding.
			+ '.mkt-bar{margin:0 auto}body:not(.full-width) .mkt-bar{max-width:calc(var(--page-max-width) - 30px)}'
			+ '.mkt-bar{border:1px solid var(--text-color);border-radius:var(--border-radius-md);padding:12px 16px;width:100%;background:var(--card-bg);color:var(--text-color)}'
			+ '.mkt-bar-warn{border-color:var(--orange-500);background:var(--bg-orange);color:var(--text-on-orange)}'
			+ '.mkt-bar-line{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 24px}'
			+ '.mkt-count{font-size:var(--text-xl);font-weight:600}'
			+ '.mkt-flight{color:var(--text-on-orange);margin-top:6px}'
			+ '.mkt-bar-actions{display:flex;gap:8px;margin-top:10px}'
			+ '.mkt-box{border:1px solid var(--border-color);border-radius:var(--border-radius-md);padding:8px 14px 12px;margin-bottom:16px}'
			+ '.mkt-box legend{width:auto;font-size:var(--text-sm);color:var(--text-muted);padding:0 6px;margin:0;border:0}'
			+ '.mkt-radio{display:inline-flex;align-items:center;gap:6px;margin:6px 18px 6px 0;font-weight:normal}'
			+ '.mkt-radio-row{display:grid;grid-template-columns:1fr 1fr;align-items:center;gap:12px}'
			+ '.mkt-radio-row .frappe-control,.mkt-radio-row .form-group{margin-bottom:0}.mkt-radio-row .mkt-radio{margin:0}'
			+ '.mkt-two{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:16px}'
			+ '.mkt-box{position:relative}.mkt-recipients{position:absolute;top:10px;right:14px;color:var(--text-muted)}'
			+ '.mkt-recipients .mkt-count{color:var(--text-color);font-size:var(--text-lg)}'
			+ '.mkt-zone{margin-left:8px}'
			+ '.mkt-meta{background:var(--card-bg);border-radius:var(--border-radius-md);padding:10px 14px;margin-bottom:10px}'
			+ '.mkt-subject{font-weight:600;color:var(--text-color)}'
			+ '.mkt-frame-wrap{background:var(--subtle-fg);border-radius:var(--border-radius-md);padding:12px;margin-bottom:16px}'
			+ '.mkt-frame{display:block;width:100%;border:0;background:#fff;min-height:400px}.mkt-frame-empty{min-height:560px}'   // ui-text: ok, an email is white paper in dark mode too
			+ '.mkt-content{display:grid;grid-template-columns:1fr 1fr;gap:0 12px}.mkt-from{margin-bottom:16px}'
			+ '.mkt-run{max-width:960px;margin-bottom:16px;container-type:inline-size}'
			+ '.mkt-run-head{display:flex;justify-content:space-between;align-items:baseline}'
			+ '.mkt-big{font-size:var(--text-3xl);font-weight:600}.mkt-big-line{font-size:var(--text-lg);font-weight:600;margin-bottom:8px}'
			+ '.mkt-progress{height:8px;border-radius:4px;background:var(--control-bg);overflow:hidden;margin:6px 0 16px}'
			+ '.mkt-progress span{display:block;height:100%;background:var(--text-color)}.mkt-progress.mkt-held span{background:var(--text-muted)}'
			+ '.mkt-error{margin:-8px 0 12px}.mkt-box .mkt-error{margin:0}'
			+ '.mkt-tiles{display:grid;gap:12px;margin-bottom:16px}.mkt-tiles-4{grid-template-columns:repeat(4,minmax(0,1fr))}'
			+ '@container (max-width:560px){.mkt-tiles-4{grid-template-columns:repeat(2,minmax(0,1fr))}}'
			+ '.mkt-tile{border:1px solid var(--border-color);border-radius:var(--border-radius-md);padding:12px 14px}'
			+ '.mkt-tile-n{font-size:var(--text-2xl);font-weight:600}.mkt-tile-x{font-size:var(--text-sm);color:var(--text-muted);font-weight:normal}'
			+ '.mkt-tile-l{color:var(--text-muted)}'
			+ '.mkt-h{font-weight:600;margin-bottom:6px}.mkt-skipped{max-width:480px}'
			+ '.mkt-foot{display:flex;flex-wrap:wrap;gap:4px 24px;color:var(--text-muted);margin-top:8px}'
			+ '.mkt-foot a{text-decoration:underline;color:var(--text-color)}'
			+ '.mkt-resend{margin-bottom:8px}.mkt-resend a{text-decoration:underline}'
			// In a narrow column (a small window with both sidebars open) the pairs stack instead of squeezing.
			+ 'body[data-route^="Form/Marketing Campaign"] .frappe-control[data-fieldname="content_html"],'
			+ 'body[data-route^="Form/Marketing Campaign"] .frappe-control[data-fieldname="audience_html"]{container-type:inline-size}'
			+ '@container (max-width:340px){.mkt-content,.mkt-two,.mkt-radio-row{grid-template-columns:1fr}}'
			+ '</style>').appendTo(document.head);
	}

	var CONTENT_FIELDS = ['template', 'variables', 'all_subscribed', 'include_tags', 'exclude_tags', 'not_opened', 'scheduled_at', 'utm_campaign'];
	var events = {
		setup: function (frm) {
			style();
			// The name's change fires after a pause in typing: wait until the field is left (and its value is set).
			$(frm.wrapper).on('blur', '[data-fieldname="title"] input', function () { setTimeout(function () { saveNew(frm); }, 600); });
			// Any change takes the confirmation bar away: it stands for the campaign as it was previewed.
			$(frm.wrapper).on('dirty', function () { clearBar(frm); });
		},
		onload: function (frm) {
			frappe.call({ method: 'ffl_core.api.marketing.tag_counts', type: 'GET' }).then(function (r) {
				frm.mkt_tags = r.message || [];
				if (frm.doc.status === 'Draft') drawAudience(frm);   // again, with the tags to choose from
			});
		},
		refresh: function (frm) {
			var draft = frm.doc.status === 'Draft' || frm.is_new();
			frm.mkt_preview = null;
			frm.dashboard.clear_headline();
			clearTimeout(frm.mkt_poll);
			frm.toggle_display(['content_html', 'audience_html', 'when_html', 'preview_html'], draft);
			frm.toggle_display('section_content', draft && !frm.is_new());   // nothing to set there before it is saved
			frm.toggle_display('section_results', !draft);
			// Content that is checked as it is sent (a new-arrivals campaign) is not written here, and goes out now.
			frm.toggle_display(['variables'], !frm.doc.content);
			frm.toggle_display(['when_html'], draft && !frm.doc.content);
			frm.set_df_property('template', 'read_only', frm.doc.content ? 1 : 0);
			if (!draft) {
				frm.disable_form();
				frm.toggle_display('scheduled_at', false);
			}
			drawButtons(frm);
			drawContent(frm);
			if (!(draft && !frm.is_new() && audienceShown(frm))) drawAudience(frm);   // after_save counts again
			drawWhen(frm);
			drawRun(frm);
			if (draft) quietPreview(frm);
		},
		after_save: function (frm) {
			drawRecipients(frm);
			if (!frm.mkt_preview) quietPreview(frm);
		},
		template: function (frm) {
			frm.mkt_sample = null;
			if (frm.doc.status === 'Draft' && frm.doc.template) {
				frm.set_value('variables', '').then(function () { return drawContent(frm); }).then(function () {
					if (frm.is_new() && !frm.doc.title) quietPreview(frm);   // the email at once; with a name, the save draws it
					saveNew(frm);
				});
			}
		},
	};
	CONTENT_FIELDS.forEach(function (field) {
		var own = events[field];
		events[field] = function (frm) {
			clearBar(frm);
			if (own) own(frm);
		};
	});
	frappe.ui.form.on('Marketing Campaign', events);
})();
