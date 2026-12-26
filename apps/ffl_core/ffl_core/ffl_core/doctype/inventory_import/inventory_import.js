// Inventory Import: Download Template → attach → Preview → Import.
const II = 'ffl_core.ffl_core.doctype.inventory_import.inventory_import.';
const II_TEMPLATE = '/assets/ffl_core/templates/inventory-import-template.csv';

frappe.ui.form.on('Inventory Import', {
	setup(frm) {
		frappe.realtime.on('inventory_import_done', () => frm.reload_doc());
	},
	refresh(frm) {
		frm.disable_save();
		const wh = frm.doc.__onload && frm.doc.__onload.default_warehouse;
		// Shown, not saved: set_value would run the handler below, and the server falls back to the same warehouse.
		if (!frm.doc.warehouse && wh) {
			frm.doc.warehouse = wh;
			frm.refresh_field('warehouse');
		}
		frm.add_custom_button(__('Download Template'), () => window.open(II_TEMPLATE));
		if (frm.doc.csv_file) {
			frm.add_custom_button(__('Preview'), () => iiStart(frm, 'preview'));
		}
		const last = frm.doc.last_run ? JSON.parse(frm.doc.last_run) : null;
		if (!last) return;
		const preview = last.mode === 'preview';
		const when = moment(last.finished_at).format('MMM D, h:mm A');
		iiRender(frm, last, preview ? __('Preview, {0}', [when]) : __('Last import, {0}', [when]));
		// Import only what this preview showed: same file, warehouse and date.
		const current = preview && !last.error && last.csv_file === frm.doc.csv_file
			&& last.warehouse === frm.doc.warehouse && last.posting_date === frm.doc.posting_date;
		const c = (last.summary || {}).counts || {};
		const ready = (c.matched || 0) + (c.catalog || 0) + (c.new || 0);
		if (current && ready) {
			frm.add_custom_button(__('Import {0}', [ffl.count(ready, 'row', 'rows')]), () => frappe.confirm(
				__('Import {0} worth {1} into {2} as opening stock of {3}?',
					[ffl.count(last.summary.units, 'unit', 'units'), format_currency(last.summary.value), last.warehouse,
						frappe.datetime.str_to_user(last.posting_date)]),
				() => iiStart(frm, 'import'))).removeClass('btn-default').addClass('btn-primary');
		}
	},
	csv_file: (frm) => frm.save(),
	warehouse: (frm) => frm.save(),
	posting_date: (frm) => frm.save(),
});

function iiStart(frm, mode) {
	const before = frm.doc.last_run;
	frappe.call({
		method: II + 'start',
		args: { mode },
		callback() {
			frm.clear_custom_buttons();
			frm.get_field('result').$wrapper.html(`<p class="text-muted">${
				mode === 'preview' ? __('Checking every row...') : __('Importing...')}</p>`);
			iiWait(frm, before);
		},
	});
}

// The realtime event reloads the page; this covers a site without a socket server.
function iiWait(frm, before) {
	setTimeout(() => frappe.db.get_value('Inventory Import', 'Inventory Import', 'last_run').then((r) => {
		if (r.message.last_run !== before) frm.reload_doc();
		else iiWait(frm, before);
	}), 4000);
}

function iiRender(frm, res, title) {
	const $w = frm.get_field('result').$wrapper.empty();
	if (!res) return;
	const esc = frappe.utils.escape_html;
	if (res.error) {
		$w.html(`<div class="alert alert-danger">${esc(res.error)}</div>`);
		return;
	}
	const c = res.summary.counts;
	const counts = [
		[__('Existing items'), c.matched],
		[__('From distributor catalog'), c.catalog],
		[__('New items'), c.new],
		[__('Skipped'), c.skipped, 'orange'],
		[__('Errors'), c.error, 'red'],
		[__('Units'), res.summary.units],
		[__('At cost'), format_currency(res.summary.value)],
	].map(([label, n, color]) => `<tr><td>${label}</td><td class="text-right"${
		n && color ? ` style="color:var(--${color}-600)"` : ''}>${n}</td></tr>`).join('');
	const problems = res.rows.filter((r) => r.outcome === 'skipped' || r.outcome === 'error');
	const table = problems.length ? `
		<table class="table table-bordered table-sm" style="margin-top:12px">
			<thead><tr><th>${__('Line')}</th><th>${__('UPC')}</th><th>${__('Name')}</th><th>${__('Problem')}</th></tr></thead>
			<tbody>${problems.map((r) => `<tr><td>${r.line}</td><td>${esc(r.upc || '')}</td><td>${esc(r.name || '')}</td><td>${esc(r.message || '')}</td></tr>`).join('')}</tbody>
		</table>` : '';
	const recs = (res.reconciliations || []).map((n) => `<a href="/app/stock-reconciliation/${encodeURIComponent(n)}">${esc(n)}</a>`).join(', ');
	$w.html(`
		<h5>${esc(title)} <button class="btn btn-xs btn-default ii-report" style="margin-left:8px">${__('Download Report')}</button></h5>
		<table class="table table-sm" style="max-width:360px;font-variant-numeric:tabular-nums"><tbody>${counts}</tbody></table>
		${recs ? `<p>${__('Stock Reconciliation')}: ${recs}</p>` : ''}
		${table}`);
	$w.find('.ii-report').on('click', () => iiReport(res.rows));
}

function iiReport(rows) {
	const cols = ['line', 'upc', 'name', 'outcome', 'item_code', 'qty', 'cost', 'message'];
	const cell = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
	const text = [cols.join(','), ...rows.map((r) => cols.map((c) => cell(r[c])).join(','))].join('\n');
	const a = document.createElement('a');
	a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
	a.download = 'inventory-import-report.csv';
	a.click();
	URL.revokeObjectURL(a.href);
}
