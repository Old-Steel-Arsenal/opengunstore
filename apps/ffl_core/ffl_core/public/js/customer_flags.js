// Counter customer panel: what the clerk must know the moment a customer is picked.
//
// One shared module for the places a counter screen picks a customer — the POS
// register, Create Order, the trade-in dialog and Receive Goods' seller (its
// transfer owner only gets warn(): the gun arrives either way):
//   ffl.customerFlags.check(customer, {key}) → Promise<boolean>
// reads ffl_core.customer_flags.get_customer_flags and
//   • Banned (no open manager override): a red box; the clerk cannot go on. A
//     manager (Sales Manager) can "Override ban" with a reason — the server opens
//     a 30-minute window (override_customer_ban) — and the answer becomes true.
//     The server refuses the sale on its own too (refuse_banned_customer).
//   • Active alerts: shown once per `key` (default: the ticket and customer on the register, else the customer).
//   • Everything else (status, the member badge, family, tags, IDs about to expire, agreements
//     shown on the panel): a one-line strip — ffl.customerFlags.strip(flags) —
//     the register shows under the customer's name. An agreement still to sign
//     is a clickable chip that opens ffl.agreements.request (agreement_actions.js).
// The POS wiring is here too: the POS Invoice `customer` event (both the register
// and the Desk form), the ItemCart customer section (strip + Agreements button + "Scan ID" lookup
// and, in the opened contact panel, the date of birth and ID numbers read-only — both
// only while FFL Settings → Store Customer ID Numbers is on), wrapped on
// ERPNext's prototype via ffl.installClassHook — never edited.
// New Customer dialog: confirmNotDuplicate(values) — customer_quick_entry.js asks
// it before saving.
//
// The pure half (summarize / stripHtml / dupLabel / maskId / idRows) is Node-tested.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.customerFlags = Object.assign(root.ffl.customerFlags || {}, api); }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	// Stand-in for frappe's __ outside the browser: fills {0}, {1}…
	function id(s, args) {
		return String(s).replace(/\{(\d+)\}/g, function (m, i) { return args && args[i] != null ? args[i] : m; });
	}
	function escText(s) {
		return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
			return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
		});
	}

	// flags (get_customer_flags) → {blocked, alerts: [message], chips: [{label, tone, request?}]}.
	// tone: red | orange | yellow | green | blue | gray. request: {customer, template} —
	// the chip asks for that agreement when clicked.
	function summarize(flags, L) {
		L = L || id;
		var f = flags || {};
		var chips = [];
		if (f.status === 'Banned') {
			chips.push(f.banned
				? { label: L('Banned'), tone: 'red' }
				: { label: L('Banned, override until {0}', [String(f.override_until || '').slice(11, 16)]), tone: 'red' });
		}
		// The member badge (membership_benefits.membership_badge): one chip per membership, with its end and uses.
		var held = (f.membership && f.membership.memberships || []).filter(function (m) { return m.text; });
		if (held.length) held.forEach(function (m) { chips.push({ label: m.text, tone: 'green', wrap: true }); });
		else if (f.membership && f.membership.text) chips.push({ label: f.membership.text, tone: 'green', wrap: true });
		(f.ids || []).forEach(function (d) {
			chips.push(d.expired
				? { label: L('{0} expired {1}', [L(d.id_type), d.expiry_date]), tone: 'orange' }
				: { label: L('{0} expires {1}', [L(d.id_type), d.expiry_date]), tone: 'yellow' });
		});
		(f.agreements || []).forEach(function (a) {
			var ask = { customer: f.name, template: a.template };
			// Optional: nothing waits for it, so it reads neutral, never "needed".
			if (a.requirement === 'Optional' && (a.state === 'missing' || a.state === 'expired')) {
				chips.push({ label: L('{0} not signed', [a.template]), tone: 'gray', request: ask });
			}
			else if (a.state === 'missing') chips.push({ label: L('{0} needed', [a.template]), tone: 'orange', request: ask });
			else if (a.state === 'expired') {
				chips.push({ label: a.expires_on ? L('{0} expired {1}', [a.template, a.expires_on]) : L('{0} expired', [a.template]),
					tone: 'orange', request: ask });
			}
			else if (a.state === 'pending') chips.push({ label: L('{0} sent, not signed', [a.template]), tone: 'yellow', request: ask });
			else if (a.state === 'expiring') chips.push({ label: L('{0} expires {1}', [a.template, a.expires_on]), tone: 'yellow' });
			else if (a.state === 'signed') chips.push({ label: L('{0} signed', [a.template]), tone: 'green' });
		});
		var fam = f.family || {};
		if (fam.primary) {
			chips.push({ label: L('Family of {0}', [fam.primary.customer_name || fam.primary.name]), tone: 'blue' });
		} else if (fam.members) {
			chips.push({ label: fam.members === 1 ? L('1 family member') : L('{0} family members', [fam.members]), tone: 'blue' });
		}
		(f.tags || []).forEach(function (t) { chips.push({ label: t, tone: 'gray' }); });
		return {
			blocked: !!f.banned,
			alerts: (f.alerts || []).map(function (a) { return a.message; }).filter(Boolean),
			chips: chips,
		};
	}

	var TONES = { red: 'red', orange: 'orange', yellow: 'yellow', green: 'green', blue: 'blue', gray: 'gray' };

	// One line of Frappe indicator pills; '' when there is nothing to say.
	function stripHtml(flags, L) {
		var s = summarize(flags, L);
		if (!s.chips.length && !s.alerts.length) return '';
		var pills = s.chips.map(function (c) {
			var ask = c.request ? ' role="button" data-ffl-agreement-customer="' + escText(c.request.customer)
				+ '" data-ffl-agreement-template="' + escText(c.request.template) + '"' : '';
			return '<span class="indicator-pill ' + (TONES[c.tone] || 'gray') + '"' + ask
				+ ' style="margin:2px 4px 0 0' + (c.wrap ? '; height:auto; min-height:20px; white-space:normal' : '')
				+ (ask ? '; cursor:pointer' : '') + '">'
				+ escText(c.label) + '</span>';
		});
		if (s.alerts.length) {
			pills.push('<span class="indicator-pill red" style="margin:2px 4px 0 0" title="'
				+ escText(s.alerts.join('\n')) + '">' + escText(s.alerts.length === 1 ? (L || id)('1 alert') : (L || id)('{0} alerts', [s.alerts.length])) + '</span>');
		}
		return '<div class="ffl-customer-flags" style="display:flex; flex-wrap:wrap; padding:4px 0">' + pills.join('') + '</div>';
	}

	// "email, phone" for a duplicate-candidate row.
	function dupLabel(row, L) {
		L = L || id;
		var names = { email: L('email'), phone: L('phone'), id_number: L('ID number') };
		return (row.matched || []).map(function (m) { return names[m] || m; }).join(', ');
	}

	// Last four characters only: a message box never shows an ID number whole.
	function maskId(v) {
		var s = String(v || '');
		return s.length > 4 ? '••' + s.slice(-4) : s;
	}

	// Customer doc → [{label, value, fieldtype}] for the register's contact panel:
	// the date of birth, then every ID document that holds a number.
	function idRows(doc, L) {
		L = L || id;
		var d = doc || {}, rows = [];
		if (d.date_of_birth) rows.push({ label: L('Date of Birth'), value: d.date_of_birth, fieldtype: 'Date' });
		(d.customer_ids || []).forEach(function (r) {
			var number = String(r.id_number || '').trim();
			if (number) rows.push({ label: L(r.id_type || 'ID'), value: number, fieldtype: 'Data' });
		});
		return rows;
	}

	return { summarize: summarize, stripHtml: stripHtml, dupLabel: dupLabel, maskId: maskId, idRows: idRows,
		escText: escText };
});

