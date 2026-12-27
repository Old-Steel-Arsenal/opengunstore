// ===== Column picker =====
// Client-side, per-user, per-view column visibility. It ONLY toggles
// `frappe.query_report.columns[i].hidden` on screen; the server's get_columns is
// never touched, so the Product-view CSV tax worksheet always exports the full contract
// columns regardless of what is hidden here. Persistence is
// localStorage keyed by view + user. The `invoice` column is
// locked visible.
//
// The pure kernel below (normalize / hidden-set / apply / sets-equal — NO DOM, NO
// Frappe, NO localStorage) is dependency-free and unit-tested under Node
// (tests/js/sales_report_columns.test.js); the browser wrappers add the frappe /
// localStorage / dialog I/O.

const SR_LOCK_FIELD = "invoice";

// ---- pure kernel (dependency-free, unit-tested) ----

// Normalize a persisted hidden-fieldname list into a Set, ALWAYS stripping the
// lock column. The write side already excludes the lock, but a corrupt/stale
// persisted set — or a future change of SR_LOCK_FIELD to a column that some user
// had previously hidden — could name it. If the read side let it through,
// sr_apply_hidden would force that column visible (live set never contains it)
// while the saved set still names it, so saved≠live forever and
// after_datatable_render would re-render in an infinite loop. Stripping on read
// keeps read and write symmetric so the convergence guard actually converges.
function sr_normalize_hidden(rawList, lockField) {
	const s = new Set(Array.isArray(rawList) ? rawList : []);
	s.delete(lockField);
	return s;
}
function sr_hidden_set_of(columns) {
	return new Set((columns || []).filter((c) => c.hidden).map((c) => c.fieldname));
}
function sr_apply_hidden_to(columns, hiddenSet, lockField) {
	// The lock column is never hidden, whatever the saved set says.
	(columns || []).forEach((c) => {
		c.hidden = hiddenSet.has(c.fieldname) && c.fieldname !== lockField ? 1 : 0;
	});
}
function sr_sets_equal(a, b) {
	if (a.size !== b.size) return false;
	for (const x of a) if (!b.has(x)) return false;
	return true;
}
// Build the MultiCheck option list with a per-option `checked` flag. Frappe's
// MultiCheck reads `checked` on each option and IGNORES a field-level `default`,
// so the currently-shown columns must be pre-checked here — otherwise the dialog
// opens all-unchecked and a no-op Apply hides every column except the lock column.
// A column is checked (shown) unless it is in the hidden set; the
// lock column is always checked.
function sr_build_column_options(columns, hiddenSet, lockField) {
	return (columns || []).map((c) => ({
		label: c.label,
		value: c.fieldname,
		checked: c.fieldname === lockField || !hiddenSet.has(c.fieldname) ? 1 : 0,
	}));
}

// ---- pure kernel: redesign (curated defaults / serial+ref render / preset math) ----

// Curated default hidden-column set per view. Returned as a plain
// fieldname array; callers normalize (strip lock) and prune to the live columns
// before applying, so a default naming a column absent from a view can never
// wedge after_datatable_render in a render loop. Order hides Total (reads
// as Net Sales otherwise); the product views hide low-frequency support/flag
// columns to kill the 24-column horizontal overflow. All still one click back
// via the Columns picker, and the CSV tax worksheet always exports the full set.
// The two channel-fee columns are meant to be default-hidden and always
// CSV-exported, which is exactly what this mechanism does (hidden here, full set
// on export). The Texas worksheet columns (Ship-to State / Marketplace Exempt)
// stay VISIBLE in the flat Product view — that view IS the tax worksheet, and a
// worksheet whose key column has to be un-hidden first is one somebody files
// without it. Order Detail hides Ship-to State only because the order grid hides
// everything outside its 9-column order grid.
const SR_DEFAULT_HIDDEN = {
	// trade_in_applied / trade_in_payout: negative-ticket settlement —
	// zero on nearly every row, so out of the way on screen, always in the CSV.
	Order: ["total", "channel_fees", "profit_after_fees", "trade_in_applied", "trade_in_payout"],
	// Order Detail is now a 9-column order master grid (Date / Invoice /
	// Lines / Customer / Category / Net Sales / Cost / Profit / Margin). Everything
	// else in the BE's detail column set is hidden — the per-line columns (item /
	// serial / prices / line tax …) because lines live in the Dialog now, and
	// Channel / Sales Tax / Shipping / Qty / Total (restorable via the
	// picker). Lines_cell + Margin are FE-added (not in this set → visible).
	"Order Detail": [
		"channel", "item_code", "serial_no", "qty", "unit_price", "gross_merch",
		"trade_in_net", "net_amount", "line_tax", "shipping", "unclassified",
		"sales_tax", "excise_tax", "tax_mismatch", "total", "order_ref",
		"channel_fees", "profit_after_fees", "ship_to_state",
		"trade_in_applied", "trade_in_payout",
	],
	Product: ["list_price", "discount", "gross_merch", "trade_in_net", "is_trade_in", "exempt_from_sales_tax"],
};
function sr_default_hidden(view) {
	return (SR_DEFAULT_HIDDEN[view] || []).slice();
}

// Intersect a hidden-fieldname set with the fieldnames actually present in the
// live columns. A curated default (or a stale persisted set) may name a column
// this view doesn't have; keeping it would make saved ≠ live forever and loop
// after_datatable_render (the same footgun the lock column taught us). Pruning
// guarantees saved ⊆ live-possible, so the convergence guard converges.
function sr_prune_to_columns(hiddenSet, columns) {
	const present = new Set((columns || []).map((c) => c.fieldname));
	const out = new Set();
	for (const f of hiddenSet) if (present.has(f)) out.add(f);
	return out;
}

// Split an aggregated serial string ("A; B; C") into trimmed, non-empty parts
// (mirrors the Python split_serials the BE uses to build the value).
function sr_parse_serials(raw) {
	return String(raw == null ? "" : raw)
		.split(";")
		.map((s) => s.trim())
		.filter((s) => s.length > 0);
}

// Serial cell: none → em dash; one → shown in full; many →
// "first +N more" with the full comma-joined list in the title. Purely
// count-based — a single serial is never truncated (design: single shows in
// full; column width is a CSS concern, not this function's).
function sr_serial_summary(raw) {
	const parts = sr_parse_serials(raw);
	if (parts.length === 0) return { text: "—", title: "", truncated: false };
	if (parts.length === 1) return { text: parts[0], title: "", truncated: false };
	return { text: `${parts[0]} +${parts.length - 1} more`, title: parts.join(", "), truncated: true };
}

