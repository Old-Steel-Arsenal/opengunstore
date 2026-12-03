// FFL Disposition — populate the "Disposition Type" dropdown from the FastBound
// DisposeType SmartList (account presets + custom), cached on FastBound Settings.
// Refresh via FastBound Settings → "Sync FastBound Lists".
//
// The doctype's static options stay as a pre-sync fallback: disposition_type is
// required and drives compliance gating, so the dropdown must never be empty.
// Soft-coupled to ffl_integrations — the call fails silently if it's absent.

// Types FastBound may offer but this system never creates manually:
//   Sale                              — duplicate of Retail Sale
//   Donation, Private Party Transfer  — handle directly in FastBound
// Retail Sale is filtered out for NEW docs without a fastbound_id; the
// webhook-imported ones (4473 flow) keep it visible.
const FFL_DISPOSITION_MANUAL_FORBIDDEN = new Set([
	'Sale', 'Donation', 'Private Party Transfer',
]);

// Disposition types whose destination_ffl field is shown (and required).
// Kept in sync with the JSON depends_on / mandatory_depends_on so the
// Lookup-FFL button shows up exactly when the field does.
const FFL_DISPOSITION_DESTINATION_TYPES = new Set([
	'FFL Transfer', 'Dealer Transfer', 'Return',
]);

// Who sees "Return in Transit": api/return_in_transit's RETURN_IN_TRANSIT_ROLES (a
// test asserts the two lists still match; the server re-checks).
const FFL_DISPOSITION_RETURN_ROLES = ['Sales Manager', 'Stock Manager', 'System Manager'];

// Types this system pushes to FastBound itself — the mirror of
// ffl_integrations.fastbound.client.PUSHABLE_DISPOSITION_TYPES (transfers +
// destruction). Everything else is a 4473 / to-individual disposition that
// FastBound's own wizard owns. This set only decides whether the button is
// DRAWN; the server re-checks it, because drawing the wrong button here would
// otherwise let someone record a sale to an individual as a plain bound-book
// entry. A test asserts the two lists still match.
const FFL_DISPOSITION_PUSHABLE_TYPES = new Set([
	'Dealer Transfer', 'FFL Transfer', 'Return', 'Scrap', 'Destroyed',
]);

// Apply the manual-forbidden + new-doc-Retail-Sale filter consistently to
// whichever options list we end up using (synced or static fallback).
function _filterDispositionTypes(types, frm) {
	const isManualNew = frm.doc.__islocal && !frm.doc.fastbound_id;
	const filtered = types.filter((t) => {
		if (FFL_DISPOSITION_MANUAL_FORBIDDEN.has(t)) return false;
		if (t === 'Retail Sale' && isManualNew) return false;
		return true;
	});
	// Keep an already-stored value selectable even if it's no longer in the
	// filtered list (e.g. webhook-imported Retail Sale).
	const cur = frm.doc.disposition_type;
	if (cur && !filtered.includes(cur)) filtered.unshift(cur);
	return filtered;
}

