// Inventory Receipts, client side. The server (inventory_receipts.py) owns every
// number and every classification; this file owns the period preset, the tree
// behaviour of the Receipts view (voucher → lines → serial units, with unit
// lists starting collapsed), the flags' colours, and the legend.

(function () {
	if (typeof frappe === "undefined") return;

	// Flag label (as the server writes it into the Flags column) → colour, explanation.
	const FLAGS = {
		"No cost": ["--orange-600", __("No cost is recorded, so stock value and later profit are wrong.")],
		"No A&D": ["--red-600", __("This gun came in with no acquisition record. Check the bound book.")],
	};

	const CLASS_HELP = [
		["Purchase", __("Bought from a supplier or a private seller.")],
		["Trade-in", __("Gun taken in against a sale.")],
		["Consignment", __("Gun received to sell for its owner. Its cost is 0.")],
		["Intake", __("Used-gun intake, a gun brought over from FastBound, or stock added by hand.")],
		["Return", __("Put back in stock by a customer return.")],
		["Adjustment", __("Found in a stock count and added.")],
		["Revaluation", __("Only the cost changed. 0 units, and Cost is the difference.")],
		["Transfer", __("Moved in from another warehouse. Shown with Include transfers.")],
		["Custody", __("A customer's gun held for a transfer. Its cost is 0. Shown with Include custody.")],
	];

	// ---- period preset ----------------------------------------------------

	function ir_preset_range(preset, today) {
		const d = frappe.datetime;
		switch (preset) {
			case "Today":
				return { from: today, to: today };
			case "This Week":
				// Monday, as in the Sales Report (d.week_start() is Sunday on most sites).
				return { from: d.add_days(today, -((d.str_to_obj(today).getDay() + 6) % 7)), to: today };
			case "This Month":
				return { from: d.month_start(), to: today };
			case "Last Month": {
				const first = d.add_months(d.month_start(), -1);
				return { from: first, to: d.add_days(d.month_start(), -1) };
			}
			case "This Quarter":
				return { from: d.quarter_start(), to: today };
			case "Year to Date":
				return { from: d.year_start(), to: today };
			default:
				return null; // Custom → leave from/to alone
		}
	}

	function ir_apply_preset() {
		const range = ir_preset_range(
			frappe.query_report.get_filter_value("period_preset"),
			frappe.datetime.get_today()
		);
		if (!range) return;
		frappe.query_report.set_filter_value({ from_date: range.from, to_date: range.to });
	}

	// A date edit that leaves the range equal to the preset's own range is the
	// preset filling itself in (or a no-op); anything else is a manual edit → Custom.
	// Comparing values instead of guarding with a flag survives Frappe firing
	// on_change asynchronously after a programmatic set_filter_value.
	function ir_revert_to_custom() {
		const qr = frappe.query_report;
		const preset = qr.get_filter_value("period_preset");
		if (preset === "Custom") return;
		const range = ir_preset_range(preset, frappe.datetime.get_today());
		if (range && range.from === qr.get_filter_value("from_date") && range.to === qr.get_filter_value("to_date")) return;
		qr.set_filter_value("period_preset", "Custom");
	}

	function ir_view() {
		return (frappe.query_report && frappe.query_report.get_filter_value("view")) || "Receipts";
	}

	// ---- cell renderers ---------------------------------------------------
	function ir_flags(value) {
		return String(value || "")
			.split(";")
			.map((s) => s.trim())
			.filter(Boolean)
			.map((label) => {
				const [colour, tip] = FLAGS[label] || ["--text-color", ""];
				return `<span title="${frappe.utils.escape_html(tip)}" style="color:var(${colour})">${frappe.utils.escape_html(__(label))}</span>`;
			})
			.join(", ");
	}

	function ir_bold(html) {
		return `<span style="font-weight:600">${html}</span>`;
	}

	function ir_open_legend() {
		const table = (rows) => `<table class="table table-sm">${rows.map(([name, tip]) =>
			`<tr><td style="white-space:nowrap">${__(name)}</td><td>${frappe.utils.escape_html(tip)}</td></tr>`).join("")}</table>`;
		new frappe.ui.Dialog({
			title: __("Receipt types and flags"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${__(
						"Before this goes to the accountant, No-cost units, Missing A&D and Seller not settled must read Clean."
					)}</p>${table(Object.entries(FLAGS).map(([label, [, tip]]) => [label, tip]))}${table(CLASS_HELP)}`,
				},
			],
		}).show();
	}

	frappe.query_reports["Inventory Receipts"] = {
		// Declaration order == render order: Period → View → Segment → Include.
		filters: [
			{
				fieldname: "period_preset",
				label: __("Period"),
				fieldtype: "Select",
				options: ["Custom", "Today", "This Week", "This Month", "Last Month", "This Quarter", "Year to Date"].join("\n"),
				default: "This Month",
				on_change() {
					ir_apply_preset();
				},
			},
			{
				fieldname: "from_date",
				label: __("From"),
				fieldtype: "Date",
				default: frappe.datetime.month_start(),
				reqd: 1,
				on_change() {
					ir_revert_to_custom();
				},
			},
			{
				fieldname: "to_date",
				label: __("To"),
				fieldtype: "Date",
				default: frappe.datetime.get_today(),
				reqd: 1,
				on_change() {
					ir_revert_to_custom();
				},
			},
			{
				fieldname: "view",
				label: __("View"),
				fieldtype: "Select",
				// Stored VALUES are the Python dispatch keys; labels are the friendly part.
				options: [
					{ value: "Receipts", label: __("Receipts") },
					{ value: "Summary", label: __("Summary") },
					{ value: "Units", label: __("Units") },
				],
				default: "Receipts",
			},
			{
				fieldname: "category",
				label: __("Category"),
				fieldtype: "Select",
				options: ["", "Firearm", "Ammunition", "Accessory", "Other"].join("\n"),
				default: "",
			},
			{
				fieldname: "receipt_class",
				label: __("Type"),
				fieldtype: "Select",
				// Picking Transfer / Custody here shows them even without the Include ticks.
				options: ["", "Purchase", "Trade-in", "Consignment", "Intake", "Return", "Adjustment", "Revaluation", "Transfer", "Custody", "Other"].join("\n"),
				default: "",
			},
			{
				fieldname: "supplier",
				label: __("Supplier"),
				fieldtype: "Link",
				options: "Supplier",
			},
			{
				fieldname: "include_transfers",
				label: __("Include transfers"),
				fieldtype: "Check",
				default: 0,
			},
			{
				fieldname: "include_custody",
				label: __("Include custody"),
				fieldtype: "Check",
				default: 0,
			},
		],

		// Tree plumbing for Frappe (rows carry indent / row_key / parent_row). The
		// Units view has no indent → Frappe renders it flat and sortable.
		tree: true,
		name_field: "row_key",
		parent_field: "parent_row",

		onload(report) {
			report.page.add_inner_button(__("Legend…"), ir_open_legend);
		},

		get_datatable_options(options) {
			// Sorting a tree scrambles parents and children; only the flat view sorts.
			return Object.assign(options, { sortable: ir_view() === "Units" });
		},

		formatter(value, row, column, data, default_formatter) {
			if (!data) return default_formatter(value, row, column, data);
			const f = column.fieldname;
			if (data.is_total) {
				if (f === "voucher_no" || f === "group") return ir_bold(frappe.utils.escape_html(__("Total")));
				if (f === "qty" || f === "cost" || f === "receipts" || f === "no_cost" || f === "no_ad") {
					return ir_bold(default_formatter(value, row, column, data));
				}
				return "";
			}
			if (f === "group" && data.row_kind !== "class") return ir_bold(frappe.utils.escape_html(__(value || "")));
			if (f === "flags") return ir_flags(value);
			if (f === "item_name" && value && data.item_code) {
				// Description is the human name; it links to the Item so the code
				// column can stay hidden by default.
				return `<a href="/app/item/${encodeURIComponent(data.item_code)}" data-doctype="Item" data-name="${frappe.utils.escape_html(data.item_code)}">${frappe.utils.escape_html(value)}</a>`;
			}
			let html = default_formatter(value, row, column, data);
			// Receipt rows (indent 0 in the tree) carry their totals in bold so the
			// eye lands on one row per document; lines and units stay regular.
			if (data.row_kind === "voucher" && (f === "voucher_no" || f === "source" || f === "cost" || f === "qty")) {
				html = ir_bold(html);
			}
			return html;
		},

		// The server marks the rows whose children are serial units; close them so
		// the default screen is one row per receipt line, serials one click away.
		// The tree footer's Expand All / Collapse All still works on top of this.
		after_datatable_render(datatable) {
			const rows = (frappe.query_report && frappe.query_report.data) || [];
			if (!datatable || !datatable.rowmanager || !rows.some((r) => r && r.collapse_children)) return;
			rows.forEach((r, i) => {
				if (r && r.collapse_children) {
					try {
						datatable.rowmanager.closeSingleNode(i);
					} catch (e) {
						/* a datatable build without tree nodes — nothing to collapse */
					}
				}
			});
		},
	};
})();
