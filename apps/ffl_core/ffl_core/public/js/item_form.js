// Item form: fill it from the RSR catalog (a scan box on a new Item, "Scan UPC / RSR" on a saved one,
// where only empty fields are filled), the stock and cost corrections, Force Delete and the photo manager.

frappe.ui.form.on('Item', {
	refresh(frm) {
		const ACTIONS = __('Actions');
		const saved = !frm.is_new();
		toggleScanBanner(frm, !saved && !frm.doc.item_code);

		// Serial-tracked items go through Receive Goods, so each unit gets its own Serial No.
		if (saved && frm.doc.is_stock_item && !frm.doc.has_serial_no && !frm.doc.has_variants) {
			frm.add_custom_button(__('Add Stock'), () => openAddStockDialog(frm), ACTIONS);
			frm.add_custom_button(__('Adjust Quantity'), () => openAdjustQtyDialog(frm), ACTIONS);
		}

		// The server (ffl_core.api.cost_correction) checks every one of these again.
		if (saved && frm.doc.is_firearm && frm.doc.has_serial_no &&
			(frappe.user.has_role('Stock Manager') || frappe.user.has_role('System Manager'))) {
			frm.add_custom_button(__('Correct Cost'), () => openCorrectCostDialog(frm), ACTIONS);
		}

		if (saved) frm.add_custom_button(__('Scan UPC / RSR'), () => openScanDialog(frm), ACTIONS);

		if (saved && frappe.user.has_role('System Manager')) {
			frm.add_custom_button(__('Force Delete'), () => {
				if (typeof window.gunStoreForceDeleteItems === 'function') {
					window.gunStoreForceDeleteItems([frm.doc.name]);
				}
			}, ACTIONS);
		}
		// Photo manager at the very top of the form (multi-upload, order, featured).
		window.gunstore.renderPhotoManager(frm, { batchRoute: !!frm.doc.has_serial_no });
		window.gunstore.customizeImageGalleryGrid(frm);
	},

	// A photo added with the standard image widget shows in the gallery at once (the server
	// adds it on save too), never as the featured one.
	image(frm) {
		const img = (frm.doc.image || '').trim();
		if (!img) return;
		const exists = (frm.doc.image_gallery || [])
			.some((r) => (r.image || '').trim() === img);
		if (exists) return;
		frm.add_child('image_gallery', { image: img, is_primary: 0 });
		frm.refresh_field('image_gallery');
		window.gunstore.renderPhotoManager(frm, { batchRoute: !!frm.doc.has_serial_no });
	},
});


// One featured photo: ticking a row clears the others (the server does the same on save).
frappe.ui.form.on('Item Image Gallery', {
	is_primary(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.is_primary) return; // only react when a row is ticked ON
		(frm.doc.image_gallery || []).forEach((r) => {
			if (r.name !== cdn) r.is_primary = 0;
		});
		frm.refresh_field('image_gallery');
	},
});


// --- "Add Stock" dialog (Material Receipt Stock Entry) -------------------

// Pre-fill a stock dialog's warehouse from the first POS Profile of the user's company.
function prefillPosWarehouse(d) {
	const company = frappe.defaults.get_user_default('Company');
	if (!company) return;
	frappe.db.get_list('POS Profile', {
		filters: { company, disabled: 0 },
		fields: ['warehouse'],
		limit: 1,
	}).then((rows) => {
		const wh = rows && rows[0] && rows[0].warehouse;
		if (wh) d.set_value('warehouse', wh);
	});
}