frappe.ui.form.on('FFL Disposition', {
	refresh(frm) {
		// Apply the manual-forbidden filter to the STATIC options immediately so
		// that even when the FastBound SmartList sync hasn't run yet (fresh
		// install) or briefly fails, the dropdown doesn't expose 'Retail Sale' /
		// 'Sale' / 'Donation' / 'Private Party Transfer' to manual creation.
		const staticOptions = (frm.fields_dict.disposition_type?.df?.options || '')
			.split('\n').filter(Boolean);
		if (staticOptions.length) {
			const filteredStatic = _filterDispositionTypes(staticOptions, frm);
			frm.set_df_property('disposition_type', 'options', filteredStatic.join('\n'));
			frm.refresh_field('disposition_type');
		}
		// Disposition Type dropdown — sync override from FastBound when available.
		frappe.call({
			method: 'ffl_integrations.fastbound.client_api.get_dispose_types',
			callback(r) {
				const types = (r.message || []).slice();
				if (!types.length) return;  // not synced yet — keep filtered static options
				const filtered = _filterDispositionTypes(types, frm);
				frm.set_df_property('disposition_type', 'options', filtered.join('\n'));
				frm.refresh_field('disposition_type');
			},
			error() { /* FastBound integration unavailable — keep filtered static options */ },
		});

		// "Lookup FFL via ATF" button — only when destination_ffl is in play.
		// Hits the same EZ Check endpoint the ATF FFL Record list view uses
		// (lookup_and_create), then sets destination_ffl to the resolved
		// record so the Link field validates against the local library.
		if (FFL_DISPOSITION_DESTINATION_TYPES.has(frm.doc.disposition_type)) {
			frm.add_custom_button(__('Lookup FFL via ATF'), () => {
				_openAtfLookupDialog(frm);
			});
		}

		// "Retry FastBound Push" — a submitted disposition whose push failed had
		// no way back but the daily reconcile sweep, i.e. up to 24 h with a
		// firearm gone and no bound-book entry (DISP-2026-02000). Shown ONLY on
		// the failure state: submitted, no fastbound_id, and a type we push.
		if (frm.doc.docstatus === 1 && !frm.doc.fastbound_id
				&& FFL_DISPOSITION_PUSHABLE_TYPES.has(frm.doc.disposition_type)) {
			frm.add_custom_button(__('Retry FastBound Push'), () => {
				frappe.call({
					method: 'ffl_integrations.fastbound.reconcile.retry_disposition_push',
					args: { name: frm.doc.name },
					freeze: true,
					freeze_message: __('Pushing to FastBound…'),
					callback(r) {
						const m = r.message || {};
						frappe.show_alert({
							message: m.ok
								? __('Booked in FastBound as {0}', [m.fastbound_id])
								: __('FastBound refused it again: {0}', [m.fastbound_sync_error || '?']),
							indicator: m.ok ? 'green' : 'red',
						}, 10);
						frm.reload_doc();
					},
				});
			}, __('FastBound'));
		}

		// "Return in Transit" — the carrier brought a shipped gun back. Drawn for
		// a submitted shipped transfer whose own Material Issue took the gun out;
		// the server (api/return_in_transit) re-checks everything and says what
		// to do instead when it refuses.
		const canManageReturns = frappe.user.has_role(FFL_DISPOSITION_RETURN_ROLES);
		const channelOrder = _dispositionChannelOrder(frm.doc);
		if (frm.doc.docstatus === 1 && frm.doc.stock_entry && !frm.doc.return_stock_entry
				&& FFL_DISPOSITION_DESTINATION_TYPES.has(frm.doc.disposition_type)
				&& canManageReturns) {
			frm.add_custom_button(__('Return in Transit'), () => {
				const escape = frappe.utils.escape_html;
				const names = [escape(frm.doc.name), escape(frm.doc.serial || '')];
				frappe.confirm(
					channelOrder
						? __('Cancel {0} and receive {1} back on hold for {2}? Only for a gun the carrier returned before the receiving dealer took it in.',
							[...names, escape(channelOrder.name)])
						: __('Cancel {0} and put {1} back in stock? Only for a gun the carrier returned before the receiving dealer took it in.', names),
					() => frappe.call({
						method: 'ffl_core.api.return_in_transit.return_in_transit',
						args: { disposition: frm.doc.name },
						freeze: true,
						callback(r) {
							const m = r.message || {};
							if (!m.ok) return;
							frappe.show_alert({
								message: channelOrder
									? __('Received on {0} and held for {1}', [escape(m.stock_entry), escape(channelOrder.name)])
									: __('Back in stock on {0}', [escape(m.stock_entry)]),
								indicator: 'green',
							}, 10);
							const details = [];
							if (m.next_step) details.push(escape(m.next_step));
							if (m.sales_invoice) {
								const invoiceLink = frappe.utils.get_form_link('Sales Invoice', m.sales_invoice,
									true, escape(m.sales_invoice));
								details.push(__('Original revenue invoice {0}', [invoiceLink]));
							}
							if (details.length) frappe.msgprint(details.join('<br>'), __('Return in Transit'));
							frm.reload_doc();
						},
					}),
				);
			});
		}
		if (canManageReturns && channelOrder && frm.doc.docstatus === 2 && frm.doc.return_stock_entry
				&& !frm.doc.return_reship_disposition && !frm.doc.return_credit_note) {
			frm.add_custom_button(__('Re-ship Returned Unit'), () => _resolveDispositionReturn(
				frm, channelOrder, __('Re-ship Returned Unit'),
				'ffl_core.api.return_in_transit.reship_returned_unit', [
					{fieldtype: 'Data', fieldname: 'tracking_number', label: __('New Tracking Number'), reqd: 1,
						description: __('Enter the replacement shipment’s tracking number. After booking, update tracking on the sales channel separately.')},
					{fieldtype: 'Data', fieldname: 'carrier', label: __('Carrier')},
				]));
			frm.add_custom_button(__('Resolve Refund'), () => _openDispositionRefund(frm, channelOrder));
		}
	},

	disposition_type(frm) {
		// Toggle the Lookup-FFL button when the type changes. Don't call
		// frm.refresh() — that re-fires the get_dispose_types HTTP and risks
		// stacking duplicate custom buttons across rapid toggles.
		const needsButton = FFL_DISPOSITION_DESTINATION_TYPES.has(frm.doc.disposition_type);
		const existing = frm.custom_buttons && frm.custom_buttons[__('Lookup FFL via ATF')];
		if (needsButton && !existing) {
			frm.add_custom_button(__('Lookup FFL via ATF'), () => _openAtfLookupDialog(frm));
		} else if (!needsButton && existing) {
			frm.remove_custom_button(__('Lookup FFL via ATF'));
		}
	},

	item(frm) {
		// Refresh the Serial autocomplete options to the in-stock serials of
		// the selected Item. Every firearm now has has_serial_no=1 (the legacy
		// Used Firearm / Item.firearm_serial path is gone), so Serial No is the
		// only source.
		//
		// CLEAR a stale serial bound to the previous Item before refilling —
		// auto-pick is guarded by `!frm.doc.serial`, so a leftover serial
		// would silently persist (and the FastBound push would dispose the
		// wrong firearm). Server-side only_active_serial fill won't catch it
		// either (it short-circuits on truthy serial).
		const ctrl = frm.fields_dict.serial;
		if (!ctrl) return;
		if (frm.doc.serial) {
			// Verify the stale serial actually belongs to the new item; if
			// not, clear it. (set_value with same value is a no-op so
			// matching serials don't re-trigger anything.)
			frappe.db.get_value('Serial No', frm.doc.serial, 'item_code').then((r) => {
				const owner = (r && r.message && r.message.item_code) || null;
				if (owner !== frm.doc.item) {
					frm.set_value('serial', null);
				}
			});
		}
		if (!frm.doc.item) {
			if (typeof ctrl.set_data === 'function') ctrl.set_data([]);
			return;
		}
		// Use the shared helper instead of a raw get_list so the POS picker
		// and this picker stay aligned on what counts as 'in stock'.
		frappe.call({
			method: 'ffl_core.firearm.available_serials_for_items',
			args: { item_codes: [frm.doc.item] },
		}).then((r) => {
			const names = ((r && r.message) || {})[frm.doc.item] || [];
			if (typeof ctrl.set_data === 'function') {
				ctrl.set_data(names);
			} else {
				frm.set_df_property('serial', 'options', names.join('\n'));
				frm.refresh_field('serial');
			}
			if (names.length === 1 && !frm.doc.serial) {
				frm.set_value('serial', names[0]);
			}
		});
	},
});

