// Waivers and agreements at the counter (rules: ffl_core/agreements.py).
//
//   ffl.agreements.request(customer, template?): the Request agreement dialog. Send to tablet (the paired
//     Signing Terminal, ffl_core/signing_terminal.py), Show QR code or Email link (the page
//     /agreement/sign, once, for 72 hours), Record paper copy (managers).
//   ffl.agreements.recordPaper(frm): the paper-copy dialog on a Customer Agreement.
//   ffl.agreements.forSale(frm): the register's Agreements button. Every active agreement for this
//     customer and cart; an Each firearm sold one is one copy and one signature for all its guns.
(function () {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	window.ffl = window.ffl || {};
	var M = 'ffl_core.agreements.';
	var esc = function (s) { return frappe.utils.escape_html(s == null ? '' : String(s)); };
	var managers = ['Sales Manager', 'System Manager'];
	function isManager() { return managers.some(function (r) { return frappe.user.has_role(r); }); }

	function until(datetime) { return moment(datetime).format('MMM D, h:mm A'); }

	function showQr(r, customerName) {
		var d = new frappe.ui.Dialog({
			title: __('Scan to sign'),
			fields: [{ fieldtype: 'HTML', fieldname: 'qr', options:
				'<div style="text-align:center">'
				+ '<p>' + __('{0}: scan with the store tablet or the customer\'s phone.', ['<b>' + esc(customerName) + '</b>']) + '</p>'
				+ '<img src="' + r.qr_svg + '" alt="QR" style="width:280px; max-width:100%; image-rendering:pixelated">'
				+ '<p style="margin-top:8px">' + __('The link works once, until {0}.', [esc(until(r.token_expires))]) + '</p>'
				+ '</div>' }],
			secondary_action_label: __('Done'),
			secondary_action: function () { d.hide(); },
		});
		$('<a class="btn btn-default btn-sm" target="_blank" rel="noopener"></a>').attr('href', r.sign_url)
			.text(__('Open on this screen')).appendTo(d.custom_actions);
		d.show();
		return d;
	}

	// The customer may be signing on the open link right now: ask before a new one cancels it.
	// extra: {firearms: [{serial_no, price}]} for an agreement signed for each firearm sold;
	// {reference_doctype, reference_name} for one signed for a record (Per document).
	function send(customer, template, deliver, replace, terminal, extra) {
		extra = extra || {};
		return frappe.call({ method: M + 'request_agreement', freeze: true,
			args: { customer: customer, template: template, deliver: deliver, replace: replace ? 1 : 0, terminal: terminal || null,
				firearms: extra.firearms ? JSON.stringify(extra.firearms) : null,
				reference_doctype: extra.reference_doctype || null, reference_name: extra.reference_name || null } })
			.then(function (r) {
				var m = r.message || {};
				if (!m.link_open) return m;
				return new Promise(function (resolve) {
					frappe.confirm(__('The customer may be signing now: a link is open until {0}. Make a new one? The open one stops working.',
						[esc(until(m.token_expires))]),
					function () { resolve(send(customer, template, deliver, true, terminal, extra)); });
				});
			});
	}

	// Which signing tablet to send to: the one used last on this computer, else the one
	// set up for this register, else the first paired one.
	var LAST_TERMINAL = 'ffl-agreement-terminal';
	function pickTerminal(terminals) {
		var paired = terminals.filter(function (t) { return t.paired; });
		var last = null;
		try { last = localStorage.getItem(LAST_TERMINAL); } catch (e) { /* no storage */ }
		var profile = window.cur_pos && cur_pos.frm && cur_pos.frm.doc && cur_pos.frm.doc.pos_profile;
		var hit = paired.filter(function (t) { return t.name === last; })[0]
			|| paired.filter(function (t) { return profile && t.pos_profile === profile; })[0]
			|| paired[0];
		return hit ? hit.name : '';
	}

	function request(customer, template, opts) {
		opts = opts || {};
		var done = opts.done || function () {};
		var manager = isManager();
		var who = opts.customer_name || customer;
		// The guns' copy of an Each firearm sold agreement, or one record's copy of a Per
		// document one: the template and what it is for are fixed.
		var guns = opts.firearms || [];
		var extra = guns.length ? { firearms: guns.map(function (g) { return { serial_no: g.serial_no, price: g.rate }; }) }
			: opts.reference_name ? { reference_doctype: opts.reference_doctype, reference_name: opts.reference_name } : null;
		return frappe.call({ method: 'ffl_core.signing_terminal.list_terminals' })
			.then(function (r) { return (r.message || []).filter(function (t) { return t.paired; }); },
				function () { return []; })
			.then(function (terminals) { return dialog(terminals); });

		function dialog(terminals) {
			var tablets = terminals.length > 0;
			var fields = [
				// A gun's copy is fixed (and an Each firearm sold template is not one the picker offers).
				extra ? { fieldtype: 'Data', fieldname: 'template', label: __('Agreement'), read_only: 1, default: template }
					: { fieldtype: 'Link', fieldname: 'template', label: __('Agreement'), options: 'Agreement Template', reqd: 1,
						default: template || '', get_query: function () { return { filters: { active: 1, scope: 'Per customer' } }; } },
			];
			if (extra && extra.reference_name) {
				fields.push({ fieldtype: 'HTML', fieldname: 'record', options: '<p>' + __('For {0} {1}',
					[esc(__(extra.reference_doctype)), '<b>' + esc(extra.reference_name) + '</b>']) + '</p>' });
			} else if (extra) {
				fields.push({ fieldtype: 'HTML', fieldname: 'gun', options: '<p>' + __('For the firearms:') + '</p><ul>'
					+ guns.map(function (g) { return '<li><b>' + esc(gunLabel(g)) + '</b></li>'; }).join('') + '</ul>' });
			}
			if (tablets) {
				fields.push({ fieldtype: 'Select', fieldname: 'terminal', label: __('Signing tablet'),
					options: terminals.map(function (t) { return t.name; }), default: pickTerminal(terminals) });
			}
			var showQrCode = function (v) {
				send(customer, v.template, 'qr', false, null, extra).then(function (r) {
					d.hide();
					showQr(r, who).onhide = done;
				});
			};
			var d = new frappe.ui.Dialog({
				title: __('Request agreement'),
				fields: fields,
				primary_action_label: tablets ? __('Send to tablet') : __('Show QR code'),
				primary_action: function (v) {
					if (!tablets) return showQrCode(v);
					send(customer, v.template, 'tablet', false, v.terminal, extra).then(function (r) {
						try { localStorage.setItem(LAST_TERMINAL, v.terminal); } catch (e) { /* no storage */ }
						d.hide();
						frappe.show_alert({ message: __('Sent to {0}. {1} can sign there now.', [esc(r.terminal), esc(who)]), indicator: 'green' });
						done();
					});
				},
				secondary_action_label: tablets ? __('Show QR code') : __('Email link'),
				secondary_action: function () {
					var v = d.get_values();
					if (!v) return;
					if (tablets) return showQrCode(v);
					emailLink(v);
				},
			});
			var emailLink = function (v) {
				send(customer, v.template, 'email', false, null, extra).then(function (r) {
					d.hide();
					frappe.show_alert({ message: __('Signing link emailed to {0}', [esc(r.email)]), indicator: 'green' });
					done();
				});
			};
			if (tablets) {
				d.add_custom_action(__('Email link'), function () {
					var v = d.get_values();
					if (v) emailLink(v);
				}, 'mr-2');
			}
			if (manager) {
				d.add_custom_action(__('Record paper copy'), function () {
					var v = d.get_values();
					if (!v) return;
					send(customer, v.template, 'none', false, null, extra).then(function (r) {
						d.hide();
						// A new tab: the register's cart (or the customer form) stays as it is.
						window.open('/app/customer-agreement/' + encodeURIComponent(r.name) + '?ffl_record_paper=1', '_blank');
						done();
					});
				});
			}
			d.show();
			return d;
		}
	}

	function recordPaper(frm) {
		var d = new frappe.ui.Dialog({
			title: __('Record paper copy'),
			fields: [
				{ fieldtype: 'Attach', fieldname: 'file_url', label: __('Signed paper'), reqd: 1 },
				{ fieldtype: 'Data', fieldname: 'signer_name', label: __('Name as signed'), reqd: 1,
					default: frm.doc.customer_name },
				{ fieldtype: 'Date', fieldname: 'paper_signed_on', label: __('Date on the paper'), reqd: 1,
					default: frappe.datetime.get_today() },
				{ fieldtype: 'Check', fieldname: 'participant_is_minor', label: __('Participant is under 18') },
				{ fieldtype: 'Select', fieldname: 'signer_relationship', label: __('Signed by'),
					options: ['Self', 'Parent', 'Guardian'], default: 'Self' },
			],
			primary_action_label: __('Record'),
			primary_action: function (v) {
				frappe.call({ method: M + 'record_paper_agreement', freeze: true, args: {
					name: frm.doc.name, file_url: v.file_url, signer_name: v.signer_name,
					paper_signed_on: v.paper_signed_on, participant_is_minor: v.participant_is_minor ? 1 : 0,
					signer_relationship: v.signer_relationship,
				} }).then(function () {
					d.hide();
					frappe.show_alert({ message: __('Paper copy recorded'), indicator: 'green' });
					frm.reload_doc();
				});
			},
		});
		// Attach uploads onto this agreement, so the server can tell the scan is its own.
		d.fields_dict.file_url.df.options = { doctype: frm.doctype, docname: frm.doc.name };
		d.show();
		return d;
	}

	// The cart as agreements_for_sale reads it.
	function cartOf(frm) {
		return (frm.doc.items || []).filter(function (r) { return r.item_code; })
			.map(function (r) { return { item_code: r.item_code, serial_no: r.serial_no || '', rate: r.rate || 0 }; });
	}

	function gunLabel(g) { return (g.item_name || g.item_code ? (g.item_name || g.item_code) + ', ' : '') + __('serial {0}', [g.serial_no]); }

	// The rows as a list: each agreement and its guns not signed yet.
	function unsignedList(rows) {
		return '<ul>' + (rows || []).map(function (row) {
			var guns = (row.firearms || []).filter(function (g) { return g.state !== 'signed'; });
			return '<li><b>' + esc(row.template) + '</b>' + (guns.length ? ': ' + esc(guns.map(gunLabel).join('; ')) : '') + '</li>';
		}).join('') + '</ul>';
	}

	var STATE = {
		signed: [__('Signed'), 'green'], expiring: [__('Expires soon'), 'amber'], pending: [__('Sent, not signed'), 'amber'],
		expired: [__('Expired'), 'amber'], missing: [__('Not signed'), 'gray'],
	};

	// The register's Agreements button; each row's Send goes through request().
	function forSale(frm) {
		var customer = frm.doc.customer;
		if (!customer) { frappe.msgprint(__('Pick the customer first.')); return; }
		var d = new frappe.ui.Dialog({ title: __('Agreements for {0}', [esc(frm.doc.customer_name || customer)]),
			fields: [{ fieldtype: 'HTML', fieldname: 'rows' }], size: 'large' });
		var load = function () {
			frappe.call({ method: M + 'agreements_for_sale', args: { customer: customer, items: cartOf(frm),
				sale: frm.doc.__islocal ? null : frm.doc.name } }).then(function (r) {
				var rows = (r.message || {}).rows || [];
				if (!rows.length) {
					d.fields_dict.rows.$wrapper.html('<p class="text-muted">' + __('No agreements are switched on. Add one in Agreement templates.') + '</p>');
					return;
				}
				var html = rows.map(function (row, i) {
					var st = STATE[row.state] || STATE.missing;
					var done = row.state === 'signed' || row.state === 'expiring';
					var guns = row.firearms || [];
					var gun = guns.length ? guns.map(function (g) {
						return '<div class="small text-muted">' + esc(gunLabel(g)) + (g.state === 'signed' ? ' (' + esc(__('Signed')) + ')' : '') + '</div>';
					}).join('')
						: (row.scope === 'Each firearm sold' ? '<div class="small text-muted">' + __('Signed for each gun. Add the gun to the cart first.') + '</div>' : '');
					var needs = row.required && !done ? ' <span class="text-danger">' + __('This sale needs it') + '</span>' : '';
					var act = (row.scope === 'Each firearm sold' && !guns.length) || done ? ''
						: '<button class="btn btn-xs ' + (needs ? 'btn-primary' : 'btn-default') + '" data-ffl-send="' + i + '">' + __('Send') + '</button>';
					return '<div style="display:flex; align-items:center; justify-content:space-between; gap:12px; padding:8px 0; border-bottom:1px solid var(--border-color)">'
						+ '<div><b>' + esc(row.template) + '</b>' + needs + gun + '</div>'
						+ '<div style="display:flex; align-items:center; gap:8px; white-space:nowrap">' + frappe.ui.badge.html({ label: st[0], theme: st[1] }) + act + '</div></div>';
				}).join('');
				// Something this sale's items need is unsigned: a manager can let this one sale go
				// without it (never an every-sale or extension agreement: the server refuses those).
				var skippable = rows.filter(function (row) {
					return row.required && row.skippable && row.state !== 'signed' && row.state !== 'expiring';
				});
				if (skippable.length) html += '<div style="padding-top:12px; text-align:right"><button class="btn btn-xs btn-default" data-ffl-skip>'
					+ __('Skip for this sale (manager)') + '</button></div>';
				d.fields_dict.rows.$wrapper.html(html);
				d.fields_dict.rows.$wrapper.find('[data-ffl-skip]').on('click', function () {
					skipForSale(frm, skippable).then(function (ok) { if (ok) d.hide(); });
				});
				d.fields_dict.rows.$wrapper.find('[data-ffl-send]').on('click', function () {
					var row = rows[+$(this).attr('data-ffl-send')];
					// One copy for every gun of this agreement not signed yet.
					request(customer, row.template, { customer_name: frm.doc.customer_name, done: load,
						firearms: (row.firearms || []).filter(function (g) { return g.state !== 'signed'; }) });
				});
			});
		};
		// Signed while the list is open: show it.
		var onSigned = function (msg) { if (msg && msg.customer === customer) load(); };
		if (frappe.realtime && frappe.realtime.socket) {
			frappe.realtime.doctype_subscribe('Customer Agreement');
			frappe.realtime.on('customer_agreement_signed', onSigned);
			d.onhide = function () { frappe.realtime.off('customer_agreement_signed', onSigned); };
		}
		d.show();
		load();
		return d;
	}

	// A manager lets the next sale to this customer from this screen go without the agreements
	// this cart's items ask for (agreements.skip_for_sale): a manager signed in just confirms;
	// anyone else has one pick themselves and type their PIN or password. Reason optional.
	// Resolves true once approved.
	function skipForSale(frm, rows) {
		var customer = frm.doc.customer, customerName = frm.doc.customer_name;
		return frappe.call({ method: M + 'skip_approvers' }).then(function (r) {
			var info = r.message || {}, users = info.approvers || [], byUser = {}, usePassword = false;
			users.forEach(function (u) { byUser[u.user] = u; });
			return new Promise(function (resolve) {
				var done = false;
				var fields = [{ fieldtype: 'HTML', fieldname: 'intro', options: '<p>' + esc(__('{0} can buy without signing:', [customerName || customer]))
					+ '</p>' + unsignedList(rows) }];
				if (!info.self) fields.push(
					{ fieldtype: 'Select', fieldname: 'approver', label: __('Manager'), reqd: 1,
						options: [{ value: '', label: '' }].concat(users.map(function (u) { return { value: u.user, label: u.full_name }; })),
						change: function () { mode(); } },
					{ fieldtype: 'Password', fieldname: 'secret', label: __('PIN') },
					{ fieldtype: 'HTML', fieldname: 'switch' });
				fields.push({ fieldtype: 'Data', fieldname: 'reason', label: __('Reason (optional)') },
					{ fieldtype: 'HTML', fieldname: 'err' });
				var d = new frappe.ui.Dialog({ title: __('Skip agreements for this sale'), fields: fields,
					primary_action_label: __('Skip'),
					primary_action: function (v) {
						var args = { customer: customer, items: cartOf(frm), sale: frm.doc.__islocal ? null : frm.doc.name,
							reason: v.reason || '' };
						if (!info.self) {
							if (!v.approver) return error(__('Pick the manager.'));
							if (!v.secret) return error(currentMode() === 'pin' ? __('Type the PIN.') : __('Type the password.'));
							args.approver = v.approver;
							args[currentMode() === 'pin' ? 'pin' : 'password'] = v.secret;
						}
						error('');
						d.get_primary_btn().prop('disabled', true);
						ffl.staffSwitch.post(M + 'skip_for_sale', args, __('That PIN is not right.')).then(function (body) {
							var m = body.message || {};
							done = true;
							d.hide();
							frappe.show_alert({ message: __('Approved by {0}. Complete the sale within {1} minutes.',
								[esc(m.approver_name || m.approver), Math.round((m.expires_in || 900) / 60)]), indicator: 'green' });
							resolve(true);
						}, function (err) {
							if (!info.self) d.set_value('secret', '');
							error(err.message);
						}).finally(function () { d.get_primary_btn().prop('disabled', false); });
					} });
				function currentMode() { return ffl.staffSwitch.authMode(byUser[d.get_value('approver')], usePassword); }
				function mode() {
					d.fields_dict.secret.set_label(currentMode() === 'pin' ? __('PIN') : __('Password'));
					var u = byUser[d.get_value('approver')];
					d.fields_dict.switch.$wrapper.html(u && u.has_pin && !u.pin_off
						? '<button type="button" class="btn btn-default btn-xs mb-3 ffl-skip-switch">' + esc(usePassword ? __('Use PIN instead') : __('Use password instead')) + '</button>' : '');
					d.fields_dict.switch.$wrapper.find('.ffl-skip-switch').on('click', function () {
						usePassword = !usePassword;
						d.set_value('secret', '');
						mode();
					});
				}
				function error(text) {
					d.fields_dict.err.$wrapper.html(text ? '<div class="text-danger small">' + esc(text) + '</div>' : '');
				}
				if (!info.self) {
					if (!users.length) error(__('No manager is set up to approve.'));
					d.fields_dict.secret.$input && d.fields_dict.secret.$input.attr({ autocomplete: 'off', inputmode: 'numeric' });
					mode();
				}
				d.onhide = function () { if (!done) resolve(false); };
				d.show();
			});
		});
	}

	// The register: once the cart holds something this customer must sign (an Item or
	// its Item Group that names an agreement, a gun for an Each firearm sold one, or an
	// agreement every sale needs), say so once and offer the Agreements list. The submit
	// is refused anyway (agreements.refuse_missing_required).
	var prompted = {};
	var promptTimer = null;
	function promptIfNeeded(frm) {
		var customer = frm.doc.customer;
		if (!customer || frm.doc.is_return || frm.doc.docstatus !== 0) return;
		clearTimeout(promptTimer);
		promptTimer = setTimeout(function () {
			frappe.call({ method: M + 'agreements_for_sale', args: { customer: customer, items: cartOf(frm),
				sale: frm.doc.__islocal ? null : frm.doc.name } }).then(function (r) {
				var fresh = ((r.message || {}).rows || []).filter(function (row) {
					var key = customer + '|' + row.template + '|' + (row.firearms || []).map(function (g) { return g.serial_no; }).join(',');
					if (!row.required || row.state === 'signed' || row.state === 'expiring' || prompted[key]) return false;
					prompted[key] = true;
					return true;
				});
				if (!fresh.length) return;
				frappe.confirm('<p>' + __('This sale needs:') + '</p>' + unsignedList(fresh) + '<p>' + __('Open Agreements to send them?') + '</p>',
					function () { forSale(frm); });
			}, function () { /* a hint; the submit gate holds */ });
		}, 600);
	}
	frappe.ui.form.on('POS Invoice Item', {
		item_code: function (frm) { promptIfNeeded(frm); },
		serial_no: function (frm) { promptIfNeeded(frm); },
	});

	// Counter panel chips (customer_flags.stripHtml): click to ask for the agreement.
	$(document).on('click', '[data-ffl-agreement-template]', function (e) {
		e.preventDefault();
		request($(this).attr('data-ffl-agreement-customer'), $(this).attr('data-ffl-agreement-template'));
	});

	// Put one agreement in front of the customer with no dialog of choices: on the signing
	// tablet (the one pickTerminal chooses) when one is paired, else as a QR code. Resolves true
	// once it is out — or already out with a working link (the customer may be signing it now),
	// false when it could not be sent. Card on file (ffl.cardOnFile) waits for the signature.
	function sendForSigning(customer, template, customerName) {
		// A QR code is only worth showing fresh (the old link is not stored anywhere); a tablet
		// that already holds an open link keeps it.
		var call = function (deliver, terminal) {
			return frappe.call({ method: M + 'request_agreement', args: { customer: customer,
				template: template, deliver: deliver, replace: deliver === 'qr' ? 1 : 0, terminal: terminal || null } })
				.then(function (r) { return r.message || {}; });
		};
		return frappe.call({ method: 'ffl_core.signing_terminal.list_terminals' })
			.then(function (r) { return (r.message || []).filter(function (t) { return t.paired; }); },
				function () { return []; })
			.then(function (terminals) {
				var terminal = pickTerminal(terminals);
				if (terminal) {
					return call('tablet', terminal).then(function (m) {
						if (!m.link_open) frappe.show_alert({ message: __('Sent to {0} for {1} to sign.', [esc(terminal), esc(customerName || customer)]), indicator: 'blue' });
						return true;
					});
				}
				return call('qr').then(function (m) {
					showQr(m, customerName || customer);
					return true;
				});
			})
			.then(null, function () { return false; });
	}

	window.ffl.agreements = { request: request, recordPaper: recordPaper, showQr: showQr, forSale: forSale,
		sendForSigning: sendForSigning, skipForSale: skipForSale };
})();
