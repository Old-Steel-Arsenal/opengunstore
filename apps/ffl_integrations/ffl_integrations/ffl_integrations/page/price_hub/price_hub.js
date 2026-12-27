// Price Hub — look a product up, compare what each enabled distributor charges and
// has charged, see what this store paid, holds, has on order and sells, and put it
// in the distributor order cart (public/js/distributor_cart.js, shared with
// Distributor Orders). With nothing looked up it lists what the distributors' feeds
// showed lately: costs that fell and stock running out.
//
// Search and offers: ffl_integrations.distributor.api.search. Cost history, the
// store's record and the lists: ffl_integrations.distributor.price_hub.
//
// A product has its own address (price-hub/<UPC>), so a reload, Back and a link
// from an Item all land on it.

frappe.pages['price-hub'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Price Hub'), single_column: true });
	wrapper.app = new PriceHubApp(page);
};

// Shown again — from Distributor Orders (the cart may have changed there), or by a
// link naming a product.
frappe.pages['price-hub'].on_page_show = function (wrapper) {
	if (wrapper.app) wrapper.app.shown();
};

const PERIODS = [[30, '30 days'], [90, '90 days'], [365, '1 year'], [0, 'All']];
const SERIES_COLORS = ['var(--blue-500)', 'var(--orange-500)', 'var(--green-500)',
	'var(--purple-500)', 'var(--red-500)', 'var(--cyan-500)'];
const SIGNALS = [['cost_drop', 'Cost drops'], ['stockout', 'Running out'], ['fast_depletion', 'Selling fast']];

class PriceHubApp {
	constructor(page) {
		this.page = page;
		this.rows = [];
		this.at = -1;         // the highlighted search result
		this.row = null;      // the opened search row
		this.detail = null;   // price_hub.detail for it
		this.days = 90;
		this.cart = ffl_integrations.cart.load();
		ffl_integrations.cart.watch(() => this.reloadCart());
		this.$body = $(`
			<div class="price-hub">
				<style>
					.price-hub { max-width: 1100px; margin: 0 auto; padding: 4px 16px 80px; }
					.price-hub .cols { display: grid; grid-template-columns: 300px minmax(0, 1fr); gap: 20px; margin-top: 14px; }
					@media (max-width: 800px) { .price-hub .cols { grid-template-columns: minmax(0, 1fr); } }
					/* The only result, opened: nothing to choose between, the product takes the row. */
					.price-hub .cols.solo { grid-template-columns: minmax(0, 1fr); }
					.price-hub .cols.solo .hits { display: none; }
					.price-hub .hit { display: flex; width: 100%; gap: 10px; align-items: center; padding: 8px;
						border: 0; border-radius: var(--border-radius-md); background: none; text-align: left; }
					.price-hub .hit:hover, .price-hub .hit.at, .price-hub .hit.on { background: var(--subtle-fg); }
					.price-hub .hit.out, .price-hub tr.out td, .price-hub .muted { color: var(--text-muted); }
					.price-hub .img { background: var(--subtle-fg); border-radius: var(--border-radius-md); flex: none; overflow: hidden; }
					.price-hub .img img { width: 100%; height: 100%; object-fit: contain; display: block; }
					.price-hub .thumb { width: 40px; height: 40px; }
					.price-hub .photo { width: 140px; height: 140px; }
					.price-hub .btn-photo { width: 100%; height: 100%; }
					.price-hub .head { display: flex; flex-wrap: wrap; gap: 16px; margin-bottom: 16px; }
					.price-hub h3, .price-hub h4 { margin: 0; font-size: 14px; font-weight: 600; }
					.price-hub .facts { display: flex; flex-wrap: wrap; gap: 8px 32px; font-variant-numeric: tabular-nums; }
					.price-hub table { width: 100%; }
					.price-hub th, .price-hub td { padding: 8px; border-bottom: 1px solid var(--border-color); vertical-align: top; }
					.price-hub th { font-weight: 400; color: var(--text-muted); }
					.price-hub .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
					.price-hub .offers { overflow-x: auto; }
					.price-hub .offers .muted { white-space: normal; }
					@media (max-width: 600px) {
						.price-hub .wide { display: none; }
						.price-hub .offers td:last-child { white-space: normal; }
					}
					.price-hub .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
					.price-hub input.qty { width: 64px; display: inline-block; text-align: right; }
					.price-hub .bar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin: 24px 0 8px; }
					.price-hub .chart svg { width: 100%; display: block; }
					.price-hub .chart text { font-size: 11px; fill: var(--text-muted); }
					.price-hub .readout { min-height: 21px; }
					.price-hub .readout span { margin-right: 14px; white-space: nowrap; }
					.price-hub .block { margin-top: 24px; }
					.price-hub .signals { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 24px; margin-top: 16px; }
				</style>
				<input type="text" class="form-control search-box" autocomplete="off"
					aria-label="${__('Search catalog')}" placeholder="${__('UPC, SKU, manufacturer or model')}">
				<div class="signals"></div>
				<div class="cols"><div class="hits"></div><div class="product"></div></div>
			</div>`);
		$(this.page.body).append(this.$body);
		this.$box = this.$body.find('.search-box');
		this.$box.on('input', frappe.utils.debounce(() => this.search(), 300));
		this.$box.on('keydown', (e) => this.onKey(e));
		this.renderCartButton();
		this.loadSignals();
		if (window.ffl && ffl.capabilities) ffl.capabilities.refresh().then(() => this._catalogNotice());
		this.shown();
	}

