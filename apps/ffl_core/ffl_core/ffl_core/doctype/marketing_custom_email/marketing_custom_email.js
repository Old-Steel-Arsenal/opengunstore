// Marketing Custom Email: saved, it goes back to Marketing Settings, where its mode is set.
frappe.ui.form.on('Marketing Custom Email', {
	after_save: function () { frappe.set_route('Form', 'Marketing Settings'); },
});
