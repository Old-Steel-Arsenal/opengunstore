// Serial No form: this gun's photos (the Item form's photo manager), Correct Serial, Correct Cost and
// the CRM deal it is held for. Reassign Item and Sync with FastBound are in ffl_integrations.

frappe.ui.form.on('Serial No', {
	refresh(frm) {
		_renderImages(frm);
		_addCorrectSerialButton(frm);
		_addCorrectCostButton(frm);
		_showDealHold(frm);
	},

	image: _renderImages,
	image_gallery: _renderImages,
});

// Managers, for a gun in stock. The dialogs are in ffl_core.bundle.js; the server checks again.
function _addCorrectSerialButton(frm) {
	const g = window.gunstore;
	if (!g || !g.correctSerialDialog || !g.canCorrectSerial) return;
	if (frm.is_new() || !g.canCorrectSerial()) return;
	if ((frm.doc.status || '') !== 'Active') return;
	frm.add_custom_button(__('Correct Serial'), () => {
		g.correctSerialDialog(frm.doc.name, { onDone: () => frm.reload_doc() });
	}, __('Actions'));
}

function _addCorrectCostButton(frm) {
	const g = window.gunstore;
	if (!g || !g.correctCostDialog || !g.canCorrectSerial) return;
	if (frm.is_new() || !g.canCorrectSerial()) return;
	if ((frm.doc.status || '') !== 'Active') return;
	if (frm.doc.is_consignment || frm.doc.is_transfer_gun) return;  // someone else's gun, never ours to revalue
	frm.add_custom_button(__('Correct Cost'), () => {
		g.correctCostDialog({
			item_code: frm.doc.item_code,
			serial: frm.doc.name,
			onDone: () => frm.reload_doc(),
		});
	}, __('Actions'));
}

function _renderImages(frm) {
	const g = window.gunstore;
	if (!g) return;
	if (g.customizeImageGalleryGrid) g.customizeImageGalleryGrid(frm);
	if (g.renderPhotoManager) g.renderPhotoManager(frm, { sectionField: 'ffl_media_section' });
}

// A gun held for a CRM deal (ffl_core/crm/holds.py): who for and until when, linked to the deal.
// Released on the Deal page or at the counter, so no button here.
function _showDealHold(frm) {
	if (frm.is_new() || (frm.doc.status || '') !== 'Active') return;
	// The endpoint's own roles (COUNTER_ROLES): anyone else would get a permission pop-up.
	if (!frappe.user.has_role(['Sales User', 'Sales Manager', 'Stock Manager', 'System Manager'])) return;
	frappe.xcall('ffl_core.api.crm.serial_hold', { serial: frm.doc.name }).then((r) => {
		const h = r && r.hold;
		if (!h || frm.doc.name !== h.serial) return;
		const esc = frappe.utils.escape_html;
		const deal = `<a href="/open-crm/deals/${encodeURIComponent(h.deal)}">${esc(h.deal)}</a>`;
		frm.set_intro(__('Held for deal {0} ({1}) until {2}.', [deal, esc(h.customer_name || ''), esc(h.expires_label)]), 'orange');
	}).catch(() => { /* no counter role: nothing to show */ });
}