	_catalogNotice() {
		if (!(window.ffl && ffl.capabilities && ffl.capabilities.isOff('catalog'))) return false;
		this.$body.find('.signals').empty();
		this.$body.find('.hits').html(ffl.capabilities.notice('catalog'));
		return true;
	}

	reloadCart() {
		this.cart = ffl_integrations.cart.load();
		this.renderCartButton();
		if (this.row) this.renderProduct();
	}

	shown() {
		this.cart = ffl_integrations.cart.load();
		this.renderCartButton();
		const key = frappe.get_route()[1] || '';
		if (key && (!this.row || ffl_integrations.cart.keyOf(this.row) !== key)) {
			// A product without a UPC is addressed <distributor>:<SKU>; the SKU finds it.
			this.$box.val(key.includes(':') ? key.split(':').pop() : key);
			this.search(true);
		} else if (this.row) {
			this.renderProduct();
		}
		this.$box.trigger('focus');
	}

	// ------------------------------------------------------------ cart

	renderCartButton() {
		const n = this.cart.reduce((s, c) => s + c.qty, 0);
		this.page.set_primary_action(n ? __('Cart ({0})', [n]) : __('Cart'),
			() => frappe.set_route('distributor-restock'));
	}

	addToCart(distributor, qty) {
		const was = this.cart.find((c) => c.key === ffl_integrations.cart.keyOf(this.row));
		if (qty > 0 && was && was.pick !== distributor) {
			// One line a product: adding from another distributor moves what was there.
			frappe.show_alert({ indicator: 'orange', message: __('Moved {0} from {1} to {2}',
				[was.qty, esc(was.pick), esc(distributor)]) });
		}
		ffl_integrations.cart.add(this.cart, this.row, qty, qty > 0 ? distributor : null);
		ffl_integrations.cart.save(this.cart);
		this.renderCartButton();
		this.renderProduct();
	}

	// ------------------------------------------------------------ lists

	loadSignals() {
		frappe.call({
			method: 'ffl_integrations.distributor.price_hub.signals',
			callback: (r) => { this.signals = r.message || {}; this.renderSignals(); },
		});
	}

	// Only while nothing is looked up: the lists are where a visit starts.
	renderSignals() {
		const $s = this.$body.find('.signals');
		if (this.row || this.rows.length || (this.$box.val() || '').trim() || !this.signals) { $s.empty(); return; }
		$s.html(SIGNALS.map(([name, title]) => {
			const rows = this.signals[name] || [];
			if (!rows.length) return '';
			// A product without a UPC is addressed <distributor>:<SKU>, see shown().
			const body = rows.map((r) => `<tr>
				<td><a href="/desk/price-hub/${encodeURIComponent(r.upc || `${r.distributor}:${r.sku}`)}">${esc(r.name || r.sku)}</a>
					<div class="muted">${esc(r.distributor)}</div></td>
				<td class="num">${signalFigure(name, r)}</td></tr>`).join('');
			return `<div><h4>${__(title)}</h4><table><tbody>${body}</tbody></table></div>`;
		}).join(''));
	}

	// ------------------------------------------------------------ search

