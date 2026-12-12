// Marketing Template: the email as it would arrive, under the source, redrawn as the source changes
// (ffl_core.api.marketing_campaigns.template_preview renders unsaved text and lists what is wrong instead
// of refusing) at the width it is read at, Desktop or Phone; the names a template can use; and Send test to me for a manager.
(function () {
	'use strict';

	var API = 'ffl_core.api.marketing_campaigns.';
	var MANAGER_ROLES = ['Sales Manager', 'System Manager'];
	var ALWAYS = ['contact.first_name', 'contact.last_name', 'contact.email', 'brand.name', 'track(url)'];
	var PHONE = 390;   // a common phone's width in CSS pixels
	var DESKTOP = 640;   // the email shell's 600px column and its 16px side padding
	var WAIT = 500;   // ms of quiet typing before the preview is drawn again
	var esc = function (value) { return frappe.utils.escape_html(String(value == null ? '' : value)); };

	function isManager() {
		return MANAGER_ROLES.some(function (role) { return frappe.user.has_role(role); });
	}

	function sample(frm) {
		try {
			var value = frm.doc.sample ? JSON.parse(frm.doc.sample) : {};
			return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
		} catch (e) {
			return null;
		}
	}

	function drawVariables(frm) {
		var names = ALWAYS.concat(Object.keys(sample(frm) || {}));
		frm.get_field('variables_list').$wrapper.html('<div class="mkt-label">' + esc(__('Variables')) + '</div><div class="mkt-chips">'
			+ names.map(function (n) { return '<code class="mkt-chip">' + esc(n) + '</code>'; }).join('') + '</div>');
	}

	function drawChecks(frm, problems) {
		var $w = frm.get_field('checks').$wrapper;
		if (problems === null) { $w.empty(); return; }
		if (problems.length) {
			$w.html('<ul class="mkt-problems" role="alert">' + problems.map(function (p) {
				return '<li>' + esc(p) + '</li>';
			}).join('') + '</ul>');
			return;
		}
		var links = ((frm.doc.body || '').match(/track\s*\(/g) || []).length;
		$w.html('<div class="mkt-checks">' + [__('Renders'), __('{0} links tracked', [links]), __('Email-safe layout')]
			.map(function (t) { return '<span class="indicator green">' + esc(t) + '</span>'; }).join('') + '</div>');
	}

	function drawFrame(frm) {
		var $w = frm.get_field('preview').$wrapper;
		if (!$w.find('.mkt-frame').length) {
			$w.html('<div class="control-label">' + esc(__('Preview')) + '</div>'
				+ '<div class="mkt-frame-wrap"><iframe class="mkt-frame" title="' + esc(__('Preview')) + '"'
				+ ' sandbox="allow-same-origin"></iframe></div>'
				+ '<div class="mkt-preview-foot"><div class="btn-group btn-group-sm" role="group">'
				+ '<button type="button" class="btn btn-default mkt-width" data-width="' + DESKTOP + '">' + esc(__('Desktop')) + '</button>'
				+ '<button type="button" class="btn btn-default mkt-width" data-width="' + PHONE + '">' + esc(__('Phone')) + '</button>'
				+ '</div></div>');
			$w.on('click', '.mkt-width', function () {
				frm.mkt_width = $(this).attr('data-width');
				setWidth(frm);
			});
		}
		setWidth(frm);
		return $w.find('.mkt-frame');
	}

	function setWidth(frm) {
		var $w = frm.get_field('preview').$wrapper;
		var width = frm.mkt_width || String(DESKTOP);
		$w.find('.mkt-width').each(function () {
			var on = $(this).attr('data-width') === width;
			$(this).toggleClass('btn-primary', on).toggleClass('btn-default', !on).attr('aria-pressed', on ? 'true' : 'false');
		});
		var $frame = $w.find('.mkt-frame').css('width', width + 'px');
		if ($frame.length) fitFrame($frame);   // taller at a narrower width: no scrollbar eating into it
	}

	function fitFrame($frame) {
		var doc = $frame[0].contentDocument;
		if (!doc || !doc.body) return;
		$frame.css('height', '400px');   // measured from the floor, or a wider width could never shrink it
		$frame.css('height', Math.max(400, doc.documentElement.scrollHeight + 8) + 'px');
	}

	function preview(frm) {
		var values = sample(frm);
		var args = { subject: frm.doc.subject || '', preheader: frm.doc.preheader || '', body: frm.doc.body || '' };
		if (!frm.is_new()) args.template = frm.doc.name;
		if (values) args.sample = JSON.stringify(values);
		var asked = JSON.stringify(args);
		frm.mkt_asked = asked;
		frappe.call({ method: API + 'template_preview', args: args }).then(function (r) {
			if (frm.mkt_asked !== asked) return;   // the source changed again meanwhile
			var out = r.message || {};
			var problems = (out.problems || []).slice();
			if (!values) problems.unshift(__('Sample values must be a JSON object.'));
			frm.mkt_problems = problems;
			drawChecks(frm, problems);
			var $frame = drawFrame(frm);
			$frame.off('load').on('load', function () { fitFrame($frame); });
			$frame.attr('srcdoc', out.html || '');
			drawButtons(frm);
		});
	}

	function later(frm) {
		clearTimeout(frm.mkt_timer);
		frm.mkt_timer = setTimeout(function () { preview(frm); }, WAIT);
		drawVariables(frm);
	}

	function sendTest(frm) {
		var go = function () {
			frappe.call({ method: API + 'template_test', args: { template: frm.doc.name }, freeze: true }).then(function (r) {
				var out = r.message || {};
				if (out.queued) {
					frappe.show_alert({ message: __('Test sent to {0}', [esc(out.email)]), indicator: 'green' });
				} else {
					frappe.msgprint(['Unsubscribed', 'Bounced', 'Complained'].indexOf(out.status) !== -1
					? __('No test was sent: {0} is {1}.', [esc(out.email), esc(__(out.status))])
					: __('No test was sent: the mail queue holds an unsubscribe for {0} (Email Unsubscribe).', [esc(out.email)]));
				}
			});
		};
		// What is on the screen is what goes: an unsaved change is saved first.
		if (frm.is_dirty() || frm.is_new()) frm.save().then(go);
		else go();
	}

	function drawButtons(frm) {
		frm.remove_custom_button(__('Send test to me'));
		if (!isManager()) return;
		var $b = frm.add_custom_button(__('Send test to me'), function () { sendTest(frm); });
		$b.prop('disabled', !!(frm.mkt_problems && frm.mkt_problems.length));
	}

	function style() {
		if (document.getElementById('mkt-template-style')) return;
		$('<style id="mkt-template-style">'
			+ '.mkt-label{color:var(--text-muted);font-size:var(--text-sm);margin-bottom:4px}'
			+ '.mkt-chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:16px}'
			+ '.mkt-chip{background:var(--subtle-fg);border-radius:999px;padding:2px 8px;font-size:var(--text-sm);color:var(--text-color)}'
			+ '.mkt-checks{display:flex;flex-wrap:wrap;gap:16px;margin:4px 0 12px}'
			+ '.mkt-problems{color:var(--text-on-red);margin:4px 0 12px;padding-left:18px}'
			+ '.mkt-frame-wrap{background:var(--subtle-fg);border-radius:var(--border-radius-md);padding:12px;overflow:auto;margin-bottom:8px}'
			+ '.mkt-preview-foot{display:flex;justify-content:flex-end;margin-bottom:16px}'
			+ '.mkt-frame{display:block;margin:0 auto;border:0;background:#fff;min-height:400px}'
			+ '</style>').appendTo(document.head);
	}

	frappe.ui.form.on('Marketing Template', {
		setup: function () { style(); },
		refresh: function (frm) {
			drawVariables(frm);
			drawButtons(frm);
			preview(frm);
		},
		subject: later,
		preheader: later,
		body: later,
		sample: later,
	});
})();
