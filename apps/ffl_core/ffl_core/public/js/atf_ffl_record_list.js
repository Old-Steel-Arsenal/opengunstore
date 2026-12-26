// ATF FFL Record list: the one way in is a lookup by FFL number (ffl_integrations.atf.ez_check), so the
// address comes from the ATF and is not typed.

frappe.listview_settings = frappe.listview_settings || {};
frappe.listview_settings['ATF FFL Record'] = Object.assign({}, frappe.listview_settings['ATF FFL Record'], {
	hide_name_column: true,   // the ID is the FFL number, a column of its own
	onload(listview) {
		listview.column_max_widths.licensee_name = 280;
	},
	// Frappe puts its own "Add" button back on every refresh.
	refresh(listview) {
		listview.page.set_primary_action(__('Lookup by FFL #'), () => openLookupDialog(listview));
	},
});

function openLookupDialog(listview) {
	const d = new frappe.ui.Dialog({
		title: __('Lookup FFL Record'),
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
		primary_action_label: __('Lookup & Save'),
		primary_action(values) {
			const num = (values.ffl_number || '').trim();
			if (!num) return;
			frappe.call({
				method: 'ffl_integrations.atf.ez_check.lookup_and_create',
				args: { ffl_number: num },
				freeze: true,
				freeze_message: __('Checking with the ATF…'),
				callback: (r) => {
					const m = r.message || {};
					if (!m.ok) return;
					d.hide();
					frappe.show_alert({
						message: __('Saved {0}, {1}', [m.name, frappe.utils.escape_html(m.licensee_name || m.status)]),
						indicator: m.status === 'Verified' ? 'green' : 'orange',
					});
					if (listview && listview.refresh) listview.refresh();
				},
			});
		},
	});
	d.show();
	setTimeout(() => d.fields_dict.ffl_number.input?.focus(), 60);
}
