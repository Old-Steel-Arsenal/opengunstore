// A day whose count was far enough off to need a reason is red.
frappe.query_reports["Cash Drawer Weekly"] = {
	filters: [
		{
			fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "from_date", label: __("From"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -6),
		},
		{ fieldname: "to_date", label: __("To"), fieldtype: "Date", reqd: 1, default: frappe.datetime.get_today() },
	],
	formatter(value, row, column, data, default_formatter) {
		// An amount the line does not have stays blank: Frappe would print $ 0.00.
		if (value === undefined) return "";
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (column.fieldname === "day" && data.row_kind === "day") value = frappe.datetime.str_to_user(data.day);
		if (data.row_kind === "check") {
			// The amount of a check line sits in a far column: show it beside its label too.
			const amount = column.fieldname === "day" && data.closing_gl !== undefined
				? `<span class="float-right">${format_currency(data.closing_gl)}</span>` : "";
			return `<span style="font-weight:600">${value}${amount}</span>`;
		}
		if (data.flagged && ["variance", "reason", "day"].includes(column.fieldname)) {
			return `<span style="color:var(--red-600);font-weight:600">${value}</span>`;
		}
		return value;
	},
};
