// "Reconcile to FastBound" on FFL Acquisition and FFL Disposition: the bound book already has this gun's entry, so
// the record is linked to it instead of being sent again. The server (fastbound/reconcile) checks everything.
(function () {
	// Mirrors of ffl_core.roles.STOCK_ROLES and fastbound.tasks.NOT_IN_BOOK_PREFIX (a test compares them).
	const LINK_ROLES = ['Stock Manager', 'System Manager'];
	const NOT_IN_BOOK = '[NOT A&D]';  // ui-text: ok, a stored mark

	function openLinkDialog(frm) {
		const dialog = new frappe.ui.Dialog({
			title: __('Reconcile to FastBound'),
			size: 'small',
			fields: [{
				fieldname: 'fastbound_ref', fieldtype: 'Data', label: __('FastBound Item Number'), reqd: 1,
				description: __('With its leading zeros, as FastBound shows it.'),
			}],
			primary_action_label: __('Link'),
			primary_action(values) {
				frappe.call({
					method: 'ffl_integrations.fastbound.reconcile.reconcile_record_to_fastbound',
					args: { doctype: frm.doctype, name: frm.doc.name, fastbound_ref: values.fastbound_ref },
					freeze: true,
					callback(r) {
						const m = r.message || {};
						if (!m.ok) return;
						dialog.hide();
						frappe.show_alert({
							message: __('Linked to FastBound item #{0}.', [frappe.utils.escape_html(m.fb_item_number || values.fastbound_ref)]),
							indicator: 'green',
						});
						frm.reload_doc();
					},
				});
			},
		});
		dialog.show();
	}

	function refresh(frm) {
		const error = frm.doc.fastbound_sync_error || '';
		if (frm.doc.docstatus !== 1 || frm.doc.fastbound_id || !error || error.startsWith(NOT_IN_BOOK)) return;
		if (!frappe.user.has_role(LINK_ROLES)) return;
		frm.add_custom_button(__('Reconcile to FastBound'), () => openLinkDialog(frm), __('Actions'));
	}

	['FFL Acquisition', 'FFL Disposition'].forEach((doctype) => frappe.ui.form.on(doctype, { refresh }));
})();
