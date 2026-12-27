// ShipStation Settings client script.
//
// Test Connection checks the V2 API key by listing carriers.

frappe.ui.form.on('ShipStation Settings', {
	refresh(frm) {
		frm.add_custom_button(__('Test Connection'), () => testConnection(frm)).removeClass('btn-default').addClass('btn-primary');
	},
});

function testConnection(frm) {
	frappe.call({
		method: 'ffl_integrations.shipstation.api.test_connection',
		freeze: true,
		freeze_message: __('Contacting ShipStation…'),
		callback(r) {
			if (r.message && r.message.ok) {
				const carriers = ffl.count(r.message.carrier_count, 'carrier', 'carriers');
				frappe.show_alert({
					message: (r.message.sandbox ? __('ShipStation connection OK (sandbox): {0}.', [carriers])
						: __('ShipStation connection OK: {0}.', [carriers])),
					indicator: 'green',
				});
				const whs = r.message.warehouses || [];
				if (whs.length && !frm.doc.ship_from_warehouse_id) {
					// create-shipment requires a ship-from — hand the ids over.
					const rows = whs.map((w) => `<tr><td><code>${frappe.utils.escape_html(w.warehouse_id || '')}</code></td>`
						+ `<td>${frappe.utils.escape_html(w.name || '')}${w.is_default ? ` (${__('default')})` : ''}</td></tr>`).join('');
					frappe.msgprint({
						title: __('Pick a Ship-From Warehouse'),
						message: `<p>${__('Copy one of these into Ship-From Warehouse ID, then save.')}</p>`
							+ `<table class="table table-bordered">${rows}</table>`,
					});
				}
			}
		},
	});
}