// Browser wiring.
(function fflCustomerFlagsWire() {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	var api = ffl.customerFlags;
	var METHOD = 'ffl_core.customer_flags.';
	var cache = {};       // customer → last flags (the POS strip reads it)
	var fetchedAt = {};   // customer → when its flags were read (ms)
	var CACHE_MS = 60000; // a resumed draft re-reads flags older than this
	var inflight = {};    // customer → pending check (a link fires change more than once)
	var alerted = {};     // key → true once its alerts were shown

	function fetchFlags(customer) {
		return frappe.call({ method: METHOD + 'get_customer_flags', args: { customer: customer } })
			.then(function (r) { cache[customer] = r.message; fetchedAt[customer] = Date.now(); return r.message; });
	}

	function showAlerts(flags, key) {
		var s = api.summarize(flags, __);
		if (!s.alerts.length || alerted[key]) return;
		alerted[key] = true;
		frappe.msgprint({
			title: __('Customer alert: {0}', [api.escText(flags.customer_name)]),
			indicator: 'orange',
			message: s.alerts.map(function (m) { return '<p>' + api.escText(m) + '</p>'; }).join(''),
		});
	}

	// Banned: resolve true only after a manager override.
	function bannedBox(flags) {
		// The register freezes the screen around a customer pick (once per onchange,
		// and the Link fires onchange again when focus moves into this box) and
		// unfreezes when the pick is answered. Keep the screen unfrozen while the box is
		// open so it can be used; nothing is re-frozen afterwards — frappe's unfreeze is
		// a no-op at zero, so ERPNext's own unfreezes stay harmless.
		var lift = function () { while (frappe.dom.freeze_count > 0) frappe.dom.unfreeze(); };
		lift();
		var watch = setInterval(lift, 100);
		return new Promise(function (resolve) {
			var done = false;
			var finish = function (ok) {
				if (done) return;
				done = true;
				clearInterval(watch);
				lift();
				resolve(ok);
			};
			var d = new frappe.ui.Dialog({
				title: __('Banned customer'),
				indicator: 'red',
				fields: [
					{ fieldtype: 'HTML', fieldname: 'why', options:
						'<p class="text-danger">' + __('{0} is banned. Do not serve this customer.', ['<b>' + api.escText(flags.customer_name) + '</b>']) + '</p>'
						+ (flags.status_reason ? '<p>' + __('Reason') + ': ' + api.escText(flags.status_reason) + '</p>' : '')
						+ (flags.can_override ? '' : '<p>' + __('Only a manager can override.') + '</p>') },
					{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Override reason'), max_height: '72px',
						hidden: flags.can_override ? 0 : 1 },
				],
				primary_action_label: flags.can_override ? __('Override ban (30 min)') : __('Close'),
				primary_action: function (v) {
					if (!flags.can_override) { d.hide(); return; }
					if (!(v.reason || '').trim()) {
						frappe.msgprint(__('Enter a reason for serving this customer.'));
						return;
					}
					frappe.call({
						method: METHOD + 'override_customer_ban',
						args: { customer: flags.name, reason: v.reason },
						freeze: true,
					}).then(function () {
						frappe.show_alert({ message: __('Ban overridden for 30 minutes.'), indicator: 'orange' });
						// Fresh flags (the strip now says "override until …"), then go on.
						return fetchFlags(flags.name).catch(function () { delete cache[flags.name]; });
					}).then(function () {
						finish(true);
						d.hide();
					});
				},
			});
			d.onhide = function () { finish(false); };
			d.show();
		});
	}

	// What an alert is shown once for: the ticket on the register, its Trade-in and work order included; elsewhere the
	// customer. A saved ticket goes by the name it had before.
	function alertKey(customer, frm) {
		if (!frm && frappe.get_route()[0] === 'point-of-sale') frm = window.cur_pos && cur_pos.frm;
		if (!frm) return customer;
		var saved = frappe.model.new_names, name = frm.doc.name;
		return (Object.keys(saved).find(function (n) { return saved[n] === name; }) || name) + '|' + customer;
	}

	// Promise<boolean>: may the counter go on with this customer?
	function check(customer, opts) {
		if (!customer) return Promise.resolve(true);
		var key = (opts && opts.key) || alertKey(customer);
		if (inflight[key]) return inflight[key];
		var p = fetchFlags(customer).then(function (flags) {
			if (!flags) return true;
			var go = flags.banned ? bannedBox(flags) : Promise.resolve(true);
			return go.then(function (ok) {
				if (ok) showAlerts(flags, key);
				return ok;
			});
		}, function () { return true; /* a failed read never blocks; the server gate still holds */ })
			.then(function (ok) { delete inflight[key]; return ok; });
		inflight[key] = p;
		return p;
	}

	// For a page's Link control: clear it when the customer may not be served.
	function guardControl(control, opts) {
		var customer = control && control.get_value();
		return check(customer, opts).then(function (ok) {
			if (!ok && control.get_value() === customer) control.set_value('');
			return ok;
		});
	}

	// Warn only, never clear: for a pick that records a fact rather than a sale (a
	// customer's transfer gun arriving at Receive Goods comes in either way). A
	// Banned customer gets a red notice; alerts show as usual.
	function warn(customer, opts) {
		if (!customer) return Promise.resolve();
		var key = (opts && opts.key) || customer;
		return fetchFlags(customer).then(function (flags) {
			if (!flags) return;
			// The Link fires change more than once per pick: one notice per pick.
			if (flags.status === 'Banned' && !alerted['banned|' + key]) {
				alerted['banned|' + key] = true;
				setTimeout(function () { delete alerted['banned|' + key]; }, 2000);
				frappe.msgprint({
					title: __('Banned customer'), indicator: 'red',
					message: __('{0} is banned. The gun can still be received. A manager decides at pickup.',
						['<b>' + api.escText(flags.customer_name) + '</b>'])
						+ (flags.status_reason ? '<p>' + __('Reason') + ': ' + api.escText(flags.status_reason) + '</p>' : ''),
				});
			}
			showAlerts(flags, key);
		}, function () { /* a hint only */ });
	}

	// ---- New Customer: possible duplicates --------------------------------

	// Promise<{use: name} | {create: true}>.
	function confirmNotDuplicate(values) {
		var args = { email: values.email || '', phone: values.phone || '', id_number: values.id_number || '' };
		if (!args.email && !args.phone && !args.id_number) return Promise.resolve({ create: true });
		return frappe.call({ method: METHOD + 'find_possible_duplicates', args: args }).then(function (r) {
			var rows = r.message || [];
			if (!rows.length) return { create: true };
			return new Promise(function (resolve) {
				var picked = null;
				var html = rows.map(function (row) {
					return '<div style="display:flex; justify-content:space-between; align-items:center; padding:6px 0; border-bottom:1px solid var(--border-color)">'
						+ '<div><b>' + api.escText(row.customer_name) + '</b>'
						+ (row.name !== row.customer_name ? ' <span class="text-muted">' + api.escText(row.name) + '</span>' : '')
						+ (row.customer_status === 'Banned'
							? ' <span class="indicator-pill red">' + api.escText(__('Banned')) + '</span>' : '')
						+ '<div class="small text-muted">' + __('Same {0}', [api.escText(api.dupLabel(row, __))]) + '</div></div>'
						+ '<button class="btn btn-xs btn-default ffl-use-customer" data-name="' + api.escText(row.name) + '">' + __('Use this customer') + '</button></div>';
				}).join('');
				var d = new frappe.ui.Dialog({
					title: __('This customer may already exist'),
					fields: [{ fieldtype: 'HTML', fieldname: 'rows', options: html }],
					primary_action_label: __('Create new anyway'),
					primary_action: function () { picked = { create: true }; d.hide(); },
				});
				d.$wrapper.on('click', '.ffl-use-customer', function () {
					picked = { use: $(this).attr('data-name') };
					d.hide();
				});
				d.onhide = function () { resolve(picked || { cancel: true }); };
				d.show();
			});
		});
	}

	// ---- Scan ID at the register (Store Customer ID Numbers on) ----------

	function idsOn() { return !!(frappe.boot && frappe.boot.ffl_store_customer_id_numbers); }

	// Read-only, straight off the Customer (the same read permission the flags ask for).
	function paintIds(cart) {
		var c = cart.customer_info && cart.customer_info.customer;
		if (!c) return;
		frappe.db.get_doc('Customer', c).then(function (doc) {
			var $form = cart.$customer_section.find('.customer-fields-container');
			// Closed, or another customer picked, while the read was out.
			if (!$form.length || !cart.customer_info || cart.customer_info.customer !== c) return;
			$form.find('.ffl-id-field').remove();
			api.idRows(doc, __).forEach(function (row, i) {
				frappe.ui.form.make_control({
					df: { fieldname: 'ffl_id_' + i, fieldtype: row.fieldtype, label: row.label, read_only: 1 },
					parent: $('<div class="ffl-id-field"></div>').appendTo($form),
					render_input: true,
				}).set_value(row.value);
			});
		}, function () { /* the panel still shows the contact fields */ });
	}

	// Bring the customer's stored IDs and address up to the scanned ID (apply_id_scan).
	// An ID that looks like someone else's (name, date of birth) is asked about first.
	// Resolves to what was changed ([] when nothing, or the clerk said no); rejects when the
	// request fails, so a caller that must go on adds its own catch. `sayIfNone`: alert when
	// nothing was written (the clerk asked for an update, not a lookup).
	function applyScan(customer, parsed, force, sayIfNone) {
		return frappe.call({ method: METHOD + 'apply_id_scan', args: { customer: customer, scan: parsed, force: force ? 1 : 0 } })
			.then(function (r) {
				var m = r.message || {};
				if (m.mismatch) {
					return new Promise(function (resolve) {
						frappe.confirm(__('The ID says {0}. This customer is {1}. Update this customer from the ID?',
							[api.escText(m.mismatch.on_id), api.escText(m.mismatch.customer)]),
							function () { resolve(applyScan(customer, parsed, true, sayIfNone)); }, function () { resolve([]); });
					});
				}
				var changed = m.changed || [];
				if (changed.length) {
					delete cache[customer];
					frappe.show_alert({ indicator: 'green', message: __('Updated from the ID: {0}',
						[changed.map(function (x) { return __(x); }).join(', ')]) });
				} else if (!sayIfNone) {
					// a lookup: nothing to say
				} else if (m.skipped === 'not_individual') {
					frappe.show_alert({ indicator: 'orange', message: __('Not updated: this customer is not an Individual') });
				} else if (m.skipped === 'ids_off') {
					frappe.show_alert({ indicator: 'orange', message: __('Not updated: the store does not keep ID numbers') });
				} else {
					frappe.show_alert({ indicator: 'blue', message: __('Already matches the ID') });
				}
				return changed;
			});
	}

	// Promise<customer name | null>: the customer the scanned ID belongs to (`known`: the one
	// already picked), their record brought up to that ID.
	function scanForCustomer(known) {
		return scanDialog(known).then(function (r) {
			if (!r) return null;
			var name = function () { return r.name; };
			return applyScan(r.name, r.parsed).then(name, name);
		});
	}

	// Promise<{name, parsed} | null>.
	function scanDialog(known) {
		return new Promise(function (settle) {
			var result = null, scanned = null, timer = null, unreadable = null, picking = false, restoreScanner = function () {};
			var resolve = function (name) { settle(name ? { name: name, parsed: scanned } : null); };
			var d = new frappe.ui.Dialog({
				title: known ? __('Scan ID') : __('Find customer by ID'),
				fields: [{ fieldtype: 'Small Text', fieldname: 'scan', label: __('Scan the barcode on the back of the license'), max_height: '72px' }],
			});
			var lookup = function (raw) {
				var parsed = window.ffl && ffl.aamva && ffl.aamva.parse(raw, { ids: true });
				// A licence to carry holds two numbers (aamva.js): either one finds its holder.
				var numbers = parsed ? [parsed.idNumber, parsed.carryNumber].filter(Boolean) : [];
				if (!numbers.length) {
					// A scanner can pause mid-payload: give up only after a longer silence.
					if ((raw || '').trim()) unreadable = setTimeout(function () {
						d.set_value('scan', '');
						frappe.show_alert({ indicator: 'orange', message: parsed
							? __('This ID has no license number the POS can read.')
							: __('Could not read the ID. Scan again.') });
					}, 2500);
					return;
				}
				scanned = parsed;
				d.set_value('scan', '');
				if (known) { result = known; d.hide(); return; }
				var find = function (i) {
					return frappe.call({ method: METHOD + 'find_customers_by_id_number', args: { id_number: numbers[i] } })
						.then(function (r) {
							var found = r.message || [];
							return found.length || i + 1 >= numbers.length ? found : find(i + 1);
						});
				};
				find(0)
					.then(function (rows) {
						if (rows.length === 1) { result = rows[0].name; d.hide(); return; }
						if (!rows.length) {
							d.hide();
							frappe.msgprint(__('No customer has ID {0}. Add one with "Create a new Customer" and scan the license there.',
								[api.maskId(numbers[0])]));
							return;
						}
						var pick = new frappe.ui.Dialog({
							title: __('Several customers have this ID'),
							fields: [{ fieldtype: 'Select', fieldname: 'name', label: __('Customer'), reqd: 1,
								options: rows.map(function (x) { return { value: x.name, label: x.customer_name + ' (' + x.name + ')' }; }) }],
							primary_action_label: __('Use'),
							primary_action: function (v) { result = v.name; pick.hide(); },
						});
						pick.onhide = function () { resolve(result); };
						picking = true;   // the picker resolves instead
						d.hide();
						pick.show();
					}, function () { d.hide(); });   // the request's own error is already on screen
			};
			d.onhide = function () {
				clearTimeout(timer); clearTimeout(unreadable);
				restoreScanner();
				if (!picking) resolve(result);
			};
			d.show();
			var $in = d.fields_dict.scan.$input;
			// Same scanner handling as the New Customer dialog: keep the POS item
			// scanner off the textarea, finish once the keystrokes go quiet.
			var data = document.scannerDetectionData;
			if (window.onScan && data && data.options) {
				var previous = data.options.ignoreIfFocusOn;
				onScan.setOptions(document, { ignoreIfFocusOn: 'textarea' });
				restoreScanner = function () {
					try { onScan.setOptions(document, { ignoreIfFocusOn: previous }); } catch (e) { /* ignore */ }
				};
			}
			$in.on('input', function () {
				clearTimeout(timer); clearTimeout(unreadable);
				timer = setTimeout(function () { lookup($in.val()); }, 1200);
			});
			// A Chinese / Japanese / Korean input method takes the scanner's letters
			// into its candidate bar and the box never gets the payload.
			$in.one('compositionstart', function () {
				frappe.show_alert({ indicator: 'orange', message: __('Switch the keyboard to English (ABC), then scan again.') });
			});
			setTimeout(function () { $in.focus(); }, 150);
		});
	}

	// ---- POS register ------------------------------------------------------

	function isRegister(frm) { return !!(window.cur_pos && cur_pos.frm === frm); }

	function patchCart(ItemCart) {
		var proto = ItemCart && ItemCart.prototype;
		if (!proto || proto.__fflCustomerFlags) return;
		proto.__fflCustomerFlags = true;
		var update = proto.update_customer_section;
		proto.update_customer_section = function () {
			var out = update.apply(this, arguments);
			try {
				var cart = this, c = this.customer_info && this.customer_info.customer;
				var paint = function () {
					var html = c && cache[c] ? api.stripHtml(cache[c], __) : '';
					var $details = cart.$customer_section.find('.customer-details').first();
					cart.$customer_section.find('.ffl-customer-flags, .ffl-customer-actions').remove();
					if (html) $details.append(html);
					var $actions = $('<div class="ffl-customer-actions" style="display:flex; gap:8px; margin-top:4px"></div>').appendTo($details);
					// Agreements for this customer and cart (agreement_actions.js).
					if (c && window.ffl && ffl.agreements && ffl.agreements.forSale) {
						$('<button type="button" class="btn btn-sm btn-default ffl-agreements-btn">' + __('Agreements') + '</button>')
							.appendTo($actions)
							.on('click', function (e) { e.stopPropagation(); ffl.agreements.forSale(cart.events.get_frm()); });
					}
					// A renewed or replaced ID: scan it onto the customer already picked.
					if (c && idsOn()) {
						$('<button type="button" class="btn btn-sm btn-default ffl-scan-update">' + __('Scan ID') + '</button>')
							.appendTo($actions)
							.on('click', function (e) {
								e.stopPropagation();
								scanDialog(c).then(function (r) {
									return r ? applyScan(c, r.parsed, false, true) : [];
								}).then(function (changed) {
									if (!cart.customer_info || cart.customer_info.customer !== c) return;
									cart.update_customer_section();
									if (changed.length) paintIds(cart);   // the open contact panel
									// The ticket holds the old address (and the tax that follows the
									// state): have it read the customer again.
									if (changed.indexOf('Address') >= 0) cart.events.get_frm().trigger('customer');
								}, function () { /* the request's own error is already on screen */ });
							});
					}
				};
				paint();
				if (c) listenForSignatures();
				// A resumed held draft (load_invoice) never fires the customer event, so its
				// flags may be missing or old: read them again, then paint if still showing.
				if (c && !(cache[c] && Date.now() - (fetchedAt[c] || 0) < CACHE_MS)) {
					fetchFlags(c).then(function () {
						if (cart.customer_info && cart.customer_info.customer === c) paint();
					}, function () { /* the strip is a hint */ });
				}
			} catch (e) { /* never break the cart */ }
			return out;
		};
		// The opened contact panel (Email, Phone, Loyalty…): date of birth and ID numbers after them.
		var toggle = proto.toggle_customer_info;
		proto.toggle_customer_info = function (show) {
			var out = toggle.apply(this, arguments);
			try { if (show && idsOn()) paintIds(this); } catch (e) { /* never break the cart */ }
			return out;
		};
		var make = proto.make_customer_selector;
		proto.make_customer_selector = function () {
			var out = make.apply(this, arguments);
			try {
				var cart = this;
				if (idsOn() && !cart.$customer_section.find('.ffl-scan-id').length) {
					$('<button type="button" class="btn btn-sm btn-default ffl-scan-id" style="margin-top:8px; align-self:flex-start">' + __('Scan ID') + '</button>')
						.appendTo(cart.$customer_section)
						.on('click', function () {
							scanForCustomer().then(function (name) {
								if (name && cart.customer_field) cart.customer_field.set_value(name);
							});
						});
				}
			} catch (e) { /* never break the cart */ }
			return out;
		};
	}

	frappe.ui.form.on('POS Invoice', {
		customer: function (frm) {
			var customer = frm.doc.customer;
			if (!customer || frm.doc.is_return || frm.doc.docstatus !== 0) return;
			return check(customer, { key: alertKey(customer, frm) }).then(function (ok) {
				if (ok) return;
				if (isRegister(frm)) {
					cur_pos.cart.reset_customer_selector();
					// Hold ERPNext's own follow-up (load + show the customer) for good:
					// the selector was just reset, nothing must re-show the Banned one.
					return new Promise(function () {});
				}
				if (frm.doc.customer === customer) frm.set_value('customer', '');
			});
		},
	});

	// A signature lands from the tablet or the customer's phone: re-read the register
	// customer's flags and repaint, so the clerk never refreshes the page (and loses an
	// unsaved cart) to see it. Event from agreements._announce_signed.
	function onAgreementSigned(msg) {
		var cart = window.cur_pos && cur_pos.cart;
		var c = cart && cart.customer_info && cart.customer_info.customer;
		if (!c || !msg || msg.customer !== c) return;
		var name = cart.customer_info.customer_name || c;
		fetchFlags(c).then(function () {
			if (cart.customer_info && cart.customer_info.customer === c) cart.update_customer_section();
			frappe.show_alert({ message: __('{0} signed {1}.', [api.escText(name),
				api.escText(msg.agreement || '')]), indicator: 'green' }, 7);
		}, function () { /* the strip is a hint */ });
	}

	// Once, from the cart: at page load frappe.realtime has no socket yet (on() is a no-op).
	var listening = false;
	function listenForSignatures() {
		if (listening || !(frappe.realtime && frappe.realtime.socket) || !frappe.model.can_read('Customer Agreement')) return;
		listening = true;
		frappe.realtime.doctype_subscribe('Customer Agreement');
		frappe.realtime.on('customer_agreement_signed', onAgreementSigned);
	}

	function wire() {
		frappe.provide('erpnext.PointOfSale');
		var hook = window.ffl && ffl.installClassHook;
		if (hook) hook(erpnext.PointOfSale, 'ItemCart', patchCart);
	}
	if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
	else wire();

	Object.assign(api, {
		check: check, guardControl: guardControl, warn: warn, fetch: fetchFlags, applyScan: applyScan,
		strip: function (flags) { return api.stripHtml(flags, __); },
		confirmNotDuplicate: confirmNotDuplicate, scanForCustomer: scanForCustomer, patchCart: patchCart,
	});
})();