// Order Ref cell: a POS sale carries no Woo order → em dash
// (muted); a web/B2B order shows its Woo number with a single leading "#".
function sr_order_ref_display(raw) {
	const v = String(raw == null ? "" : raw).trim();
	if (!v) return { text: "—", muted: true };
	// Strip ALL leading '#' so a value that already carries one — or several —
	// is not double-prefixed.
	return { text: `#${v.replace(/^#+/, "")}`, muted: false };
}

// Quick-range preset → {from, to} ISO dates from an explicit "today".
// Pure UTC date math so it is timezone-independent and unit-testable;
// the browser wrapper passes frappe.datetime's today. "Custom"/blank → null
// (the user drives from/to; a preset only pre-fills them).
function sr_iso_date(d) {
	return d.toISOString().slice(0, 10);
}
function sr_preset_range(preset, todayISO) {
	if (!preset || preset === "Custom") return null;
	const t = new Date(`${todayISO}T00:00:00Z`);
	const y = t.getUTCFullYear();
	const m = t.getUTCMonth();
	const day = t.getUTCDate();
	const mk = (yy, mm, dd) => sr_iso_date(new Date(Date.UTC(yy, mm, dd)));
	switch (preset) {
		case "Today":
			return { from: todayISO, to: todayISO };
		case "This Week": {
			// Week starts Monday. getUTCDay: 0=Sun..6=Sat → days back to Monday.
			const backToMonday = (t.getUTCDay() + 6) % 7;
			return { from: mk(y, m, day - backToMonday), to: todayISO };
		}
		case "This Month":
			return { from: mk(y, m, 1), to: todayISO };
		case "Last Month":
			// day 0 of this month = the last day of the previous month.
			return { from: mk(y, m - 1, 1), to: mk(y, m, 0) };
		case "This Quarter":
			return { from: mk(y, Math.floor(m / 3) * 3, 1), to: todayISO };
		case "Year to Date":
			return { from: mk(y, 0, 1), to: todayISO };
		default:
			return null;
	}
}

// Flag-card counts — mirrors the BE _report_summary scan EXACTLY so
// the split tooltip this drives always sums to the card's own number. Order view:
// Cost Flags = non-total rows with missing_cost + rows with unledgered_cost.
// Product/Detail: Data Flags = product rows with missing_cost + DISTINCT invoices
// with tax_mismatch (two flagged lines of one order count once) + unclassified
// rows + product rows with double_sale + product rows with unledgered_cost.
function sr_flag_counts(view, rows) {
	const body = (rows || []).filter((r) => r && !r.is_total);
	if (view === "Order Detail" || view === "Product") {
		const products = body.filter((r) => r.row_kind === "product");
		const missing = products.filter((r) => r.missing_cost).length;
		const mismatch = new Set(body.filter((r) => r.tax_mismatch).map((r) => r.invoice)).size;
		const unclassified = body.filter((r) => r.row_kind === "unclassified").length;
		const double = products.filter((r) => r.double_sale).length;
		const unledgered = products.filter((r) => r.unledgered_cost).length;
		return { missing, mismatch, unclassified, double, unledgered,
			total: missing + mismatch + unclassified + double + unledgered };
	}
	const missing = body.filter((r) => r.missing_cost).length;
	const unledgered = body.filter((r) => r.unledgered_cost).length;
	return { missing, mismatch: 0, unclassified: 0, double: 0, unledgered, total: missing + unledgered };
}

// Split tooltip for the flag summary card: "N cost · N tax · N
// unclassified" on the product views; a plain understated-cost count on Order.
// The two review flags are named only when present.
function sr_flag_tooltip(view, counts) {
	const extra = [
		counts.double ? `${counts.double} sold twice` : "",
		counts.unledgered ? `${counts.unledgered} cost from serial record` : "",
	].filter(Boolean).map((t) => ` · ${t}`).join("");
	if (view === "Order Detail" || view === "Product") {
		return `${counts.missing} cost · ${counts.mismatch} tax · ${counts.unclassified} unclassified${extra}`;
	}
	return `${counts.missing} cost understated${extra}`;
}

// Flag counts summed from the per-invoice aggregates — the Order Detail path once
// the child rows have been removed from the datatable data. Sums to the same
// {missing, mismatch, unclassified, total} that sr_flag_counts derives by scanning
// the full flat rows (product-row missing + DISTINCT tax_mismatch invoices +
// unclassified rows), so the split tooltip stays consistent with the BE's card.
function sr_flag_counts_from_aggregates(aggregates) {
	let missing = 0;
	let mismatch = 0;
	let unclassified = 0;
	let double = 0;
	let unledgered = 0;
	Object.values(aggregates || {}).forEach((agg) => {
		const f = (agg && agg.flags) || {};
		missing += f.missingCost || 0;
		if (f.taxMismatch) mismatch += 1;
		unclassified += f.unclassified || 0;
		double += f.doubleSale || 0;
		unledgered += f.unledgered || 0;
	});
	return { missing, mismatch, unclassified, double, unledgered,
		total: missing + mismatch + unclassified + double + unledgered };
}

// Aggregate the BE's flat Order Detail rows (order parent + product
// / shipping / unclassified children + a Total) into per-invoice order
// view-models the master grid and detail Dialog read. Everything the grid/Dialog
// need BEYOND the order row's own fields (line list, charges, line count, order
// consignment, category detail, flag counts) is DERIVED here client-side — so no
// BE change is needed.
function sr_aggregate_orders(rows) {
	const byInvoice = {};
	(rows || []).forEach((r) => {
		if (!r || r.is_total || r.row_kind === "total") return;
		const inv = r.invoice;
		if (!inv) return;
		if (!byInvoice[inv]) {
			byInvoice[inv] = { order: null, lines: [], charges: { shipping: 0, salesTax: 0, excise: 0, unclassified: [] } };
		}
		const agg = byInvoice[inv];
		if (r.row_kind === "order") {
			agg.order = r;
			agg.charges.shipping = Number(r.shipping) || 0;
			agg.charges.salesTax = Number(r.sales_tax) || 0;
			agg.charges.excise = Number(r.excise_tax) || 0;
		} else if (r.row_kind === "product") {
			agg.lines.push(r);
		} else if (r.row_kind === "unclassified") {
			agg.charges.unclassified.push({ label: r.category || "", amount: Number(r.unclassified) || 0 });
		}
		// shipping child rows are redundant — the order row already carries the
		// shipping total (read above); ignore them here.
	});
	Object.keys(byInvoice).forEach((inv) => {
		const agg = byInvoice[inv];
		agg.lineCount = agg.lines.length;
		agg.isConsignment = agg.lines.some((l) => l.is_consignment);
		agg.categoryDetail = [...new Set(agg.lines.map((l) => l.category).filter(Boolean))].sort().join(", ");
		agg.flags = {
			missingCost: agg.lines.filter((l) => l.missing_cost).length,
			// tax_mismatch is per-order; the BE stamps it on the order row AND its
			// lines. Read from either so this count matches sr_flag_counts' row scan
			// (parity: aggregates path == data-scan path).
			taxMismatch: !!((agg.order && agg.order.tax_mismatch) || agg.lines.some((l) => l.tax_mismatch)),
			unclassified: agg.charges.unclassified.length,
			doubleSale: agg.lines.filter((l) => l.double_sale).length,
			unledgered: agg.lines.filter((l) => l.unledgered_cost).length,
		};
	});
	return byInvoice;
}