function _dispositionChannelOrder(doc) {
	if (doc.woo_online_order) return {doctype: 'Woo Online Order', name: doc.woo_online_order};
	if (doc.gunbroker_order) return {doctype: 'GunBroker Order', name: doc.gunbroker_order};
	return null;
}

function _openDispositionRefund(frm, order) {
	const disposition = frm.doc.name;
	const title = __('Resolve Refund');
	frappe.call({
		method: 'ffl_core.api.return_in_transit.preview_returned_unit_refund',
		type: 'GET',
		args: {disposition},
		freeze: true,
		callback(r) {
			if (frm.doc.name !== disposition || r.exc) return;
			const plan = r.message || {};
			const fmt = (v) => format_currency(v);
			const escape = frappe.utils.escape_html;
			const invoiceLink = frappe.utils.get_form_link('Sales Invoice', plan.sales_invoice,
				true, escape(plan.sales_invoice));
			const fields = [{fieldtype: 'HTML', options: plan.manual
				? __('Credit note against {0}', [invoiceLink])
				: __('Credit note against {0}, dated {1}', [invoiceLink, frappe.datetime.str_to_user(plan.posting_date)])}];
			if (plan.manual) {
				fields.push({fieldtype: 'Link', options: 'Sales Invoice', fieldname: 'credit_note',
					label: __('Credit Note'), reqd: 1, get_query: () => ({filters: {
						docstatus: 1, is_return: 1, update_stock: 0, return_against: plan.sales_invoice,
					}})});
			} else if (plan.editable) {
				const amount = (label) => (plan.lines.find((l) => l.label === label) || {}).amount;
				fields.push(
					{fieldtype: 'Currency', fieldname: 'goods', label: __('Goods'), default: amount(__('Goods')), reqd: 1},
					{fieldtype: 'Currency', fieldname: 'shipping', label: __('Shipping'), default: amount(__('Shipping')) || 0},
					{fieldtype: 'Currency', fieldname: 'tax', label: __('GunBroker sales tax'),
						default: amount(__('GunBroker sales tax')) || 0},
					{fieldtype: 'Currency', fieldname: 'fee', label: __('GunBroker service fee'),
						default: amount(__('GunBroker service fee')) || 0},
					{fieldtype: 'Data', fieldname: 'refund_reference', label: __('Refund Check Number')},
				);
			} else {
				const rows = plan.lines.filter((l) => l.amount).map((l) =>
					`<tr><td>${escape(l.label)}</td><td class="text-right">${fmt(l.amount)}</td></tr>`).join('');
				fields.push({fieldtype: 'HTML', options: `<table class="table table-sm">${rows}
					<tr><th>${__('Refund')}</th><th class="text-right">${fmt(plan.total)}</th></tr></table>`});
			}
			(plan.notes || []).forEach((note) => fields.push({fieldtype: 'HTML',
				options: `<p class="text-muted">${escape(note)}</p>`}));
			_resolveDispositionReturn(frm, order, title,
				'ffl_core.api.return_in_transit.resolve_returned_unit_refund', fields);
		},
	});
}