function openAddStockDialog(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Add Stock: {0}', [frm.doc.item_name || frm.doc.name]),
		size: 'small',
		fields: [
			{
				label: __('Quantity'), fieldname: 'qty', fieldtype: 'Float',
				reqd: 1, default: 1,
			},
			{
				label: __('Warehouse'), fieldname: 'warehouse', fieldtype: 'Link',
				options: 'Warehouse', reqd: 1,
				get_query: () => ({ filters: { is_group: 0, disabled: 0 } }),
			},
			{
				label: __('Unit Cost'), fieldname: 'rate', fieldtype: 'Currency',
				default: frm.doc.last_purchase_rate || frm.doc.dealer_price || 0,
			},
			{
				label: __('Remarks'), fieldname: 'remarks', fieldtype: 'Small Text',
			},
		],
		primary_action_label: __('Add to Stock'),
		primary_action(values) {
			frappe.call({
				method: 'ffl_core.api.item_admin.add_stock',
				args: {
					item_code: frm.doc.name,
					qty: values.qty,
					warehouse: values.warehouse,
					rate: values.rate || null,
					remarks: values.remarks || null,
				},
				freeze: true,
				freeze_message: __('Adding stock…'),
				callback: (r) => {
					const m = r.message || {};
					if (!m.ok) return;
					d.hide();
					frappe.show_alert({
						message: __('Added {0} to stock.', [m.qty]),
						indicator: 'green',
					});
					refreshQuantity(frm);
				},
			});
		},
	});

	prefillPosWarehouse(d);

	d.show();
	setTimeout(() => d.fields_dict.qty.input?.focus(), 60);
}


// --- "Adjust Quantity" dialog (Stock Reconciliation) ---------------------

function openAdjustQtyDialog(frm) {
	let typed = false;
	// The count of the chosen warehouse, until the clerk types one.
	const prefillQty = () => {
		if (typed) return;
		const warehouse = d.get_value('warehouse');
		d.set_value('new_qty', null);
		if (!warehouse) return;
		frappe.call({
			method: 'ffl_core.api.item_admin.get_shelf_qty',
			args: { item_code: frm.doc.name, warehouse },
			callback: (r) => {
				if (!typed && d.get_value('warehouse') === warehouse) d.set_value('new_qty', r.message);
			},
		});
	};
	const d = new frappe.ui.Dialog({
		title: __('Adjust Quantity: {0}', [frm.doc.item_name || frm.doc.name]),
		size: 'small',
		fields: [
			{
				label: __('Warehouse'), fieldname: 'warehouse', fieldtype: 'Link',
				options: 'Warehouse', reqd: 1,
				get_query: () => ({ filters: { is_group: 0, disabled: 0 } }),
				onchange: prefillQty,
			},
			{
				label: __('Set Quantity To'), fieldname: 'new_qty', fieldtype: 'Float',
				reqd: 1,
				description: __('The number in this warehouse now. Register sales are already allowed for, so do not add them back.'),
			},
			{
				label: __('Reason'), fieldname: 'reason', fieldtype: 'Small Text',
				reqd: 1,
			},
		],
		primary_action_label: __('Update Quantity'),
		primary_action(values) {
			frappe.call({
				method: 'ffl_core.api.item_admin.set_stock',
				args: {
					item_code: frm.doc.name,
					new_qty: values.new_qty,
					warehouse: values.warehouse,
					reason: values.reason,
				},
				freeze: true,
				freeze_message: __('Adjusting…'),
				callback: (r) => {
					const m = r.message || {};
					if (!m.ok) return;
					d.hide();
					const sign = m.delta > 0 ? '+' : '';
					frappe.show_alert({
						message: __('Quantity set to {0} ({1}{2}).', [m.new_qty, sign, m.delta]),
						indicator: 'green',
					});
					refreshQuantity(frm);
				},
			});
		},
	});

	d.fields_dict.new_qty.$input.on('input', (e) => { typed = !!e.target.value.trim(); });
	prefillPosWarehouse(d);

	d.show();
	setTimeout(() => d.fields_dict.new_qty.input?.focus(), 60);
}


// The dialog is in ffl_core.bundle.js: the Serial No form and the Firearms In Stock report open it too.
function openCorrectCostDialog(frm) {
	const g = window.gunstore;
	if (!g || !g.correctCostDialog) return;
	g.correctCostDialog({ item_code: frm.doc.name, onDone: () => frm.reload_doc() });
}


// The Quantity field after a stock change, without reloading a form that may have unsaved edits.
function refreshQuantity(frm) {
	frappe.call({
		method: 'ffl_core.api.item_admin.get_item_stock',
		args: { item_codes: JSON.stringify([frm.doc.name]) },
		callback: (r) => {
			frm.doc.actual_qty = Number((r.message || {})[frm.doc.name] || 0);
			frm.refresh_field('actual_qty');
		},
	});
}


// --- Inline scan banner (the primary new-item flow) ------------------------