// Order-level margin % from the order row: profit / gross-of-trade-in — the SAME
// base as the Order view. gross_merch = net − trade-in, so this
// matches Order-view margin exactly. gross 0 → 0 (no divide-by-zero).
function sr_order_margin(order) {
	const gross = Number((order && order.gross_merch) || 0);
	if (!gross) return 0;
	return (Number((order && order.profit) || 0) / gross) * 100;
}

// Dialog footer flag summary: each flag type present, comma-joined; nothing on a clean order.
function sr_order_footer(flags) {
	const f = flags || {};
	const missing = f.missingCost || 0;
	const uncl = f.unclassified || 0;
	const double = f.doubleSale || 0;
	const unledgered = f.unledgered || 0;
	if (missing === 0 && !f.taxMismatch && uncl === 0 && double === 0 && unledgered === 0) {
		return { clean: true, text: "" };
	}
	const lines = (n) => `${n} line${n === 1 ? "" : "s"}`;
	const parts = [];
	if (missing > 0) parts.push(`${lines(missing)} with understated cost`);
	if (f.taxMismatch) parts.push("tax mismatch");
	if (uncl > 0) parts.push(`${uncl} unclassified charge${uncl === 1 ? "" : "s"}`);
	if (double > 0) parts.push(`${lines(double)} sold twice`);
	if (unledgered > 0) parts.push(`${lines(unledgered)} costed from the serial record`);
	return { clean: false, text: parts.join(", ") };
}

