// FFL Disposition. The type list is the doctype's own options: the server saves no other
// type, so FastBound's DisposeType list is not offered here.

// Disposition types whose destination_ffl field is shown (and required).
// Kept in sync with the JSON depends_on / mandatory_depends_on so the
// Lookup-FFL button shows up exactly when the field does.
const FFL_DISPOSITION_DESTINATION_TYPES = new Set([
	'FFL Transfer', 'Dealer Transfer', 'Return',
]);

// Who sees "Return in Transit": api/return_in_transit's RETURN_IN_TRANSIT_ROLES (a
// test asserts the two lists still match; the server re-checks).
const FFL_DISPOSITION_RETURN_ROLES = ['Sales Manager', 'Stock Manager', 'System Manager'];

// Types this system sends to FastBound itself: the mirror of
// ffl_integrations.fastbound.client.PUSHABLE_DISPOSITION_TYPES (a test compares the two; the server
// checks again). The others are 4473 dispositions, which FastBound's own form records.
const FFL_DISPOSITION_PUSHABLE_TYPES = new Set([
	'Dealer Transfer', 'FFL Transfer', 'Return', 'Scrap', 'Destroyed',
]);

// Retail Sale is filtered out for NEW docs without a fastbound_id; the
// webhook-imported ones (4473 flow) keep it visible.
function _filterDispositionTypes(types, frm) {
	const isManualNew = frm.doc.__islocal && !frm.doc.fastbound_id;
	const filtered = types.filter((t) => t !== 'Retail Sale' || !isManualNew);
	// Keep an already-stored value selectable even if it's no longer in the
	// filtered list (e.g. webhook-imported Retail Sale).
	const cur = frm.doc.disposition_type;
	if (cur && !filtered.includes(cur)) filtered.unshift(cur);
	return filtered;
}

frappe.ui.form.on('FFL Disposition', {
	refresh(frm) {
		// The blank first option stays: without it Frappe picks the first type for the person.
		const staticOptions = (frm.fields_dict.disposition_type?.df?.options || '').split('\n');
		if (staticOptions.length > 1) {
			const filteredStatic = _filterDispositionTypes(staticOptions, frm);
			frm.set_df_property('disposition_type', 'options', filteredStatic.join('\n'));
			frm.refresh_field('disposition_type');
		}

		// Files the dealer's license and picks it as the destination: for a draft.
		if (!frm.doc.docstatus && FFL_DISPOSITION_DESTINATION_TYPES.has(frm.doc.disposition_type)) {
			frm.add_custom_button(__('Lookup FFL via ATF'), () => {
				_openAtfLookupDialog(frm);
			});
		}

		// Only when it failed: submitted, no fastbound_id, and a type we send. The daily check retries too.
		if (frm.doc.docstatus === 1 && !frm.doc.fastbound_id
				&& FFL_DISPOSITION_PUSHABLE_TYPES.has(frm.doc.disposition_type)) {
			frm.add_custom_button(__('Retry FastBound'), () => {
				frappe.call({
					method: 'ffl_integrations.fastbound.reconcile.retry_disposition_push',
					args: { name: frm.doc.name },
					freeze: true,
					freeze_message: __('Sending to FastBound…'),
					callback(r) {
						const m = r.message || {};
						frappe.show_alert({
							message: m.ok
								? __('In the FastBound bound book now.')
								: __('FastBound refused it again: {0}', [m.fastbound_sync_error || __('no reason given')]),
							indicator: m.ok ? 'green' : 'red',
						}, 10);
						frm.reload_doc();
					},
				});
			});
		}

		// The carrier brought a shipped gun back: a submitted transfer whose own Stock Entry took it out.
		// The server (api/return_in_transit) checks again and says what to do when it refuses.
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
						? __('Cancel {0} and hold {1} for {2}? Only if the carrier brought the gun back before the dealer took it in.',
							[...names, escape(channelOrder.name)])
						: __('Cancel {0} and put {1} back in stock? Only if the carrier brought the gun back before the dealer took it in.', names),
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
						description: __('Change the tracking number on the sales channel too.')},
					{fieldtype: 'Data', fieldname: 'carrier', label: __('Carrier')},
				]));
			frm.add_custom_button(__('Resolve Refund'), () => _openDispositionRefund(frm, channelOrder));
		}
	},

	disposition_type(frm) {
		const needsButton = FFL_DISPOSITION_DESTINATION_TYPES.has(frm.doc.disposition_type);
		const existing = frm.custom_buttons && frm.custom_buttons[__('Lookup FFL via ATF')];
		if (needsButton && !existing) {
			frm.add_custom_button(__('Lookup FFL via ATF'), () => _openAtfLookupDialog(frm));
		} else if (!needsButton && existing) {
			frm.remove_custom_button(__('Lookup FFL via ATF'));
		}
	},

	item(frm) {
		// Offer the picked Item's serials in stock. The previous Item's serial is cleared first: left
		// there, the wrong gun would be disposed of.
		const ctrl = frm.fields_dict.serial;
		if (!ctrl) return;
		if (frm.doc.serial) {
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
		title: __('Lookup FFL via ATF'),
		size: 'small',
		fields: [
			{
				fieldtype: 'Data',
				fieldname: 'ffl_number',
				label: __('FFL Number'),
				reqd: 1,
				placeholder: '1-99-999-99-9X-99999',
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
				freeze_message: __('Checking with the ATF…'),
				callback(r) {
					const m = r.message || {};
					if (!m.ok || !m.name) return;
					d.hide();
					frappe.show_alert({
						message: __('Saved {0}, {1}', [m.name, frappe.utils.escape_html(m.licensee_name || m.status)]),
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