function toggleScanBanner(frm, show) {
	if (!show && frm._scanBanner) {
		frm._scanBanner.remove();
		frm._scanBanner = null;
	}
	if (!show || frm._scanBanner) return;

	const $banner = $(`
		<div class="rsr-quick-add" style="padding: 12px var(--padding-md, 15px); border-bottom: 1px solid var(--border-color)">
			<label class="control-label" for="rsr-scan-input">${__('Scan UPC / RSR Stock # / MFG #')}</label>
			<input type="text" id="rsr-scan-input" class="form-control rsr-scan-input" autocomplete="off" spellcheck="false">
			<div class="rsr-scan-results" style="margin-top:8px"></div>
		</div>
	`);
	frm._scanBanner = $banner;

	const $target = frm.layout.wrapper.find('.form-layout, .form-tabs-list').first();
	if ($target.length) {
		$target.before($banner);
	} else {
		frm.layout.wrapper.prepend($banner);
	}

	const $input = $banner.find('.rsr-scan-input');
	const $results = $banner.find('.rsr-scan-results');
	window.gunstore.wireRsrScan($input, $results, {
		cardSize: {thumb: 72, name: 13, meta: 12},
		noMatchHtml: (q) => `<p class="text-muted" style="margin:0">${
			__('Not in the RSR catalog: {0}.', [frappe.utils.escape_html(q)])}</p>`,
		onApply: (m) => {
			applyDefaults(frm, m.defaults || {}, m.rsr || {});
			toggleScanBanner(frm, false);
			frappe.show_alert({ message: __('Filled from RSR: {0}', [m.rsr?.rsr_stock_number || '']), indicator: 'green' });
		},
	});

	setTimeout(() => $input.focus(), 100);
}

// --- Modal dialog (re-scan path for saved items) --------------------------

function openScanDialog(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Scan UPC / RSR'),
		size: 'small',
		fields: [
			{
				fieldtype: 'Data',
				fieldname: 'scan',
				label: __('UPC / RSR Stock # / MFG #'),
				reqd: 1,
			},
			{ fieldtype: 'HTML', fieldname: 'preview' },
		],
		primary_action_label: __('Apply to Form'),
		primary_action() {
			const v = (d.get_value('scan') || '').trim();
			if (!v) return;
			if (ffl.FirearmItemPicker.catalogOff()) {
				d.fields_dict.preview.$wrapper.html(ffl.capabilities.notice('catalog'));
				return;
			}
			frappe.call({
				method: 'ffl_integrations.rsr.promote.lookup_for_item_form',
				args: { scan: v },
				callback: (r) => {
					const m = r.message || {};
					if (!m.found) {
						frappe.show_alert({ message: __('Not in the RSR catalog: {0}.', [frappe.utils.escape_html(v)]), indicator: 'orange' });
						return;
					}
					applyDefaults(frm, m.defaults || {}, m.rsr || {});
					d.hide();
					frappe.show_alert({
						message: __('Filled from RSR: {0}', [m.rsr?.rsr_stock_number || v]),
						indicator: 'green',
					});
				},
			});
		},
	});
	d.fields_dict.scan.df.change = () => livePreview(d);
	d.fields_dict.scan.df.onchange = () => livePreview(d);
	d.show();
	setTimeout(() => d.fields_dict.scan.input?.focus(), 50);
}

function livePreview(d) {
	const $p = d.fields_dict.preview.$wrapper;
	const v = (d.get_value('scan') || '').trim();
	if (ffl.FirearmItemPicker.catalogOff()) { $p.html(ffl.capabilities.notice('catalog')); return; }
	if (v.length < 3) { $p.empty(); return; }
	frappe.call({
		method: 'ffl_integrations.rsr.promote.lookup_for_item_form',
		args: { scan: v },
		callback: (r) => {
			const m = r.message || {};
			if (!m.found) {
				$p.html(`<p class="text-muted">${__('No match.')}</p>`);
				return;
			}
			const $card = $(window.gunstore.renderRsrCard(m.rsr || {}, m.defaults || {},
				{thumb: 80, name: 13, meta: 12})).css({marginTop: '8px'});
			$p.empty().append($card);
		},
	});
}


function applyDefaults(frm, defaults, rsr) {
	window.gunstore.applyRsrToDoc(frm, defaults, rsr, {overwriteNonEmpty: frm.is_new()});
}
