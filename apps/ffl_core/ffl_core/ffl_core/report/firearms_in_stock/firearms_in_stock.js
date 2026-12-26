frappe.query_reports["Firearms In Stock"] = {
	filters: [
		{
			fieldname: "status",
			label: __("Stock Status"),
			fieldtype: "Select",
			options: ["Active", "Delivered", "Inactive", "Expired"].join("\n"),
			default: "Active",
		},
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
		},
		{
			fieldname: "manufacturer",
			label: __("Manufacturer"),
			fieldtype: "Link",
			options: "Brand",
		},
	],

	// Managers correct a gun's cost from its row: the dialog of the Item and Serial No forms.
	formatter(value, row, column, data, default_formatter) {
		const html = default_formatter(value, row, column, data);
		const g = window.gunstore;
		if (column.fieldname !== "serial_no" || !data || !data.serial_no) return html;
		if (!g || !g.correctCostDialog || !g.canCorrectSerial || !g.canCorrectSerial()) return html;
		// The row carries no status: ask the filter. The server refuses a gun that is not in stock.
		const statusFilter = (frappe.query_report
			&& frappe.query_report.get_filter_value
			&& frappe.query_report.get_filter_value("status")) || "Active";
		if (statusFilter !== "Active") return html;
		const serial = frappe.utils.escape_html(data.serial_no);
		const item = frappe.utils.escape_html(data.item_code || "");
		const title = __("Correct this gun's cost");
		return `${html} <a href="#" class="ffl-correct-cost ml-1" data-serial="${serial}" data-item="${item}"
			title="${title}" aria-label="${title}">$</a>`;
	},

	onload(report) {
		// Delegated, because the table redraws its rows. onload runs again on every reopening,
		// so unbind first or the cost dialog opens twice.
		$(report.page.main).off("click.fflCost").on("click.fflCost", "a.ffl-correct-cost", function (e) {
			e.preventDefault();
			e.stopPropagation();
			const g = window.gunstore;
			if (!g || !g.correctCostDialog) return;
			g.correctCostDialog({
				item_code: $(this).data("item"),
				serial: $(this).data("serial"),
				onDone: () => report.refresh(),
			});
		});

		// The roles inventory_sync._gate lets through; the check below only reads.
		if (frappe.user.has_role(["Sales Manager", "Stock Manager", "System Manager"])) report.page.add_inner_button(__("Sync Bound Book"), () => {
			const method = "ffl_integrations.fastbound.inventory_sync.sync_in_stock_from_boundbook";
			frappe.call({
				method,
				args: { dry_run: 1 },
				freeze: true,
				freeze_message: __("Checking the FastBound bound book…"),
				callback(r) {
					const list = (r.message || {}).would_remove || [];
					// FastBound shows a gun out on consignment as disposed: say why it stays, or someone removes it by hand.
					const held = (r.message || {}).consignment_held || [];
					const heldNote = held.length
						? `<br><br>${__("Not removed: {0} out on consignment. FastBound shows a consigned gun as disposed, but it is still ours.", [ffl.count(held.length, "firearm", "firearms")])}`
						: "";
					if (!list.length) {
						frappe.msgprint({
							title: __("Bound Book Sync"),
							indicator: "green",
							message: __("No firearm to remove from stock.") + heldNote,
						});
						return;
					}
					const rows = list
						.map((x) => `${frappe.utils.escape_html(x.serial)} <span class="text-muted">(${frappe.utils.escape_html(x.item_code)})</span>`)
						.join("<br>");
					frappe.confirm(
						__("Remove {0} from stock? FastBound already shows a disposition for:", [ffl.count(list.length, "firearm", "firearms").bold()]) +
							`<br><br>${rows}${heldNote}`,
						() => {
							frappe.call({
								method,
								// Exactly the guns just approved: one disposed since the preview must not go unseen.
								args: { dry_run: 0, item_ids: list.map((x) => x.fb_id) },
								freeze: true,
								freeze_message: __("Removing disposed firearms…"),
								callback(r2) {
									const m = r2.message || {};
									const errs = m.errors || [];
									frappe.msgprint({
										title: __("Bound Book Sync"),
										indicator: errs.length ? "orange" : "green",
										message: __("Removed {0} from stock.", [ffl.count(m.removed_count || 0, "firearm", "firearms")]) +
											(errs.length
												? `<br><br>${__("Still in stock:")}<br>` + errs
														.map((e) => `${frappe.utils.escape_html(e.serial)}: ${frappe.utils.escape_html(e.error)}`)
														.join("<br>")
												: ""),
									});
									report.refresh();
								},
							});
						},
					);
				},
			});
		});

		report.page.add_inner_button(__("Check FastBound differences"), () => {
			frappe.call({
				method: "ffl_integrations.fastbound.reconcile.scan_in_stock_fb_diffs",
				freeze: true,
				freeze_message: __("Starting FastBound scan…"),
				callback() {
					frappe.show_alert(__("Scan started. The result opens when it finishes."));
				},
			});
		});

		frappe.realtime.off("fb_diff_scan_done", fis_on_fb_diff_scan_done);
		frappe.realtime.on("fb_diff_scan_done", fis_on_fb_diff_scan_done);
	},
};

function fis_on_fb_diff_scan_done(data) {
	const { issues = [], checked = 0, total = 0, error = "" } = data || {};
	if (!issues.length && checked === total) {
		frappe.msgprint({ title: __("FastBound scan"), indicator: "green",
			message: __("All in-stock guns linked to FastBound match it.") });
		return;
	}
	const esc = frappe.utils.escape_html;
	const parts = [];
	if (checked < total) {
		parts.push(__("Checked {0} of {1} guns. Run the scan again for the rest.", [checked, total])
			+ (error ? `<br><span class="text-muted">${esc(error)}</span>` : ""));
	}
	if (issues.length) {
		parts.push(__("Open each gun and use Sync with FastBound."));
		parts.push(issues.map((x) => `${frappe.utils.get_form_link("Serial No", x.serial, true)}: ${esc(x.note)}`).join("<br>"));
	}
	frappe.msgprint({ title: issues.length ? __("FastBound scan: {0} to check", [ffl.count(issues.length, "gun", "guns")]) : __("FastBound scan"),
		indicator: "orange", message: parts.join("<br><br>") });
}
