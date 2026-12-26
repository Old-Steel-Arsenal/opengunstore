// Serial No list: the whole serial number shows, the FastBound id does not, and a way to the
// upload-by-serial page. ERPNext's own settings for this list are extended, not replaced.
(function () {
	const prev = frappe.listview_settings['Serial No'] || {};
	const prevOnload = prev.onload;
	frappe.listview_settings['Serial No'] = Object.assign(prev, {
		onload(listview) {
			if (prevOnload) prevOnload(listview);
			if (!(listview.list_view_settings && listview.list_view_settings.fields)) {
				listview.columns = listview.columns.filter((c) => !c.df || c.df.fieldname !== 'fastbound_item_id');
				listview.column_max_widths.name = 170;
			}
			listview.page.add_menu_item(__('Upload photos by serial'), () => frappe.set_route('serial-photos'));
		},
	});
})();
