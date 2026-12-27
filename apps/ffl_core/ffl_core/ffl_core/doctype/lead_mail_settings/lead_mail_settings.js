// Try on a mail: whom a received customer mail would go to under Who handles what, as the table stands on
// screen (saved or not). Nothing is assigned (ffl_core.api.crm.try_mail_route).
frappe.ui.form.on("Lead Mail Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Try on a mail"), () => ffl_try_mail_route(frm));
	},
});

function ffl_try_mail_route(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Try on a mail"),
		fields: [
			{
				fieldname: "communication",
				fieldtype: "Link",
				options: "Communication",
				label: __("Mail"),
				reqd: 1,
				get_query: () => ({
					filters: {
						sent_or_received: "Received",
						communication_medium: "Email",
						reference_doctype: ["in", ["CRM Lead", "CRM Deal"]],
					},
				}),
			},
			{ fieldname: "result", fieldtype: "HTML" },
		],
		primary_action_label: __("Try"),
		primary_action(values) {
			const staff = (frm.doc.crm_mail_handlers || [])
				.filter((r) => r.user)
				.map((r) => ({ user: r.user, handles: r.handles || "" }));
			const box = d.fields_dict.result.$wrapper;
			box.html(`<p class="text-muted">${__("Asking the AI…")}</p>`);
			frappe
				.call({
					method: "ffl_core.api.crm.try_mail_route",
					args: { communication: values.communication, staff },
				})
				.then((r) => box.html(ffl_route_result(r.message)))
				.catch(() => box.html(""));
		},
	});
	d.show();
}

function ffl_route_result(out) {
	const e = frappe.utils.escape_html;
	const lines = [`<p class="text-muted">${e(out.subject || "")}</p>`];
	if (out.user) {
		lines.push(`<p><b>${e(out.user_name || out.user)}</b></p>`);
	} else if (!out.answered) {
		lines.push(`<p>${__("The AI did not answer. The mail would go to {0}.", [`<b>${e(out.unclaimed_name || __("nobody"))}</b>`])}</p>`);
	} else {
		lines.push(`<p>${__("No one fits. The mail would go to {0}.", [`<b>${e(out.unclaimed_name || __("nobody"))}</b>`])}</p>`);
	}
	if (out.reason) lines.push(`<p>${e(out.reason)}</p>`);
	return lines.join("");
}