function _resolveDispositionReturn(frm, order, title, method, fields) {
	const disposition = frm.doc.name;
	const escape = frappe.utils.escape_html;
	const orderLink = frappe.utils.get_form_link(order.doctype, order.name, true, escape(order.name));
	const dialog = new frappe.ui.Dialog({
		title,
		fields: [
			{fieldtype: 'HTML', options: __('Serial {0} is held for {1}.', [escape(frm.doc.serial), orderLink])},
			...fields,
		],
		primary_action_label: title,
		primary_action(values) {
			frappe.call({
				method,
				args: {disposition, ...values},
				btn: dialog.get_primary_btn(),
				freeze: true,
				callback(r) {
					const m = r.message || {};
					if (!m.ok) return;
					dialog.hide();
					if (m.next_step) frappe.msgprint(escape(m.next_step), title);
					if (frm.doc.name === disposition) frm.reload_doc();
				},
			});
		},
	});
	dialog.show();
}

function _openAtfLookupDialog(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Lookup Destination FFL via ATF EZ Check'),
		size: 'small',
		fields: [
			{
				fieldtype: 'Data',
				fieldname: 'ffl_number',
				label: __('FFL Number'),
				reqd: 1,
				description: __('Format: 1-99-999-99-9X-99999; hyphens are optional.'),
			},
		],
		primary_action_label: __('Lookup & Use'),
		primary_action(values) {
			const num = (values.ffl_number || '').trim();
			if (!num) return;
			frappe.call({
				method: 'ffl_integrations.atf.ez_check.lookup_and_create',
				args: { ffl_number: num },
				freeze: true,
				freeze_message: __('Verifying with ATF EZ Check…'),
				callback(r) {
					const m = r.message || {};
					if (!m.ok || !m.name) return;
					d.hide();
					frappe.show_alert({
						message: __('Saved {0} · {1}', [m.name, m.licensee_name || m.status]),
						indicator: m.status === 'Verified' ? 'green' : 'orange',
					});
					frm.set_value('destination_ffl', m.name);
				},
			});
		},
	});
	d.show();
	setTimeout(() => d.fields_dict.ffl_number.input?.focus(), 60);
}
