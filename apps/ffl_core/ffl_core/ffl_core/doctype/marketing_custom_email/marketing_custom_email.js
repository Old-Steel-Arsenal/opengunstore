// Marketing Custom Email: saved, it goes back to Marketing Settings (read again, not from the cache: the
// save may have restarted its row), where its mode is set.
frappe.ui.form.on('Marketing Custom Email', {
	after_save: function () {
		frappe.model.remove_from_locals('Marketing Settings', 'Marketing Settings');
		frappe.set_route('Form', 'Marketing Settings');
	},
});