	// open: open the result when the search comes back (Enter, a scan, a link) —
	// the only one, else the first.
	search(open) {
		const q = (this.$box.val() || '').trim();
		if (this._catalogNotice()) {
			// The browser's copy may be old: someone can have set the catalog up since the desk was loaded.
			ffl.capabilities.refresh().then(() => {
				if (!ffl.capabilities.isOff('catalog')) this.search(open);
			});
			return;
		}
		const seq = this._searchSeq = (this._searchSeq || 0) + 1;
		// Kept until a search comes back: the keystrokes before Enter leave a debounced
		// search behind, and it is that one's answer which arrives.
		if (open) this._openNext = true;
		if (q.length < 2) {
			this._openNext = false;
			this.rows = [];
			this.row = null;
			this.$body.find('.hits, .product').empty();
			this.setRoute('');
			this.renderSignals();
			return;
		}
		frappe.call({
			method: 'ffl_integrations.distributor.api.search',
			args: { query: q, limit: 15 },
			// No answer is coming for this one: what is typed next opens nothing by itself.
			error: () => { this._openNext = false; },
			callback: (r) => {
				if (seq !== this._searchSeq) return;   // a newer query is on its way
				this.rows = (r.message || []).filter((row) => row.offers && row.offers.length);
				this.at = -1;
				this.renderSignals();
				this.renderHits();
				const opening = this._openNext;
				this._openNext = false;
				if (this.rows.length && opening) this.select(this.rows[0]);
			},
		});
	}

