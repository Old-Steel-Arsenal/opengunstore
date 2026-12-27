frappe.query_reports["Hand-Asserted 4473 Dispositions"] = {
	formatter(value, row, column, data, default_formatter) {
		const html = default_formatter(value, row, column, data);
		return column.fieldname === "creation" ? html.replace(/(:\d\d):\d\d/, "$1") : html; // no seconds
	},
};
