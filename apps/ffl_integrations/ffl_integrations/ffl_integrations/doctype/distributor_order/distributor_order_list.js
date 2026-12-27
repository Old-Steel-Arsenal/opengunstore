// Distributor Order list.
frappe.listview_settings['Distributor Order'] = {
	// Frappe empties a Link filter that names a disabled record. A distributor that was switched off still has
	// orders, and the Distributors page links to them.
	onload(listview) {
		const box = listview.page.fields_dict.distributor;
		if (box) box.df.ignore_link_validation = true;
	},
};