	onKey(e) {
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			if (!this.rows.length) return;
			e.preventDefault();
			this.at = (this.at + (e.key === 'ArrowDown' ? 1 : -1) + this.rows.length) % this.rows.length;
			this.renderHits();
		} else if (e.key === 'Enter') {
			e.preventDefault();
			if (this.rows[this.at]) { this.select(this.rows[this.at]); return; }
			// A scanner types the UPC and presses Enter before the search has gone out.
			this.search(true);
		}
	}

	renderHits() {
		const $h = this.$body.find('.hits');
		const key = this.row && ffl_integrations.cart.keyOf(this.row);
		// By its key, not the object: a search that comes back with the open product is new rows.
		this.$body.find('.cols').toggleClass('solo',
			this.rows.length === 1 && ffl_integrations.cart.keyOf(this.rows[0]) === key);
		if (!this.rows.length) { $h.html(`<div class="muted">${__('No matches.')}</div>`); return; }
		$h.html(this.rows.map((row, i) => {
			const inStock = row.offers.some((o) => o.qty > 0);
			return `<button type="button" class="hit ${ffl_integrations.cart.keyOf(row) === key ? 'on' : ''} ${i === this.at ? 'at' : ''}
					${inStock ? '' : 'out'}" data-i="${i}">
				${image(row.image_url, 'thumb')}
				<div><div>${esc(row.item_name || row.model || '')}</div>
					<div class="muted">${inStock ? __('from {0}', [money(row.offers[0].cost)]) : __('Out of stock')}</div></div>
			</button>`;
		}).join(''));
		$h.find('.hit').on('click', (e) => this.select(this.rows[$(e.currentTarget).data('i')]));
	}

	// ------------------------------------------------------------ product

	select(row) {
		this.row = row;
		this.detail = null;
		this.shortened = false;
		this.qty = {};
		this.setRoute(ffl_integrations.cart.keyOf(row));
		this.renderSignals();
		this.renderHits();
		this.renderProduct();
		this.loadDetail();
	}

	setRoute(key) {
		if ((frappe.get_route()[1] || '') !== key) frappe.set_route(...['price-hub', key].filter(Boolean));
	}

	loadDetail() {
		const row = this.row;
		const first = row.offers[0];
		const asked = this.days;
		const seq = this._detailSeq = (this._detailSeq || 0) + 1;
		frappe.call({
			method: 'ffl_integrations.distributor.price_hub.detail',
			args: { upc: row.upc, sku: first.sku, distributor: first.distributor, days: asked },
			callback: (r) => {
				// Another product, or another period, was asked for meanwhile.
				if (row !== this.row || seq !== this._detailSeq) return;
				this.detail = r.message || {};
				// Everything kept was too much to return: the server read a year instead.
				const read = this.detail.trend ? this.detail.trend.days : asked;
				this.shortened = read !== asked;
				this.days = read;
				this.renderProduct();
			},
		});
	}

	renderProduct() {
		const row = this.row;
		const d = this.detail || {};
		const series = (d.trend && d.trend.series) || [];
		const of = (name) => series.find((s) => s.distributor === name);
		const color = (name) => {
			const i = series.findIndex((s) => s.distributor === name);
			return i < 0 ? 'var(--gray-400)' : SERIES_COLORS[i % SERIES_COLORS.length];
		};
		const period = PERIODS.find(([days]) => days === this.days)[1];
		const line = this.cart.find((c) => c.key === ffl_integrations.cart.keyOf(row));
		const offers = row.offers.map((o, i) => {
			const mine = line && line.pick === o.distributor;
			const s = of(o.distributor);
			const note = [
				s && atLow(s) ? (this.days ? __('lowest in {0}', [__(period)]) : __('lowest')) : '',
				s && (s.state === 'stale' || s.state === 'incomplete') ? __('history not current') : '',
			].filter(Boolean).join(', ');
			const byCase = o.units_per_case > 0 && o.case_cost > 0 && o.case_cost < o.cost
				? `<div class="muted">${__('{0} by the case of {1}', [money(o.case_cost), o.units_per_case])}</div>` : '';
			return `<tr class="${o.qty > 0 ? '' : 'out'}" data-house="${esc(o.distributor)}">
				<td><span class="dot" style="background:${color(o.distributor)}"></span>${esc(o.distributor)}
					${note ? `<div class="muted">${note}</div>` : ''}</td>
				<td class="num">${money(o.cost)}${byCase}</td>
				<td class="num wide">${atMap(row.map, o.cost)}</td>
				<td class="num">${o.qty}</td>
				<td class="num">${orderCell(o, mine ? line.qty : 0, this.qty[o.distributor])}</td>
			</tr>`;
		}).join('');
		// Drawn at the width it is shown at, so its text is not scaled with it.
		const width = Math.max(480, Math.round(this.$body.find('.product').width()) || 720);
		const plot = this.detail ? chart(series, color, width) : null;
		// The product is drawn again when its history arrives: a keyboard on the periods stays there.
		const onPeriods = $(document.activeElement).closest('.periods').length > 0;
		this.$body.find('.product').html(`
			<div class="head">
				${row.image_url ? `<div class="img photo">${ffl_integrations.photo.html(row.image_url, row.item_name)}</div>` : ''}
				<div>
					<h3>${esc(row.item_name || '')}</h3>
					<div class="muted">${esc(row.upc || row.offers[0].sku || '')}</div>
					<div class="facts" style="margin-top:12px">${fact(__('MAP'), money(row.map))}${fact(__('MSRP'), money(row.msrp))}</div>
				</div>
			</div>
			<div class="offers">
			<table><thead><tr><th>${__('Distributor')}</th><th class="num">${__('Cost')}</th>
				<th class="num wide">${__('Margin at MAP')}</th><th class="num">${__('Stock')}</th><th></th></tr></thead>
				<tbody>${offers}</tbody></table></div>
			<div class="bar"><h4>${__('Cost history')}</h4>
				<span>${this.shortened ? __('Too much to draw. Showing 1 year.') : ''}</span><span class="periods"></span></div>
			<div class="chart">${plot ? plot.html : ''}</div>
			<div class="readout"></div>
			${store(d.store)}`);
		const $p = this.$body.find('.product');
		ffl_integrations.photo.bind($p);
		if (plot && plot.bind) plot.bind($p.find('.chart svg'), $p.find('.readout'));
		$p.find('input.qty').on('change', (e) => {
			this.qty[$(e.currentTarget).closest('tr').data('house')] = Math.max(1, parseInt($(e.currentTarget).val(), 10) || 1);
		});
		$p.find('.btn-add').on('click', (e) => {
			const $tr = $(e.currentTarget).closest('tr');
			this.addToCart($tr.data('house'), Math.max(1, parseInt($tr.find('input.qty').val(), 10) || 1));
		});
		$p.find('.btn-undo').on('click', () => this.addToCart(null, -line.qty));
		const tabs = new frappe.ui.TabButtons({
			label: __('Cost history'), value: this.days, options: PERIODS.map(([value, label]) => ({ value, label: __(label) })),
			on_change: (days) => {
				this.days = days;
				this.shortened = false;
				this.detail = Object.assign({}, this.detail, { trend: null });
				this.renderProduct();
				this.loadDetail();
			},
		});
		$p.find('.periods').append(tabs.$el);
		if (onPeriods) tabs.selected.el.focus();
	}
}