// Lines drill-down entry: a link keyed by invoice, ", check" when the order carries a flag. An <a href="#"> so it is
// Tab-focusable; the click handler preventDefaults the "#". The data-invoice attribute is escaped defensively.
function sr_lines_cell_html(invoice, count, hasFlag) {
	const inv = String(invoice == null ? "" : invoice)
		.replace(/&/g, "&amp;")
		.replace(/"/g, "&quot;")
		.replace(/</g, "&lt;")
		.replace(/>/g, "&gt;");
	const n = Number(count) || 0;
	return `<a class="sr-lines" data-invoice="${inv}" href="#">${n} ${n === 1 ? "line" : "lines"}${hasFlag ? ", check" : ""}</a>`;
}

// Keyboard-activation keys for the Lines link: Enter + Space, the a11y
// convention for a link acting as a button. frappe-datatable swallows the
// anchor's native Enter→click, so the keydown handler wires activation explicitly.
function sr_is_activation_key(key) {
	return key === "Enter" || key === " " || key === "Spacebar";
}

// Column sort is OFF for the Order Detail master grid: the M2 reshape
// leaves the datatable's internal cell model misaligned with the columns, so
// native sort throws (frappe-datatable _sortRows). The master grid is a
// drill-down list (default date order; sort → the Order view, which is unaffected),
// so disabling sort there kills both the crash and the false ↑↓ affordance.
function sr_datatable_sortable(view) {
	return view !== "Order Detail";
}

// ---- browser wrappers (frappe / localStorage / DOM) ----

function sr_current_view() {
	return (frappe.query_report && frappe.query_report.get_filter_value("view")) || "Order";
}
function sr_storage_key() {
	return `sales_report::cols::${sr_current_view()}::${frappe.session.user}`;
}
function sr_read_hidden() {
	const stored = localStorage.getItem(sr_storage_key());
	// No saved preference yet → seed this view's curated default hidden set
	// An explicit "[]" (the user chose to show everything) is
	// distinct from absence and must NOT fall back to the default — that is how
	// "show all" survives a refresh. Prune to the live columns so a curated
	// default (or a stale set) naming a column absent from this view can't wedge
	// after_datatable_render in a render loop (same invariant as the lock column).
	let raw;
	if (stored === null) {
		raw = sr_default_hidden(sr_current_view());
	} else {
		try {
			raw = JSON.parse(stored);
		} catch (e) {
			raw = sr_default_hidden(sr_current_view());
		}
	}
	const normalized = sr_normalize_hidden(raw, SR_LOCK_FIELD);
	return sr_prune_to_columns(normalized, (frappe.query_report && frappe.query_report.columns) || []);
}
function sr_write_hidden(hiddenSet) {
	localStorage.setItem(sr_storage_key(), JSON.stringify([...hiddenSet]));
}
function sr_live_hidden_set() {
	return sr_hidden_set_of((frappe.query_report && frappe.query_report.columns) || []);
}
function sr_apply_hidden(hiddenSet) {
	sr_apply_hidden_to((frappe.query_report && frappe.query_report.columns) || [], hiddenSet, SR_LOCK_FIELD);
}

function sr_open_column_picker() {
	const cols = (frappe.query_report && frappe.query_report.columns) || [];
	if (!cols.length) {
		frappe.msgprint(__("Run the report first."));
		return;
	}
	const hidden = sr_read_hidden();
	// per-option `checked` (NOT a field-level default) — see sr_build_column_options.
	const options = sr_build_column_options(cols, hidden, SR_LOCK_FIELD);

	const d = new frappe.ui.Dialog({
		title: __("Columns"),
		fields: [
			{
				fieldname: "cols",
				fieldtype: "MultiCheck",
				options: options,
				columns: 3,
			},
			{ fieldtype: "HTML", options: `<p class="text-muted">${__("The export always has every column.")}</p>` },
		],
		primary_action_label: __("Apply"),
		primary_action(values) {
			const shownSet = new Set(values.cols || []);
			const newHidden = new Set();
			cols.forEach((c) => {
				if (c.fieldname === SR_LOCK_FIELD) return; // locked → never hidden
				if (!shownSet.has(c.fieldname)) newHidden.add(c.fieldname);
			});
			sr_write_hidden(newHidden);
			sr_apply_hidden(newHidden);
			frappe.query_report.render_datatable();
			d.hide();
		},
	});

	// Reset to default = clear this view's saved preference → the curated default
	// column set for this view, NOT all-columns. Removing the key
	// makes sr_read_hidden fall back to sr_default_hidden.
	d.set_secondary_action_label(__("Reset to default"));
	d.set_secondary_action(() => {
		localStorage.removeItem(sr_storage_key());
		sr_apply_hidden(sr_read_hidden());
		frappe.query_report.render_datatable();
		d.hide();
	});

	// "Select all" convenience (guarded: degrades gracefully if the API differs).
	try {
		if (typeof d.add_custom_action === "function") {
			d.add_custom_action(__("Select all"), () => {
				const ctrl = d.fields_dict.cols;
				if (ctrl && ctrl.$wrapper) {
					ctrl.$wrapper.find(":checkbox").prop("checked", true).trigger("change");
				}
			});
		}
	} catch (e) {
		// non-fatal — the core picker still works without Select all
	}

	d.show();

	// Visual lock for the invoice column (the FUNCTIONAL lock is already enforced
	// in primary_action; this only greys the checkbox). Guarded/non-fatal.
	setTimeout(() => {
		try {
			const ctrl = d.fields_dict.cols;
			if (ctrl && ctrl.$wrapper) {
				ctrl.$wrapper
					.find(`:checkbox[data-unit="${SR_LOCK_FIELD}"]`)
					.prop("checked", true)
					.prop("disabled", true);
			}
		} catch (e) {
			/* non-fatal */
		}
	}, 100);
}

// ---- redesign browser wiring (hint area / flags dialog / preset sync) ----

// Order-view column fieldnames for the two disambiguation columns the BE adds
// in _columns(). Keys are a FROZEN contract:
//   order_ref — the bare Woo order # ("9134"), "" for a POS sale; this formatter
//               adds the "#" prefix / em-dash presentation.
//   serials   — the invoice's serials aggregated, "; "-joined ("SNA; SNB").
// Only decorated in the Order view — the product views' own serial_no column is
// the full per-line CSV serial and is left untouched.
const SR_COL_ORDER_REF = "order_ref";
const SR_COL_SERIALS = "serials";

// What a marked cell means: the cell's tooltip and the Flags dialog.
const SR_TIPS = {
	missing_cost: "A gun on this sale has no purchase price, so the cost is too low and the profit too high.",
	unledgered_cost: "Cost taken from the gun's serial record, because its stock history could not be read.",
	tax_mismatch: "The tax on the lines does not add up to the sales tax charged.",
	unclassified: "This charge is neither sales tax nor shipping. Decide what it is before filing.",
	double_sale: "This gun is on another sale with no credit note. Check for a missing credit note or buy-back.",
	trade_in: "Net Sales counts the full price before the trade-in. Total is what was charged.",
	consignment: "Consigned gun. The profit is the store's commission.",
};
// A cell with something to say: dotted underline, tooltip, and orange when a person has to look at it.
function sr_note(value, tip, act) {
	return `<span style="text-decoration:underline dotted${act ? ";color:var(--orange-600)" : ""}" title="${frappe.utils.escape_html(__(tip))}">${value}</span>`;
}

// Grid height. Frappe sizes every report grid body as calc(100vh - 240px) — right
// when the grid sits straight under the filters. This report stacks summary cards
// (two rows of them in the detail views) above it, so the body
// starts 150–230px lower while keeping that height: its bottom — and the
// HORIZONTAL scrollbar that lives there — falls below the fold, and the page grows
// a second vertical scroller around the grid's own.
//
// The cap is a CSS rule, not an inline height, because frappe-datatable owns the
// inline one: setBodyStyle() strips `height` on every sort / column resize /
// filter-row toggle (none of which fire after_datatable_render), shrinks the body
// to short result sets, and decides overflow-y from the COMPUTED height. A
// `max-height … !important` survives all of that, keeps the shrink-to-content
// behaviour, feeds the right number into that overflow decision, and also beats
// Frappe's own `height … !important` on narrow screens. JS only measures where
// the body starts and publishes it as --sr-grid-max; the rule is scoped to this
// report's route, so no other query report (they share this page) is touched.
// The reserve keeps the report footer on screen — its real height plus the gap
// around it (it wraps to two lines in the wide Product view); the floor keeps a
// usable grid on a very short window (the page scrolls there, as any report does).
const SR_GRID_FOOTER_GAP = 22;
const SR_GRID_FOOTER_DEFAULT = 34;
const SR_GRID_MIN_HEIGHT = 240;
const SR_GRID_ROUTE = "query-report/Sales Report";
function sr_grid_height_css(top, footer_height) {
	const footer = Number(footer_height) > 0 ? Math.round(Number(footer_height)) : SR_GRID_FOOTER_DEFAULT;
	const offset = Math.max(0, Math.round(Number(top) || 0)) + footer + SR_GRID_FOOTER_GAP;
	return `max(${SR_GRID_MIN_HEIGHT}px, calc(100vh - ${offset}px))`;
}
function sr_grid_rule_css() {
	return `body[data-route="${SR_GRID_ROUTE}"] .datatable .dt-scrollable`
		+ ` { max-height: var(--sr-grid-max, none) !important; }`;
}

// Measured on the NEXT frame, never inside after_datatable_render: at hook time
// Frappe's 620px "loading" placeholder is still displayed above the grid (it is
// hidden right after the hook returns), which would cap the body ~620px too
// short. The live datatable is looked up at measure time too — Order Detail
// destroys and rebuilds its grid mid-render (sr_force_datatable_rebuild). A hidden
// report page (the user drilled into an invoice; frappe.query_report still points
// here) measures top = 0, so it is skipped. Calls coalesce per frame.
let sr_fit_pending = false;
function sr_fit_grid_height() {
	if (typeof requestAnimationFrame === "undefined" || sr_fit_pending) return;
	sr_fit_pending = true;
	requestAnimationFrame(() => {
		sr_fit_pending = false;
		const qr = frappe.query_report;
		if (!qr || qr.report_name !== "Sales Report" || !qr.datatable || !qr.datatable.wrapper) return;
		const body = qr.datatable.wrapper.querySelector(".dt-scrollable");
		if (!body || body.offsetParent === null) return;
		// Viewport top + how far the page is scrolled = where the body sits at scroll 0.
		const scroller = body.closest(".main-section");
		const scrolled = scroller ? scroller.scrollTop : window.scrollY || 0;
		const footer = qr.$report_footer && qr.$report_footer[0];
		// Whatever the page keeps clear under its content counts too — Frappe's
		// onboarding widget pads the scroller by 90px while it is showing.
		const padding = scroller ? parseFloat(getComputedStyle(scroller).paddingBottom) || 0 : 0;
		document.body.style.setProperty("--sr-grid-max", sr_grid_height_css(
			body.getBoundingClientRect().top + scrolled, (footer ? footer.offsetHeight : 0) + padding));
	});
}

// Bound ONCE, from onload. The observer watches the report's content column: a
// window resize, the Desk sidebar collapsing, full-width toggling, the cards
// re-wrapping, the loading placeholder going away — anything that can move the
// grid changes that box. Publishing the same value again changes no size, so the
// observer settles after one pass.
let sr_grid_observer = null;
function sr_watch_grid_height(report) {
	// No view is a tree here, so Frappe's level controls under the grid do nothing.
	frappe.dom.set_style(`${sr_grid_rule_css()} .sr-lines { text-decoration: underline; }
		body[data-route="${SR_GRID_ROUTE}"] .tree-footer { display: none; }`, "sr-grid-fit-style");
	const main = report && report.page && report.page.main && report.page.main[0];
	if (!main || sr_grid_observer || typeof ResizeObserver === "undefined") return;
	sr_grid_observer = new ResizeObserver(sr_fit_grid_height);
	sr_grid_observer.observe(main);
}

// Native report_summary cards carry no tooltip field, so the flag card's split
// ("N cost · N tax · N unclassified") is added here in .js.
// The flag card is ALWAYS the last summary card (Cost Flags in Order, Data Flags
// in the product views), so target the last child — locale-independent, and a
// graceful no-op if the summary isn't rendered. Counts come from the same rows
// the BE card counted (sr_flag_counts mirrors _report_summary), so the split
// always sums to the card's own number.
function sr_set_flag_card_tooltip() {
	if (typeof $ === "undefined") return;
	// Fully non-fatal (lead G3b gate): if a future Frappe summary-DOM change makes
	// the card selector miss — or anything else here goes wrong — degrade to a
	// silent no-op. Never throw, never spam the console. The card's own aggregate
	// number (rendered by the BE) stays; only the hover split is lost. Mirrors the
	// non-fatal try/catch the column picker already uses for its DOM touches.
	try {
		const view = sr_current_view();
		// Order Detail removes its child rows from the datatable data, so its
		// Data Flags split is summed from the cached per-invoice aggregates; the
		// other views scan their (intact) flat rows. Both paths give the same counts.
		const counts = view === "Order Detail"
			? sr_flag_counts_from_aggregates(sr_od_aggregates)
			: sr_flag_counts(view, (frappe.query_report && frappe.query_report.data) || []);
		const tip = sr_flag_tooltip(view, counts);
		const $card = $(".report-summary").children().last();
		if ($card && $card.length) $card.attr("title", tip);
	} catch (e) {
		/* non-fatal — summary tooltip is an enhancement, not load-bearing */
	}
}

// "Flags…" toolbar dialog: what each mark means, and the filing gate (the Cost/Data Flags card must read Clean).
function sr_open_flags_help() {
	const rows = [
		["Cost understated", SR_TIPS.missing_cost],
		["Cost from serial record", SR_TIPS.unledgered_cost],
		["Tax mismatch", SR_TIPS.tax_mismatch],
		["Unclassified charge", SR_TIPS.unclassified],
		["Sold twice", SR_TIPS.double_sale],
		["Trade-in", SR_TIPS.trade_in],
		["Consignment", SR_TIPS.consignment],
	].map(([name, tip]) => `<tr><td style="white-space:nowrap">${__(name)}</td><td>${frappe.utils.escape_html(__(tip))}</td></tr>`).join("");
	new frappe.ui.Dialog({
		title: __("Data flags"),
		fields: [{ fieldtype: "HTML", options: `<p>${__(
			"Before filing from this report, the Cost Flags or Data Flags card must read Clean."
		)}</p><table class="table table-sm">${rows}</table>` }],
	}).show();
}

// Quick-range preset ⇄ from/to sync. A guard stops the programmatic
// from/to writes (when a preset fills them) from bouncing back and re-setting the
// preset to Custom; a genuine manual date edit still falls the preset back to
// Custom.
let sr_syncing_preset = false;
// Hold the guard across the current task + the synchronous change dispatch that
// set_filter_value fires (the from/to on_change), then release on the next tick.
// The report refresh() the set triggers is async and never re-enters on_change,
// so a setTimeout(0) release is enough and won't suppress a later manual edit.
function sr_release_preset_guard() {
	setTimeout(() => {
		sr_syncing_preset = false;
	}, 0);
}
function sr_apply_preset() {
	const range = sr_preset_range(
		frappe.query_report.get_filter_value("period_preset"),
		frappe.datetime.get_today()
	);
	if (!range) return; // Custom / blank → leave from/to untouched
	sr_syncing_preset = true;
	frappe.query_report.set_filter_value({ from_date: range.from, to_date: range.to });
	sr_release_preset_guard();
}
function sr_revert_preset_to_custom() {
	if (sr_syncing_preset) return; // programmatic fill, not a manual edit
	if (frappe.query_report.get_filter_value("period_preset") !== "Custom") {
		sr_syncing_preset = true;
		frappe.query_report.set_filter_value("period_preset", "Custom");
		sr_release_preset_guard();
	}
}

// ---- Order Detail: master grid reshape + per-order detail Dialog ----

// Per-invoice aggregates for the currently-rendered Order Detail rows, rebuilt
// each render. The lines_cell formatter and the Dialog read this (keyed by
// invoice) instead of re-scanning the flat rows.
let sr_od_aggregates = {};

function sr_is_order_detail() {
	return sr_current_view() === "Order Detail";
}

// Insert an FE-computed column into a columns array just AFTER `afterField`.
// Idempotent — no-op if the fieldname already exists.
function sr_raw_insert(cols, col, afterField) {
	if (!cols || cols.some((c) => c.fieldname === col.fieldname)) return false;
	const at = cols.findIndex((c) => c.fieldname === afterField);
	cols.splice(at >= 0 ? at + 1 : cols.length, 0, col);
	return true;
}

// Prepare the Order Detail master grid (client aggregation): cache the
// per-invoice aggregates, augment each order (and Total) row IN PLACE with the
// derived margin / category_detail / is_consignment the 9-col grid shows (the BE
// detail row lacks them), and add the FE Lines / Order Ref / Margin columns.
//
// CRITICAL: the FE columns are added to raw_data.columns and qr.columns is
// rebuilt through the query-report's own prepare_columns(), so they get the SAME
// per-cell `format` binding as the BE columns. Without that binding the report
// formatter is never invoked for them and the datatable renders them EMPTY
// (verified in dev). Returns true when it just added columns — the caller must
// then force a FRESH datatable (sr_force_datatable_rebuild) so the new columns
// bind and treeView clears.
function sr_order_detail_prepare() {
	const qr = frappe.query_report;
	const rc = qr && qr.raw_data && qr.raw_data.columns;
	// Already processed this server-response cycle (raw_data carries our FE Lines
	// column)? Bail early — and crucially do NOT re-aggregate, because by now the
	// datatable's data has had its child rows removed (M2 below) and re-scanning
	// would lose the line detail the Dialog needs.
	if (!rc || rc.some((c) => c.fieldname === "lines_cell")) return false;
	const data = (qr && qr.data) || [];
	sr_od_aggregates = sr_aggregate_orders(data);
	data.forEach((r) => {
		if (!r) return;
		// The Total row keeps a Margin % from its own gross_merch/profit,
		// and a Net Sales for the only visible income column. Prefer the BE's
		// own net_sales (carried since net sales became gross of trade-in and
		// equal to Σ parent rows == the Net Sales card), then gross_merch (same
		// figure), and only then legacy net_amount (older payloads, where all
		// three agreed). Backfilling net_amount unconditionally would resurrect
		// the netted figure on any trade-in period and break the "cards == Total"
		// anchor this exists to preserve.
		if (r.is_total) {
			r.margin = sr_order_margin(r);
			if (r.net_sales == null) {
				r.net_sales = r.gross_merch != null ? r.gross_merch : r.net_amount;
			}
			return;
		}
		if (r.row_kind !== "order") return;
		const agg = sr_od_aggregates[r.invoice];
		if (!agg) return;
		r.margin = sr_order_margin(r);
		r.category_detail = agg.categoryDetail;
		r.is_consignment = agg.isConsignment;
	});
	sr_raw_insert(rc, { label: __("Lines"), fieldname: "lines_cell", fieldtype: "Data", width: 120 }, "invoice");
	// Order Ref (default-hidden/restorable): the BE carries the
	// order_ref scalar on the parent order row but adds no column; add it so the
	// picker can restore it. Formatter renders it "#<woo>" / "—" like Order view.
	sr_raw_insert(rc, { label: __("Order Ref"), fieldname: "order_ref", fieldtype: "Data", width: 110, align: "left" }, "customer");
	sr_raw_insert(rc, { label: __("Margin %"), fieldname: "margin", fieldtype: "Percent", width: 90, precision: 1 }, "profit");
	if (typeof qr.prepare_columns === "function") {
		// m1: the one Frappe-internal call not yet guarded. If a future version
		// changes its signature, degrade to the raw columns (no FE format binding)
		// rather than throwing out of the reshape.
		try {
			const prepared = qr.prepare_columns(rc);
			if (prepared) qr.columns = prepared;
		} catch (e) {
			/* non-fatal */
		}
	}
	// Belt-and-suspenders: mark every column non-sortable too, so the header
	// offers no sort affordance even if the global sortable:false option (set in
	// get_datatable_options) is applied inconsistently across datatable versions.
	(qr.columns || []).forEach((c) => {
		if (c) c.sortable = false;
	});
	// Drop the child (line/shipping/
	// unclassified) rows from the data the datatable renders — only order + Total
	// rows remain. The line detail is already captured in sr_od_aggregates for the
	// Dialog. This is the ROOT fix for the sort/column-resize fragility: a native
	// re-render can no longer resurface children (they're not in the data), which
	// retires the fragile display:none overlay. Order Detail's CSV export re-runs
	// server-side on the BE's full flat data, so it is unaffected.
	qr.data = data.filter((r) => r && (r.is_total || r.row_kind === "order"));
	return true;
}

// Force a FRESH datatable (render_datatable reuses the existing one). Needed once
// after adding the FE columns: reuse would leave them without a format binding
// AND keep treeView on — the BE detail rows carry `indent`, which frappe latches
// into tree mode and preserves across reuse. Strip indent + clear the tree flag +
// rebuild so the grid is flat (no chevrons) and the new columns render. Non-fatal.
function sr_force_datatable_rebuild() {
	const qr = frappe.query_report;
	try {
		qr.tree_report = false;
		(qr.data || []).forEach((r) => {
			if (r) delete r.indent;
		});
		if (qr.datatable && typeof qr.datatable.destroy === "function") qr.datatable.destroy();
		qr.datatable = null;
		if (qr.$report && qr.$report.find) qr.$report.find(".datatable").remove();
	} catch (e) {
		/* non-fatal — fall through to a normal render */
	}
	qr.render_datatable();
}

// Delegated Lines activation → open the order Dialog. Handles BOTH mouse click
// and keyboard (Enter/Space): frappe-datatable swallows the anchor's native
// Enter→click, so keyboard activation is wired explicitly. Idempotent
// (namespaced, rebound each render); preventDefault stops the "#" jump,
// stopPropagation keeps it independent of the Invoice cell's Dynamic Link.
function sr_bind_lines_click(datatable) {
	if (typeof $ === "undefined") return;
	try {
		const el = (datatable && datatable.wrapper) ||
			(frappe.query_report && frappe.query_report.$report && frappe.query_report.$report[0]);
		if (!el) return;
		const open = (anchor, e) => {
			e.preventDefault();
			e.stopPropagation();
			const inv = $(anchor).attr("data-invoice");
			if (inv) sr_open_order_dialog(inv);
		};
		$(el)
			.off("click.srlines keydown.srlines")
			.on("click.srlines", ".sr-lines", function (e) {
				open(this, e);
			})
			// Frappe-datatable swallows the anchor's native Enter→click, so wire
			// keyboard activation (Enter + Space) explicitly for real a11y reachability.
			.on("keydown.srlines", ".sr-lines", function (e) {
				if (sr_is_activation_key(e.key)) open(this, e);
			});
	} catch (e) {
		/* non-fatal */
	}
}

// The per-order detail Dialog: the order's figures, its lines, and its flags if any.
function sr_open_order_dialog(invoice) {
	try {
		const agg = (sr_od_aggregates || {})[invoice];
		if (!agg || !agg.order) {
			frappe.msgprint(__("No line items recorded for {0}.", [invoice]));
			return;
		}
		const o = agg.order;
		const esc = (s) => frappe.utils.escape_html(String(s == null ? "" : s));
		const cur = (v) => format_currency(flt(v));
		const head = [
			o.posting_date ? frappe.datetime.str_to_user(o.posting_date) : null,
			o.channel ? esc(o.channel) : null,
			o.order_ref ? `${esc(__("Order Ref"))} #${esc(o.order_ref)}` : null,
		].filter(Boolean).join(", ");

		// Net Sales is gross of the trade-in, so every figure between it and Total is named: they add up to Total.
		const summary = [
			[__("Net Sales"), cur(o.net_sales)],
			...(flt(o.trade_in_net) ? [[__("Trade-in"), cur(o.trade_in_net)]] : []),
			[__("Sales Tax"), cur(agg.charges.salesTax)],
			...(flt(agg.charges.excise) ? [[__("Excise Tax"), cur(agg.charges.excise)]] : []),
			[__("Shipping"), cur(agg.charges.shipping)],
			...agg.charges.unclassified.map((u) => [esc(u.label), sr_note(cur(u.amount), SR_TIPS.unclassified, true)]),
			[__("Total"), cur(o.total)],
			// A negative ticket: the store paid the customer the difference.
			...(flt(o.trade_in_payout) ? [[__("Paid to customer"), cur(o.trade_in_payout)]] : []),
			[__("Cost"), cur(o.cost)],
			[__("Goods Profit"), cur(o.profit)],
			[__("Margin %"), `${sr_order_margin(o).toFixed(1)}%`],
		].map(([l, v]) => `<div><div class="text-muted">${l}</div>${v}</div>`).join("");

		const lineRows = agg.lines.map((ln) => {
			const item = `${esc(ln.item_name || ln.item_code || "")}${ln.item_code && ln.item_name ? ` <span class="text-muted">${esc(ln.item_code)}</span>` : ""}`;
			const serial = ln.serial_no ? (ln.double_sale ? sr_note(esc(ln.serial_no), SR_TIPS.double_sale, true) : esc(ln.serial_no)) : "—";
			const cost_tip = ln.missing_cost ? SR_TIPS.missing_cost : ln.unledgered_cost ? SR_TIPS.unledgered_cost : "";
			const cost = cost_tip ? sr_note(cur(ln.cost), cost_tip, true) : cur(ln.cost);
			const profit = ln.is_consignment ? sr_note(cur(ln.profit), SR_TIPS.consignment) : cur(ln.profit);
			const num = (v) => `<td class="text-right text-nowrap">${v}</td>`;
			return `<tr><td>${item}</td><td class="text-nowrap">${serial}</td>${[flt(ln.qty), cur(ln.unit_price), cur(ln.net_amount), cost, profit].map(num).join("")}</tr>`;
		}).join("");

		const footer = sr_order_footer(agg.flags);
		const html = `
			<p class="text-muted">${head}</p>
			<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(100px,1fr));gap:12px;margin-bottom:16px">${summary}</div>
			<div style="overflow-x:auto"><table class="table table-sm" style="margin:0"><thead><tr>
				<th>${__("Item")}</th><th>${__("Serial")}</th><th class="text-right">${__("Qty")}</th>
				<th class="text-right">${__("Price")}</th><th class="text-right">${__("Net")}</th>
				<th class="text-right">${__("Cost")}</th><th class="text-right">${__("Profit")}</th>
			</tr></thead><tbody>${lineRows || `<tr><td colspan="7" class="text-muted">${__("No line items recorded.")}</td></tr>`}</tbody></table></div>
			${footer.clean ? "" : `<p style="margin-top:12px;color:var(--orange-600)">${esc(footer.text)}</p>`}`;

		const d = new frappe.ui.Dialog({
			title: `${esc(o.invoice)}, ${esc(o.customer || "")}`,
			size: "large",
			fields: [{ fieldtype: "HTML", options: html }],
		});
		if (o.voucher_type && o.invoice) d.set_primary_action(__("Open invoice"), () => frappe.set_route("Form", o.voucher_type, o.invoice));
		d.show();
	} catch (e) {
		frappe.msgprint(__("Could not open the order detail."));
	}
}

if (typeof frappe !== "undefined") {
	frappe.query_reports["Sales Report"] = {
		// Declaration order == render order (Frappe lays filters out left→right).
		// Grouped for a clean mental model: Period → View → Segment.
		filters: [
			// --- Period ---
			{
				fieldname: "period_preset",
				label: __("Period"),
				fieldtype: "Select",
				// Quick range: fills from/to on change. from/to stay the
				// reqd source of truth — this only pre-fills them, so saved filters and
				// deep links are unaffected. Plain-language options, no "MTD"-style
				// jargon (P-D). A manual date edit falls this back to "Custom".
				options: ["Custom", "Today", "This Week", "This Month", "Last Month", "This Quarter", "Year to Date"].join("\n"),
				default: "Custom",
				on_change() {
					sr_apply_preset();
				},
			},
			{
				fieldname: "from_date",
				label: __("From"),
				fieldtype: "Date",
				default: frappe.datetime.month_start(),
				reqd: 1,
				on_change() {
					sr_revert_preset_to_custom();
				},
			},
			{
				fieldname: "to_date",
				label: __("To"),
				fieldtype: "Date",
				default: frappe.datetime.get_today(),
				reqd: 1,
				on_change() {
					sr_revert_preset_to_custom();
				},
			},
			// --- View ---
			{
				fieldname: "view",
				label: __("View"),
				fieldtype: "Select",
				// Stored VALUES are unchanged (Python dispatch keys off them); only the
				// display LABELS are friendlier. "Order" is the original
				// invoice-per-row view (byte-for-byte unchanged). "Order Detail" expands
				// each order into indented product/shipping/tax child rows. "Product" is
				// the flat order×product table for the CPA tax CSV.
				options: [
					{ value: "Order", label: __("Orders") },
					{ value: "Order Detail", label: __("Orders + line detail") },
					{ value: "Product", label: __("Tax lines (CSV export)") },
				],
				default: "Order",
			},
			// --- Segment ---
			{
				fieldname: "channel",
				label: __("Channel"),
				fieldtype: "Select",
				// The channels _channel() can return, and the only values
				// _apply_channel_filter can be sent; blank = all. (Replaces the old
				// 2-way POS/Order set; the Python filter still accepts a legacy
				// "Order" value as all direct SIs.) A channel missing from this list
				// is a branch on the server nothing can reach.
				options: ["", "POS", "Web", "GunBroker", "Manual"].join("\n"),
				default: "",
			},
			{
				fieldname: "product_type",
				label: __("Product Type"),
				fieldtype: "Select",
				// Values must match the report's Python checks ("Firearms" /
				// "Non-Firearms"); blank = all.
				options: ["", "Firearms", "Non-Firearms"].join("\n"),
				default: "",
			},
		],

		// Toolbar buttons: the column picker and the flags dialog.
		onload(report) {
			report.page.add_inner_button(__("Columns"), sr_open_column_picker);
			report.page.add_inner_button(__("Flags…"), sr_open_flags_help);
			sr_watch_grid_height(report);
		},

		// Order Detail is NO LONGER a tree — it renders as a clean order
		// master grid, with each order's lines in an on-demand Dialog. No view uses
		// treeView now. Column sort is disabled for Order Detail ONLY: its M2
		// reshape breaks native sort (see sr_datatable_sortable); Order / Product keep
		// their native sort.
		get_datatable_options(options) {
			const view = frappe.query_report.get_filter_value("view");
			return Object.assign(options, { treeView: false, sortable: sr_datatable_sortable(view) });
		},

		// Re-apply the saved per-view column preference after every render. The
		// server re-run resets all columns to visible on each refresh/filter change,
		// so this replays the user's hidden set. Convergence guard: if the live
		// hidden set already matches the saved set, do nothing — so the render it
		// triggers settles after exactly one extra pass instead of looping forever.
		after_datatable_render(datatable) {
			// The flag-card split tooltip, before the convergence early-return so it is there once the replay settles.
			sr_set_flag_card_tooltip();
			// Deferred to the next frame (see sr_fit_grid_height) — every pass asks,
			// the last one wins.
			sr_fit_grid_height();
			// Order Detail master-grid reshape (client aggregation). Cache
			// aggregates + augment order rows + add the FE Lines / Margin columns FIRST;
			// if columns were just added, re-render once so they appear, then let the
			// next pass continue.
			if (sr_is_order_detail() && sr_order_detail_prepare()) {
				sr_force_datatable_rebuild();
				return;
			}
			// Replay the saved / curated-default hidden set — the server re-run resets
			// every column to visible on each refresh. sr_read_hidden already prunes to
			// the live columns, so the guard converges after one extra pass instead of
			// looping forever.
			const saved = sr_read_hidden();
			if (!sr_sets_equal(saved, sr_live_hidden_set())) {
				sr_apply_hidden(saved);
				frappe.query_report.render_datatable();
				return;
			}
			// Converged. Order Detail post-step: (re)bind the Lines clicks. Child
			// rows are already gone from the datatable data (removed in prepare, M2),
			// so no DOM hiding is needed — a native sort/column-resize re-render can't
			// resurface them.
			if (sr_is_order_detail()) {
				sr_bind_lines_click(datatable);
			}
		},

		formatter(value, row, column, data, default_formatter) {
			value = default_formatter(value, row, column, data);
			if (!data) return value;
			// Whole quantities without decimals (the report grid forces them).
			if (column.fieldname === "qty" && data.qty != null) value = frappe.format(data.qty, { fieldtype: "Float" });

			// --- Identity columns that FULLY replace the cell (returned first). ---
			// Order Ref (#woo / — for POS): the Order view and the Order
			// Detail master grid both carry order_ref on their order rows.
			if (
				(sr_current_view() === "Order" || sr_is_order_detail()) &&
				column.fieldname === SR_COL_ORDER_REF
			) {
				const r = sr_order_ref_display(data[SR_COL_ORDER_REF]);
				const inner = r.muted
					? `<span class="text-muted">${r.text}</span>`
					: frappe.utils.escape_html(r.text);
				return data.is_total ? `<b>${inner}</b>` : inner;
			}
			// Serial (truncate + title) — Order view ONLY; the product views' own
			// serial_no column is the full CSV serial and is left untouched.
			if (sr_current_view() === "Order" && column.fieldname === SR_COL_SERIALS) {
				const s = sr_serial_summary(data[SR_COL_SERIALS]);
				let inner;
				if (s.text === "—") {
					inner = `<span class="text-muted">—</span>`;
				} else if (s.truncated) {
					inner = `<span title="${frappe.utils.escape_html(s.title)}">${frappe.utils.escape_html(s.text)}</span>`;
				} else {
					inner = frappe.utils.escape_html(s.text);
				}
				if (data.double_sale && !data.is_total) inner = sr_note(inner, SR_TIPS.double_sale, true);
				return data.is_total ? `<b>${inner}</b>` : inner;
			}

			// --- Order Detail "Lines" drill-down cell: the N lines
			// entry, fully replacing the cell. Only order rows carry it (child rows are
			// hidden; the Total row shows none). ---
			if (sr_is_order_detail() && column.fieldname === "lines_cell") {
				if (data.is_total || data.row_kind !== "order") return "";
				const agg = (sr_od_aggregates || {})[data.invoice];
				if (!agg) return "";
				const hasFlag = agg.flags.missingCost > 0 || agg.flags.taxMismatch || agg.flags.unclassified > 0
					|| agg.flags.doubleSale > 0 || agg.flags.unledgered > 0;
				return sr_lines_cell_html(data.invoice, agg.lineCount, hasFlag);
			}

			if (data.is_total) value = `<b>${value}</b>`;
			// Loss → red profit / margin.
			if (
				(column.fieldname === "profit" || column.fieldname === "margin") &&
				flt(data[column.fieldname]) < 0
			) {
				value = `<span style="color:var(--red-600)">${value}</span>`;
			}
			// Cost we couldn't fully resolve: flag the Cost cell so the inflated profit is obviously an estimate.
			if (column.fieldname === "cost" && data.missing_cost) value = sr_note(value, SR_TIPS.missing_cost, true);
			else if (column.fieldname === "cost" && data.unledgered_cost) value = sr_note(value, SR_TIPS.unledgered_cost, true);
			if (column.fieldname === "serial_no" && data.double_sale) value = sr_note(value, SR_TIPS.double_sale, true);
			// Per-line tax (item_wise_tax_details) disagrees with the charged
			// post-discount sales tax — a real item-wise/GL anomaly to audit.
			if ((column.fieldname === "line_tax" || column.fieldname === "sales_tax") && data.tax_mismatch) {
				value = sr_note(value, SR_TIPS.tax_mismatch, true);
			}
			// Fail-closed: a charge on an account that is neither sales tax nor
			// shipping gets its own row (never folded into tax), marked on the whole row.
			if (data.row_kind === "unclassified") value = sr_note(value, SR_TIPS.unclassified, true);
			// A trade-in: the credit line's negative amounts, and the ORDER row whose Net Sales
			// is gross of the allowance while Total stays the charged amount.
			if (data.is_trade_in && !data.is_total && ["net_amount", "line_tax", "net_sales"].includes(column.fieldname)) {
				value = sr_note(value, `${__("Trade-in")} ${format_currency(Math.abs(flt(data.trade_in_net)))}. ${__(SR_TIPS.trade_in)}`);
			}
			// "Mixed" category → tooltip listing the real item groups.
			// category_detail is an additive BE key; absent → no tooltip (graceful).
			if (column.fieldname === "category" && data.category === "Mixed" && data.category_detail) {
				value = `<span title="${frappe.utils.escape_html(data.category_detail)}">${value}</span>`;
			}
			// Consignment gun: the profit is the store's commission, not full margin.
			if (column.fieldname === "profit" && data.is_consignment) value = sr_note(value, SR_TIPS.consignment);
			return value;
		},
	};
}

// Node unit tests import the pure kernel (no DOM / Frappe). Harmless in the
// browser, where `module` is undefined.
if (typeof module !== "undefined" && module.exports) {
	module.exports = {
		SR_LOCK_FIELD,
		sr_normalize_hidden,
		sr_hidden_set_of,
		sr_apply_hidden_to,
		sr_sets_equal,
		sr_build_column_options,
		sr_default_hidden,
		sr_prune_to_columns,
		sr_parse_serials,
		sr_serial_summary,
		sr_order_ref_display,
		sr_preset_range,
		sr_flag_counts,
		sr_flag_tooltip,
		sr_set_flag_card_tooltip,
		sr_aggregate_orders,
		sr_order_margin,
		sr_order_footer,
		sr_lines_cell_html,
		sr_flag_counts_from_aggregates,
		sr_order_detail_prepare,
		sr_is_activation_key,
		sr_datatable_sortable,
		sr_grid_height_css,
		sr_grid_rule_css,
		SR_COL_ORDER_REF,
		SR_COL_SERIALS,
	};
}
