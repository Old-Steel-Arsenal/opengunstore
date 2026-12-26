// Pending 4473 Orders: filter bar, the NICS state of each row, and the
// manager cleanup for an order nobody ever came back for (DISP-2026-02000).
frappe.query_reports["Pending 4473 Orders"] = {
	filters: [
		{
			fieldname: "nics_status",
			label: __("NICS Status"),
			fieldtype: "Select",
			options: ["", "N/A", "Proceed", "Delayed", "Denied", "Cancelled"].join("\n"),
		},
		{
			fieldname: "check_fastbound",
			label: __("Check FastBound"),
			fieldtype: "Check",
			default: 0,
			description: __("Shows the guns a pending disposition in FastBound still holds. Slow with many guns."),
		},
	],

	onload(report) {
		// Managers only — the same two roles the server gate enforces
		// (fastbound.pos_4473._check_manager_perm). The server is the gate; this
		// just stops everyone else being offered a button that can only end in a
		// PermissionError after they have typed a reason.
		if (!frappe.user.has_role(["Sales Manager", "System Manager"])) return;
		report.page.add_inner_button(__("Clear Abandoned Order…"), () =>
			_p4473_open_cleanup(report));
	},
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname === "nics_status" && data) {
			const theme = { Denied: "red", Delayed: "amber", Proceed: "green" }[data.nics_status];
			if (theme) value = frappe.ui.badge.html({ label: __(data.nics_status), theme });
		}
		// Past the Brady date and still no Proceed: flag the row's date.
		if (column.fieldname === "brady_date" && data && data.brady_date) {
			const past = frappe.datetime.get_diff(frappe.datetime.get_today(), data.brady_date) > 0;
			if (past && data.nics_status === "Delayed") {
				value = `<span style="color:var(--orange-600)">${value}</span>`;
			}
		}
		return value;
	},
};


// Manager cleanup: delete FastBound's leftover pending disposition and the
// draft that has been holding the gun. Deliberately a BUTTON — the scheduled
// watch only ever raises a ToDo, because deleting a bound-book record
// unattended is not something a cron may decide.
function _p4473_open_cleanup(report) {
	const d = new frappe.ui.Dialog({
		title: __("Clear an abandoned 4473 order"),
		fields: [
			{
				fieldtype: "Link",
				fieldname: "invoice_name",
				label: __("POS Invoice"),
				options: "POS Invoice",
				reqd: 1,
				get_query: () => ({ filters: { docstatus: 0 } }),
				description: __("The order is deleted. The POS recycle bin can restore it."),
			},
			{
				fieldtype: "Small Text",
				fieldname: "reason",
				label: __("Reason"),
				reqd: 1,
			},
		],
		primary_action_label: __("Clear order"),
		primary_action(values) {
			frappe.confirm(
				__("Delete order {0} and its guns' pending dispositions in FastBound?", [values.invoice_name]),
				() => {
					frappe.call({
						method: "ffl_integrations.fastbound.pos_4473_recovery.manager_abandon_4473",
						args: { invoice_name: values.invoice_name, reason: values.reason },
						freeze: true,
						freeze_message: __("Clearing the abandoned order…"),
						callback(r) {
							const m = r.message || {};
							if (!m.ok) return;
							d.hide();
							frappe.show_alert({
								message: __("Cleared {0}. {1} deleted in FastBound.", [m.invoice,
									ffl.count((m.deleted || []).length, "pending disposition", "pending dispositions")]),
								indicator: "green",
							}, 7);
							report.refresh();
						},
					});
				},
			);
		},
	});
	d.show();
}
