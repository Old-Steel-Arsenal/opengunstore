// The dates default to last month: this month is a half-finished period that looks finished.
frappe.query_reports["GunBroker Cash Basis Adjustments"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "period_start",
			label: __("Period Start"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.add_months(frappe.datetime.month_start(), -1),
		},
		{
			fieldname: "period_end",
			label: __("Period End"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.add_days(frappe.datetime.month_start(), -1),
		},
	],
	formatter(value, row, column, data, default_formatter) {
		// An amount the line does not have stays blank: Frappe would print $ 0.00.
		if (value === undefined) return "";
		value = default_formatter(value, row, column, data);
		if (!data) return value;
		if (data.row_kind === "section") {
			return `<span style="font-weight:700">${value}</span>`;
		}
		if (data.row_kind === "subtotal") {
			return `<span style="font-weight:600">${value}</span>`;
		}
		// A short or over payment: the check and the invoice disagree, and items 5 and 7 follow the check.
		if (column.fieldname === "difference" && Math.abs(data.difference || 0) >= 0.01) {
			return `<span style="color:var(--orange-600);font-weight:600">${value}</span>`;
		}
		return value;
	},
};
