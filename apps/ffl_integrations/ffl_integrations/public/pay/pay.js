/* /pay — a customer pays an invoice from a payment link (www/pay.html, payments/pay_link.py).
 * The token rides in the URL fragment and, for the trip to the card processor's page and back
 * to /pay, in sessionStorage. */
(function () {
	'use strict';
	var KEY = 'ffl_pay_link';
	var $ = function (s) { return document.querySelector(s); };
	var $$ = function (s) { return document.querySelectorAll(s); };
	var csrf = ($('meta[name="ffl-csrf"]') || {}).content || '';

	function show(name) {
		$$('[data-screen]').forEach(function (el) { el.hidden = el.getAttribute('data-screen') !== name; });
	}

	function fill(sel, text) {
		$$(sel).forEach(function (el) { el.textContent = text || ''; });
	}

	function message(body, status) {
		try {
			var msgs = JSON.parse(body._server_messages || '[]');
			if (msgs.length) return JSON.parse(msgs[0]).message;
		} catch (e) { /* fall through */ }
		return status === 429 ? 'Too many tries. Wait a few minutes and try again.'
			: 'Something went wrong. Try again, or contact the store.';
	}

	function call(method, token) {
		return fetch('/api/method/ffl_integrations.payments.pay_link.' + method, {
			method: 'POST', credentials: 'same-origin',
			headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-Frappe-CSRF-Token': csrf },
			body: JSON.stringify({ token: token }),
		}).then(function (r) {
			return r.json().catch(function () { return {}; }).then(function (body) {
				if (!r.ok) throw new Error(message(body, r.status));
				return body.message;
			});
		}, function () { throw new Error('No connection. Try again.'); });
	}

	var STATES = {
		expired: 'This payment link has expired. Contact the store for a new one.',
		void: 'This invoice can no longer be paid online. Contact the store.',
	};

	var CHARGES = {
		declined: 'The card was not approved. Try again or use another card.',
		processing: 'Your payment is being confirmed. Refresh this page in a minute.',
	};

	function problem(text) {
		var p = $('[data-problem]');
		p.textContent = text || '';
		p.hidden = !text;
	}

	function paint(data) {
		fill('[data-store]', data.store_name);
		fill('[data-invoice]', data.invoice);
		fill('[data-amount]', data.amount);
		if (data.state === 'paid') return show('paid');
		if (STATES[data.state]) { fill('[data-error]', STATES[data.state]); return show('error'); }
		$('[data-pay]').textContent = 'Pay ' + data.amount;
		problem(CHARGES[data.charge]);
		show('pay');
	}

	function stored() {
		try { return sessionStorage.getItem(KEY); } catch (e) { return null; }
	}

	var hash = (location.hash.match(/[#&]t=([A-Za-z0-9_-]+)/) || [])[1];
	if (hash) {
		try { sessionStorage.setItem(KEY, hash); } catch (e) { /* private mode: the fragment still works */ }
	}
	var token = hash || stored();
	if (!token) {
		fill('[data-error]', 'Open the link from your email again.');
		show('error');
		return;
	}
	// Back from the card processor's page (which drops the fragment): put the link back.
	if (!hash) history.replaceState(null, '', location.pathname + '#t=' + token);

	var button = $('[data-pay]');
	button.addEventListener('click', function () {
		button.disabled = true;
		problem('');
		call('start', token).then(function (out) {
			if (out.url) { location.assign(out.url); return; }
			return call('load', token).then(paint);
		}).catch(function (err) {
			problem(err.message);
		}).then(function () { button.disabled = false; });
	});

	call('load', token).then(paint).catch(function (err) {
		fill('[data-error]', err.message);
		show('error');
	});
})();