// What the buyer can do with an offer: take back what is in the cart, and add more
// while the distributor has any.
function orderCell(o, inCart, qty) {
	const undo = inCart ? `<span class="muted">${__('{0} in cart', [inCart])}</span>
		<button class="btn btn-xs btn-default btn-undo">${__('Remove')}</button> ` : '';
	const add = o.qty > 0 ? `<input type="number" min="1" value="${qty || 1}" class="form-control qty" aria-label="${__('Qty')}">
		<button class="btn btn-xs btn-default btn-add">${__('Add')}</button>` : '';
	return undo + add;
}

// The cost now is the lowest the window saw — and the window saw it move.
function atLow(s) {
	return s.last_cost != null && s.high_cost > s.low_cost && s.last_cost <= s.low_cost;
}

// What a unit sold at MAP leaves over its cost.
function atMap(map, cost) {
	if (!(map > 0) || !(cost > 0)) return '—';
	return `${money(map - cost)}<div class="muted">${(((map - cost) / map) * 100).toFixed(1)}%</div>`;
}

function signalFigure(name, r) {
	const pct = Number(r.score).toFixed(1);
	if (name === 'cost_drop') {
		return `${money(r.current_value)}<div class="muted">${__('down {0} ({1}%)', [money(r.amount), pct])}</div>`;
	}
	return `${__('{0} left', [Math.round(r.current_value)])}<div class="muted">${name === 'stockout'
		? __('{0} days of stock', [pct]) : __('{0} gone ({1}%)', [Math.round(r.amount), pct])}</div>`;
}

// What this store holds, has coming, sells and paid: null when it has no Item for the product.
function store(s) {
	if (!s) return '';
	const paid = s.receipts.length ? s.receipts[0].rate : null;
	const margin = s.price > 0 && paid != null ? `${(((s.price - paid) / s.price) * 100).toFixed(1)}%` : '—';
	const receipts = s.receipts.map((r) => `<tr><td>${frappe.datetime.str_to_user(r.posting_date)}</td>
		<td>${esc(r.supplier || '')}</td><td class="num">${r.qty}</td><td class="num">${money(r.rate)}</td></tr>`).join('');
	return `<div class="block">
		<h4 style="margin-bottom:12px">${__('This store')}</h4>
		<div class="facts">${fact(__('On hand'), s.on_hand)}${fact(__('On order'), s.on_order)}
			${fact(__('Sold in 30 days'), s.sold_30)}${fact(__('Sold in 90 days'), s.sold_90)}
			${fact(__('Last paid'), money(paid))}${fact(__('Our price'), s.price > 0 ? money(s.price) : '—')}
			${fact(__('Margin'), margin)}</div>
		${receipts ? `<table style="margin-top:12px;"><thead><tr><th>${__('Received')}</th><th>${__('From')}</th>
			<th class="num">${__('Qty')}</th><th class="num">${__('Paid')}</th></tr></thead><tbody>${receipts}</tbody></table>` : ''}
	</div>`;
}

// Round gridlines for a cost range: 1, 2 or 5 times a power of ten apart, three to six of them.
function ticks(lo, hi) {
	const raw = (hi - lo) / 4 || 1;
	const pow = Math.pow(10, Math.floor(Math.log10(raw)));
	const step = [1, 2, 5, 10].map((m) => m * pow).find((s) => s >= raw);
	const out = [];
	for (let v = Math.floor(lo / step) * step; v <= hi + step / 2; v += step) out.push(Number(v.toFixed(6)));
	// A cost that never moved still needs a band to be drawn in.
	if (out[out.length - 1] < hi || out.length < 2) out.push(Number((out[out.length - 1] + step).toFixed(6)));
	return out;
}

// A series' cost at a moment: the last sample at or before it, inside a segment that
// reaches it. null in a break between segments (the service did not observe then).
function costAt(s, t) {
	for (const seg of s.segments) {
		if (!seg.length || t < seg[0].t || t > seg[seg.length - 1].t) continue;
		let cost = seg[0].cost;
		for (const p of seg) { if (p.t <= t) cost = p.cost; else break; }
		return cost;
	}
	return null;
}

