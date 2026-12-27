// The colour rules are plain functions, exported at the bottom for the Node tests.

// Red: money unaccounted for. Orange: a month boundary. Green: done.
const GBSR_STATUS_COLOUR = {
	matched: "var(--green-600)",
	amount: "var(--red-600)",
	missing_in_pos: "var(--red-600)",
	missing_on_statement: "var(--red-600)",
	timing: "var(--orange-600)",
};

// Both sides of a fee comparison come from the same order, so a journal that never posted, or was
// reversed, still reads Matched on the amounts. Anything but "posted" is red; "posted" stays plain.
const GBSR_ACCRUAL_ALARM = new Set(["none", "cancelled", "reversed"]);

function gbsr_status_colour(status) {
	return GBSR_STATUS_COLOUR[status] || "";
}

function gbsr_accrual_colour(state) {
	return GBSR_ACCRUAL_ALARM.has(state) ? "var(--red-600)" : "";
}

function gbsr_cell_colour(fieldname, data) {
	if (!data) return "";
	if (fieldname === "status_label") return gbsr_status_colour(data.status);
	if (fieldname === "accrual") return gbsr_accrual_colour(data.accrual);
	return "";
}

function gbsr_emphasise(value, colour) {
	if (!colour) return value;
	return `<span style="color:${colour};font-weight:600">${value}</span>`;
}

if (typeof frappe !== "undefined") {
	frappe.query_reports["GunBroker Statement Reconciliation"] = {
		filters: [
			{
				fieldname: "statement_type",
				label: __("Statement"),
				fieldtype: "Select",
				options: ["Fee Statement", "Sales Tax Statement"].join("\n"),
				default: "Fee Statement",
				reqd: 1,
			},
			{
				fieldname: "from_date",
				label: __("Statement Period From"),
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.add_months(frappe.datetime.month_start(), -1),
			},
			{
				fieldname: "to_date",
				label: __("Statement Period To"),
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.add_days(frappe.datetime.month_start(), -1),
			},
			{
				fieldname: "statement_file",
				label: __("Statement File (CSV)"),
				fieldtype: "Attach",
				mandatory: 1, // until a table is pasted: the report does not run without a statement
			},
			{
				fieldname: "statement_text",
				label: __("Or paste the table"),
				fieldtype: "Small Text",
				on_change(report) {
					report.get_filter("statement_file").df.mandatory = !report.get_filter_value("statement_text");
					report.refresh(true);
				},
			},
		],
		formatter(value, row, column, data, default_formatter) {
			value = default_formatter(value, row, column, data);
			return gbsr_emphasise(value, gbsr_cell_colour(column.fieldname, data));
		},
	};
}

if (typeof module !== "undefined" && module.exports) {
	module.exports = {
		GBSR_ACCRUAL_ALARM,
		gbsr_status_colour,
		gbsr_accrual_colour,
		gbsr_cell_colour,
		gbsr_emphasise,
	};
}
