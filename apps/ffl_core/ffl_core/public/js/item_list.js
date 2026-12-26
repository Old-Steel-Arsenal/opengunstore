// Item list: room for the whole item name, a small photo before it, and bulk Force Delete.

frappe.listview_settings = frappe.listview_settings || {};
frappe.listview_settings['Item'] = frappe.listview_settings['Item'] || {};

// The photo is not a column of its own, so its field is asked for here.
frappe.listview_settings['Item'].add_fields = (frappe.listview_settings['Item'].add_fields || [])
	.concat(['image']);
frappe.listview_settings['Item'].formatters = Object.assign({}, frappe.listview_settings['Item'].formatters, {
	actual_qty: (value) => String(flt(value, 3)),
});

const _origOnload = frappe.listview_settings['Item'].onload;

frappe.listview_settings['Item'].onload = function (listview) {
	if (typeof _origOnload === 'function') {
		try { _origOnload(listview); } catch (e) { /* keep going */ }
	}

	// ERPNext's Item Type and Purpose columns squeeze the name to a few letters. Someone who picked
	// their own columns keeps them.
	if (!(listview.list_view_settings && listview.list_view_settings.fields)) {
		listview.columns = listview.columns.filter((c) => !c.df || !['is_fixed_asset', 'is_sales_item'].includes(c.df.fieldname));
		listview.column_max_widths.item_name = 300;
	}

	if (frappe.user.has_role('System Manager')) {
		listview.page.add_actions_menu_item(__('Force Delete'), () => {
			const codes = listview.get_checked_items().map((d) => d.name);
			if (!codes.length) {
				frappe.show_alert({ message: __('Select one or more items first.'), indicator: 'orange' });
				return;
			}
			if (typeof window.gunStoreForceDeleteItems === 'function') {
				window.gunStoreForceDeleteItems(codes);
			} else {
				frappe.msgprint(__('Force Delete did not load. Refresh the page.'));
			}
		}, true);
	}
};

// Frappe calls this on every list refresh (first load, filter, pagination, sort).
const _origRefresh = frappe.listview_settings['Item'].refresh;
frappe.listview_settings['Item'].refresh = function (listview) {
	if (typeof _origRefresh === 'function') {
		try { _origRefresh(listview); } catch (e) { /* keep going */ }
	}
	addThumbs(listview);
};

function addThumbs(listview) {
	const docs = listview.data || [];
	if (!docs.some((d) => d.image)) return;
	listview.$result.find('.list-row:not([data-img-decorated])').each(function () {
		const $row = $(this).attr('data-img-decorated', '1');
		const code = $row.find('.list-row-checkbox').attr('data-name');
		const doc = docs.find((d) => d.name === code);
		const $box = $('<span class="gunstore-row-thumb" style="flex:none; width:32px; height:32px; margin-right:8px"></span>');
		if (doc && doc.image) {
			$('<img alt="" loading="lazy" style="width:100%; height:100%; object-fit:cover; border-radius:var(--border-radius-sm)">')
				.attr('src', doc.image).on('error', function () { $(this).remove(); }).appendTo($box);
		}
		$row.find('.list-subject .select-like').first().after($box);
	});
}