// Step lines, one per distributor: a cost holds until the next sample; a break
// between segments is time the service did not observe. {html, bind($svg, $readout)}:
// bind makes the pointer read out the day and each distributor's cost on it.
function chart(series, color, W) {
	const lines = series.map((s) => ({ distributor: s.distributor,
		segments: s.segments.map((seg) => seg.map((p) => ({ t: new Date(p.at).getTime(), cost: p.cost }))) }));
	const points = lines.flatMap((s) => s.segments.flat());
	if (!points.length) return { html: `<div class="muted">${__('No cost history yet.')}</div>` };
	const H = 190, L = 56, R = 8, T = 10, B = 24;
	const t0 = Math.min(...points.map((p) => p.t));
	const t1 = Math.max(...points.map((p) => p.t), t0 + 1);
	const marks = ticks(Math.min(...points.map((p) => p.cost)), Math.max(...points.map((p) => p.cost)));
	const lo = marks[0], hi = marks[marks.length - 1];
	const x = (t) => (L + ((t - t0) / (t1 - t0)) * (W - L - R)).toFixed(1);
	const y = (c) => (T + ((hi - c) / (hi - lo)) * (H - T - B)).toFixed(1);
	const grid = marks.map((c) => `
		<line x1="${L}" y1="${y(c)}" x2="${W - R}" y2="${y(c)}" stroke="var(--border-color)" stroke-width="1"/>
		<text x="${L - 6}" y="${Number(y(c)) + 4}" text-anchor="end">${money(c)}</text>`).join('');
	const paths = lines.map((s) => s.segments.filter((seg) => seg.length).map((seg) => {
		const path = seg.map((p, i) => (i ? `H${x(p.t)}V${y(p.cost)}` : `M${x(p.t)} ${y(p.cost)}`)).join('');
		const end = seg[seg.length - 1];
		return `<path d="${path}" fill="none" stroke="${color(s.distributor)}" stroke-width="2"/>
			<circle cx="${x(end.t)}" cy="${y(end.cost)}" r="3" fill="${color(s.distributor)}"/>`;
	}).join('')).join('');
	const day = (t) => frappe.datetime.str_to_user(frappe.datetime.obj_to_str(new Date(t)));
	const html = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${__('Cost history')}">${grid}${paths}
		<line class="cursor" x1="0" x2="0" y1="${T}" y2="${H - B}" stroke="var(--text-muted)" stroke-width="1" visibility="hidden"/>
		<text x="${L}" y="${H - 6}">${day(t0)}</text>
		<text x="${W - R}" y="${H - 6}" text-anchor="end">${day(t1)}</text></svg>`;
	const bind = ($svg, $readout) => {
		const $cursor = $svg.find('.cursor');
		$svg.on('mousemove', (e) => {
			const box = $svg[0].getBoundingClientRect();
			const px = ((e.clientX - box.left) / box.width) * W;
			const t = t0 + (Math.min(Math.max(px, L), W - R) - L) / (W - L - R) * (t1 - t0);
			$cursor.attr({ x1: x(t), x2: x(t), visibility: 'visible' });
			$readout.html(`<span>${day(t)}</span>` + lines.map((s) => {
				const c = costAt(s, t);
				return `<span><span class="dot" style="background:${color(s.distributor)}"></span>${esc(s.distributor)} ${c == null ? '—' : money(c)}</span>`;
			}).join(''));
		});
		$svg.on('mouseleave', () => { $cursor.attr('visibility', 'hidden'); $readout.empty(); });
	};
	return { html, bind };
}

function fact(label, value) {
	return `<div><div class="muted">${label}</div>${value}</div>`;
}

// A catalog image that fails to load leaves its grey box.
function image(url, cls) {
	return `<div class="img ${cls}">${url
		? `<img src="${esc(url)}" loading="lazy" onerror="this.remove()">` : ''}</div>`;
}

function esc(v) {
	return frappe.utils.escape_html(String(v == null ? '' : v));
}

function money(v) {
	return v == null || v === '' || Number(v) === 0 ? '—' : format_currency(v);
}

// The pure parts, for the Node tests (tests/js/price_hub.test.js).
if (typeof module !== 'undefined') module.exports = { ticks, costAt, atLow, orderCell };
