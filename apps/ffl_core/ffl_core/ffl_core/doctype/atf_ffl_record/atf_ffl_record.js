// ATF FFL Record form: make the dealer a Customer or a Supplier with this license. One that has this FFL
// number already is opened instead.

frappe.ui.form.on('ATF FFL Record', {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__('Create Dealer Customer'),
			() => createParty(frm, 'Customer'), __('Create'));
		frm.add_custom_button(__('Create Supplier'),
			() => createParty(frm, 'Supplier'), __('Create'));
	},
});

function createParty(frm, partyType) {
	frappe.call({
		method: 'ffl_core.api.atf_link.create_party_from_atf',
		args: { record: frm.doc.name, party_type: partyType },
		freeze: true,
		freeze_message: __('Creating {0}…', [__(partyType)]),
		callback(r) {
			if (!(r.message && r.message.name)) return;
			frappe.show_alert({
				message: r.message.created
					? __('{0} {1} created.', [__(partyType), r.message.name])
					: __('Opened {0} {1}, which already has this FFL.',
						[__(partyType), r.message.name]),
				indicator: r.message.created ? 'green' : 'orange',
			}, 6);
			frappe.set_route('Form', partyType, r.message.name);
		},
	});
}
