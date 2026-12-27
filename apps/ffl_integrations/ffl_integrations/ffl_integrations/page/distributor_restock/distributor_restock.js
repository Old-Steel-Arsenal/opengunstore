// Distributor Orders — one cart across every house + tracking of every open
// distributor order (the old single-house Distributor Restock page, Flow A).
//
// Provider-agnostic: every call goes through the whitelisted
// ffl_integrations.distributor.api.* layer (search / check_availability /
// create_orders / confirm_order / list_orders), so the page never hardcodes a
// house. Search with no house named returns one row per product with every
// enabled house's offer; each cart line defaults to the cheapest house that can
// fill it (staff can switch it). Create groups the cart by house and runs
// create_orders once per house — plan_fulfillment may SPLIT further (guns and
// accessories never mix; >400 SKUs chunk). MAP is display-only — no clamp.

frappe.pages['distributor-restock'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __('Distributor Orders'),
		single_column: true,
	});
	wrapper.app = new DistributorOrdersApp(page);
};

// Back from the Price Hub: the cart may have gained lines there.
frappe.pages['distributor-restock'].on_page_show = function (wrapper) {
	if (wrapper.app) wrapper.app.reloadCart();
};

const ORDER_TYPES = ['Stocking', 'Dropship Accessory', 'Dropship Firearm', 'Procure To Store'];
// Order status -> frappe.ui.badge's theme: only Hold and Error wait for a person.
const STATUS_THEMES = {
	Draft: 'gray', Queued: 'blue', Placed: 'blue', Acknowledged: 'blue', Hold: 'amber',
	'Partially Shipped': 'blue', Complete: 'green', Cancelled: 'gray', Error: 'red',
};

class DistributorOrdersApp {
	constructor(page) {
		this.page = page;
		// {key, upc, item_name, item_code, map, msrp, ffl_required, is_firearm, qty,
		//  offers: [{distributor, sku, cost, qty}], pick: distributor, manual: bool}
		// Kept in the browser and shared with the Price Hub (public/js/distributor_cart.js).
		this.cart = ffl_integrations.cart.load();
		ffl_integrations.cart.watch(() => this.reloadCart());
		this.$body = $(`
			<div class="dist-restock">
				<style>
					.dist-restock { max-width: 1100px; margin: 0 auto; padding: 4px 16px 80px; }
					.dist-restock .section { border: 1px solid var(--border-color); border-radius: var(--border-radius-md);
						padding: 16px; margin: 16px 0; }
					.dist-restock h3 { margin: 0 0 12px; font-size: 14px; font-weight: 600; }
					.dist-restock table { width: 100%; }
					.dist-restock th, .dist-restock td { padding: 8px; border-bottom: 1px solid var(--border-color); vertical-align: top; }
					.dist-restock th { font-weight: 400; color: var(--text-muted); white-space: nowrap; }
					.dist-restock .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
					.dist-restock .nowrap { white-space: nowrap; }
					.dist-restock .muted { color: var(--text-muted); }
					.dist-restock .warn { color: var(--orange-600); }
					.dist-restock .thumb { width: 34px; height: 34px; object-fit: contain; }
					.dist-restock input.qty { width: 64px; }
					.dist-restock select.pick { min-width: 250px; }
					.dist-restock .offer { display: grid; grid-template-columns: minmax(90px, 1fr) 80px 60px; }
					.dist-restock .offer.best { font-weight: 600; }
					.dist-restock .filters, .dist-restock .foot { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
					.dist-restock .filters select { width: auto; }
					.dist-restock .filters label { margin: 0; }
					.dist-restock .search-label { flex: 1 1 280px; }
					.dist-restock .foot { margin: 12px 0 0; }
					.dist-restock .cart-totals { display: flex; flex-wrap: wrap; gap: 4px 24px; margin-right: auto; }
					.dist-restock tr.order-row { cursor: pointer; }
					.dist-restock tr.order-lines > td { background: var(--subtle-fg); }
					.dist-restock .orders, .dist-restock .outside, .dist-restock .invoices { overflow-x: auto; }
					@media (max-width: 600px) {
						.dist-restock .wide, .dist-restock .results thead, .dist-restock .cart thead { display: none; }
						.dist-restock .results tr, .dist-restock .cart tr { display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
							padding: 12px 0; border-bottom: 1px solid var(--border-color); }
						.dist-restock .results td, .dist-restock .cart td { padding: 0; border: 0; }
						.dist-restock .full { flex: 1 0 100%; }
					}
				</style>

				<div class="tabs"></div>

				<div class="tab tab-order">
					<div class="section">
						<div class="filters">
							<label class="search-label">${__('Search catalog')}
								<input type="text" class="form-control search-box"
									placeholder="${__('UPC, SKU, manufacturer or model')}" autocomplete="off"></label>
							<label>${__('Distributor')}<select class="form-control house-filter"></select></label>
						</div>
						<div class="results"></div>
					</div>

					<div class="section">
						<h3>${__('Cart')}</h3>
						<div class="cart"></div>
						<div class="foot cart-foot">
							<div class="cart-totals"></div>
							<button class="btn btn-default btn-check">${__('Check Availability')}</button>
							<button class="btn btn-primary btn-create">${__('Create draft orders')}</button>
						</div>
					</div>

					<div class="section created" style="display:none;">
						<h3>${__('Created orders')}</h3>
						<div class="created-list"></div>
					</div>
				</div>

				<div class="tab tab-track" style="display:none;">
					<div class="section">
						<div class="filters">
							<select class="form-control t-view" aria-label="${__('Show')}">
								<option value="orders">${__('Orders')}</option>
								<option value="invoices">${__('Invoices')}</option>
							</select>
							<select class="form-control t-house" aria-label="${__('Distributor')}"></select>
							<select class="form-control t-type v-orders" aria-label="${__('Type')}"></select>
							<select class="form-control t-status v-orders" aria-label="${__('Status')}"></select>
							<label class="v-invoices" style="display:none;">
								<input type="checkbox" class="t-outside"> ${__('Placed outside POS only')}</label>
							<button class="btn btn-default t-refresh">${__('Refresh')}</button>
							<button class="btn btn-default t-sync v-invoices" style="display:none;">${__('Pull invoices now')}</button>
							<span class="muted t-count"></span>
						</div>
						<div class="orders v-orders"></div>
						<div class="outside v-orders" style="margin-top:24px;"></div>
						<div class="invoices v-invoices" style="display:none;"></div>
					</div>
				</div>
			</div>
		`);
		const tabs = new frappe.ui.TabButtons({
			label: __('View'), value: 'order', on_change: (tab) => this.showTab(tab),
			options: [['order', __('New Order')], ['track', __('Track Orders')]]
				.map(([value, label]) => ({ value, label, css_class: 'tab-btn' })),
		});
		tabs.pills.forEach((p) => { p.el.dataset.tab = p.option.value; });
		this.$body.find('.tabs').append(tabs.$el);
		$(this.page.body).append(this.$body);
		this._bind();
		this._loadHouses();
		this.renderCart();
		// No distributor catalog on this site: the search says so up front (re-read,
		// Data Service Settings may have changed since the desk loaded).
		if (window.ffl && ffl.capabilities) ffl.capabilities.refresh().then(() => this._catalogNotice());
	}

	// The shared "not set up" notice in place of results; true when the catalog is off.
	_catalogNotice() {
		if (!(window.ffl && ffl.capabilities && ffl.capabilities.isOff('catalog'))) return false;
		this.$body.find('.results').html(ffl.capabilities.notice('catalog'));
		return true;
	}

	_loadHouses() {
		// Ordering offers enabled houses only; tracking lists every house, since a
		// house switched off can still have orders in flight.
		frappe.db.get_list('Distributor', {
			fields: ['name', 'enabled'], order_by: 'priority asc', limit: 50,
		}).then((rows) => {
			const opts = (names) => [`<option value="">${__('All distributors')}</option>`]
				.concat(names.map((h) => `<option value="${frappe.utils.escape_html(h)}">${frappe.utils.escape_html(h)}</option>`))
				.join('');
			this.$body.find('.house-filter').html(opts((rows || []).filter((r) => r.enabled).map((r) => r.name)));
			this.$body.find('.t-house').html(opts((rows || []).map((r) => r.name)));
		});
		this.$body.find('.t-type').html([`<option value="">${__('All types')}</option>`]
			.concat(ORDER_TYPES.map((t) => `<option value="${t}">${__(t)}</option>`)).join(''));
		this.$body.find('.t-status').html([
			`<option value="__open">${__('Open')}</option>`,
			`<option value="">${__('All statuses')}</option>`,
		].concat(Object.keys(STATUS_THEMES).map((s) => `<option value="${s}">${__(s)}</option>`)).join(''));
	}

	_bind() {
		const search = frappe.utils.debounce(() => this.search(), 300);
		this.$body.find('.search-box').on('input', search);
		this.$body.find('.house-filter').on('change', () => this.search());
		this.$body.find('.btn-check').on('click', () => this.checkAvailability());
		this.$body.find('.btn-create').on('click', () => this.createOrders());
		this.$body.find('.t-view, .t-house, .t-type, .t-status, .t-outside').on('change', () => this.loadTrack());
		this.$body.find('.t-refresh').on('click', () => this.loadTrack(true));
		this.$body.find('.t-sync').on('click', (e) => {
			$(e.currentTarget).prop('disabled', true);
			call('ffl_integrations.distributor.invoices.sync_invoices_now', {}).then((r) => {
				$(e.currentTarget).prop('disabled', false);
				if (r) {
					frappe.show_alert({ message: __('Pulling invoices in the background. Press Refresh in a minute.'),
						indicator: 'blue' });
				}
			});
		});
	}

	showTab(tab) {
		this.$body.find('.tab-order').toggle(tab === 'order');
		this.$body.find('.tab-track').toggle(tab === 'track');
		if (tab === 'track') this.loadTrack();
	}

	// ------------------------------------------------------------ new order

	search() {
		const q = (this.$body.find('.search-box').val() || '').trim();
		const house = this.$body.find('.house-filter').val() || null;
		const $results = this.$body.find('.results');
		if (this._catalogNotice()) return;
		if (q.length < 2) { $results.empty(); return; }
		frappe.call({
			method: 'ffl_integrations.distributor.api.search',
			args: { query: q, limit: 15, distributor: house },
			callback: (r) => this.renderResults((r.message || []).map(normalizeRow)),
		});
	}

	renderResults(rows) {
		const $r = this.$body.find('.results');
		if (!rows.length) { $r.html(`<div class="muted">${__('No matches.')}</div>`); return; }
		const body = rows.map((row, i) => {
			const img = ffl_integrations.photo.html(row.image_url, row.item_name, 'thumb');
			const inStock = row.offers.some((o) => o.qty > 0);
			const best = pickBest(row.offers, 1);
			const offers = row.offers.map((o) => `<div class="offer ${o === best ? 'best' : ''}">
				<span>${frappe.utils.escape_html(o.distributor)}</span><span class="num">${fmt_money(o.cost)}</span><span class="num">${o.qty}</span></div>`).join('');
			return `<tr data-i="${i}">
				<td class="wide">${img}</td>
				<td class="full">${frappe.utils.escape_html(row.item_name || '')}<br>
					<span class="muted">${doIdText(row, row.offers[0].sku)}</span>
					<a href="/desk/price-hub/${encodeURIComponent(ffl_integrations.cart.keyOf(row))}">${__('Price history')}</a></td>
				<td class="full">${offers}</td>
				<td class="num wide">${fmt_money(row.map)}</td>
				<td class="num wide">${fmt_money(row.msrp)}</td>
				<td>${inStock ? `<input type="number" min="1" value="1" class="form-control qty" aria-label="${__('Order Qty')}">` : ''}</td>
				<td>${inStock ? `<button class="btn btn-xs btn-default btn-add">${__('Add')}</button>` : ''}</td>
			</tr>`;
		}).join('');
		$r.html(`<table><thead><tr>
			<th></th><th>${__('Product')}</th>
			<th><div class="offer"><span>${__('Distributor')}</span><span class="num">${__('Cost')}</span><span class="num">${__('In stock')}</span></div></th>
			<th class="num">${__('MAP')}</th><th class="num">${__('MSRP')}</th>
			<th>${__('Order Qty')}</th><th></th>
			</tr></thead><tbody>${body}</tbody></table>`);
		ffl_integrations.photo.bind($r);
		$r.find('.btn-add').on('click', (e) => {
			const $tr = $(e.currentTarget).closest('tr');
			const qty = parseInt($tr.find('.qty').val(), 10) || 1;
			this.addToCart(rows[$tr.data('i')], qty);
		});
	}

	addToCart(row, qty) {
		ffl_integrations.cart.add(this.cart, row, qty);
		this.renderCart();
	}

	reloadCart() {
		this.cart = ffl_integrations.cart.load();
		this.renderCart();
	}

	renderCart() {
		ffl_integrations.cart.save(this.cart);
		const $c = this.$body.find('.cart');
		this.$body.find('.cart-foot').toggle(this.cart.length > 0);
		if (!this.cart.length) {
			$c.html(`<div class="muted">${__('Cart is empty.')}</div>`);
			return;
		}
		const body = this.cart.map((c, i) => {
			const options = c.offers.map((o) => `<option value="${frappe.utils.escape_html(o.distributor)}"
				${o.distributor === c.pick ? 'selected' : ''}>${frappe.utils.escape_html(o.distributor)}, ${fmt_money(o.cost)}, ${__('{0} in stock', [o.qty])}</option>`).join('');
			const o = chosen(c);
			return `<tr data-i="${i}">
				<td class="full">${frappe.utils.escape_html(c.item_name || '')}
					<br><span class="muted">${doIdText(c, o.sku)}</span></td>
				<td class="full"><select class="form-control pick" aria-label="${__('Order From')}">${options}</select></td>
				<td class="num wide">${fmt_money(c.map)}</td>
				<td><input type="number" min="1" value="${c.qty}" class="form-control qty cart-qty" aria-label="${__('Qty')}"></td>
				<td class="num">${fmt_money((o.cost || 0) * c.qty)}</td>
				<td class="avail">${availCell(c)}</td>
				<td><button class="btn btn-xs btn-default btn-rm">${__('Remove')}</button></td>
			</tr>`;
		}).join('');
		$c.html(`<table><thead><tr>
			<th>${__('Product')}</th><th>${__('Order From')}</th>
			<th class="num">${__('MAP')}</th><th>${__('Qty')}</th><th class="num">${__('Line Total')}</th>
			<th>${__('Available')}</th><th></th>
			</tr></thead><tbody>${body}</tbody></table>`);
		$c.find('.pick').on('change', (e) => {
			const c = this.cart[$(e.currentTarget).closest('tr').data('i')];
			c.pick = $(e.currentTarget).val();
			c.manual = true;
			c.switched_from = '';
			this.renderCart();
		});
		$c.find('.cart-qty').on('change', (e) => {
			const c = this.cart[$(e.currentTarget).closest('tr').data('i')];
			c.qty = parseInt($(e.currentTarget).val(), 10) || 1;
			if (!c.manual) c.pick = pickBest(c.offers, c.qty).distributor;
			c.switched_from = '';
			this.renderCart();
		});
		$c.find('.btn-rm').on('click', (e) => {
			this.cart.splice($(e.currentTarget).closest('tr').data('i'), 1);
			this.renderCart();
		});
		this.$body.find('.cart-totals').html(Object.entries(this.byHouse()).map(([h, lines]) =>
			`<span>${frappe.utils.escape_html(h)}: ${ffl.count(lines.length, 'line', 'lines')}, <b>${fmt_money(
				lines.reduce((s, c) => s + (chosen(c).cost || 0) * c.qty, 0))}</b></span>`).join(''));
	}

	byHouse() {
		const groups = {};
		this.cart.forEach((c) => { (groups[c.pick] = groups[c.pick] || []).push(c); });
		return groups;
	}

	// Live-check EVERY house's offer on every cart line (one call per house), write
	// the live qty / cost onto the offers, then move a line whose house cannot fill
	// it to the best house that can — a hand-picked house too (the note says so,
	// and staff can switch back). A line no house can fill stays put, marked short.
	async checkAvailability() {
		if (!this.cart.length) return;
		const perHouse = {};
		this.cart.forEach((c) => c.offers.forEach((o) => {
			(perHouse[o.distributor] = perHouse[o.distributor] || []).push({ c, o });
		}));
		frappe.dom.freeze(__('Checking live availability…'));
		try {
			await Promise.all(Object.entries(perHouse).map(async ([house, pairs]) => {
				const r = await call('ffl_integrations.distributor.api.check_availability', {
					lines: JSON.stringify(pairs.map(({ c, o }) => ({ sku: o.sku, qty: c.qty }))),
					distributor: house,
				});
				const bySku = {};
				(r || []).forEach((x) => { bySku[x.sku] = x; });
				pairs.forEach(({ c, o }) => {
					const a = bySku[o.sku];
					if (!a) return;
					// Blocked outright (discontinued, refused) → 0 at any qty; merely
					// short → the live qty still serves a smaller order.
					o.qty = a.orderable === false ? 0 : a.qty;
					if (parseFloat(a.cost) > 0) o.cost = parseFloat(a.cost);
					o.checked = true;
				});
			}));
		} finally {
			frappe.dom.unfreeze();
		}
		this.cart.forEach((c) => {
			c.switched_from = '';
			const cur = chosen(c);
			if (!cur.checked || cur.qty >= c.qty) return;
			const best = pickBest(c.offers.filter((o) => o.checked), c.qty);
			if (best && best.qty >= c.qty && best.distributor !== c.pick) {
				c.switched_from = c.pick;
				c.pick = best.distributor;
				c.manual = false;
			}
		});
		this.renderCart();
	}

	async createOrders() {
		if (!this.cart.length) { frappe.msgprint(__('Cart is empty.')); return; }
		const groups = this.byHouse();
		const created = [];
		const sent = new Set();   // keys of the lines an order was created for
		frappe.dom.freeze(__('Creating draft orders…'));
		try {
			for (const [house, lines] of Object.entries(groups)) {
				const r = await call('ffl_integrations.distributor.api.create_orders', {
					distributor: house,
					lines: JSON.stringify(lines.map((c) => ({
						sku: chosen(c).sku, item_code: c.item_code, upc: c.upc, qty: c.qty,
						description: c.item_name, is_firearm: c.is_firearm,
					}))),
					ship_context: JSON.stringify({ mode: 'stocking' }),
				});
				if (r && r.length) {
					r.forEach((o) => created.push(Object.assign({ distributor: house }, o)));
					lines.forEach((c) => sent.add(c.key));
				} else if (r) {
					frappe.msgprint(__('No order was created for {0}.', [frappe.utils.escape_html(house)]));
				}
			}
		} finally {
			frappe.dom.unfreeze();
		}
		// Keep what was not ordered: the lines of a house that failed, so staff can fix and
		// retry them, and a line that arrived from another tab meanwhile.
		this.cart = this.cart.filter((c) => !sent.has(c.key));
		this.renderCart();
		if (created.length) this.renderCreated(created);
	}

	renderCreated(created) {
		const $sec = this.$body.find('.created');
		const one = created.length === 1;
		const rows = created.map((o) => `<tr data-do="${frappe.utils.escape_html(o.name)}">
			<td class="nowrap">${doLink('distributor-order', o.name)}</td>
			<td>${frappe.utils.escape_html(o.distributor)}</td>
			<td class="num">${o.line_count}</td>
			<td class="num"><button class="btn ${one ? 'btn-primary' : 'btn-default'} btn-confirm">${__('Confirm & Queue')}</button></td>
		</tr>`).join('');
		$sec.find('.created-list').html(`<table><thead><tr>
			<th>${__('Order')}</th><th>${__('Distributor')}</th>
			<th class="num">${__('Lines')}</th><th></th></tr></thead><tbody>${rows}</tbody></table>
			<div class="foot"><span style="margin-right:auto">${__('Confirming places the order with the distributor.')}</span>
				${one ? '' : `<button class="btn btn-primary btn-confirm-all">${__('Confirm & Queue All')}</button>`}</div>`);
		$sec.show();
		const confirm = ($btn) => {
			const name = $btn.closest('tr').data('do');
			$btn.prop('disabled', true);
			return call('ffl_integrations.distributor.api.confirm_order', { do_name: name }).then((r) => {
				if (r) {
					$btn.text(__('Queued')).addClass('queued');
				} else {
					$btn.prop('disabled', false);
				}
				return !!r;
			});
		};
		$sec.find('.btn-confirm').on('click', (e) => confirm($(e.currentTarget)));
		$sec.find('.btn-confirm-all').on('click', async (e) => {
			const $all = $(e.currentTarget).prop('disabled', true);
			const pending = $sec.find('.btn-confirm:not(.queued)').toArray();
			let ok = 0;
			for (const b of pending) {
				if (await confirm($(b))) ok += 1;
			}
			if (ok === pending.length) {
				frappe.show_alert({ message: __('{0} queued', [ffl.count(ok, 'order', 'orders')]), indicator: 'green' });
			} else {
				$all.prop('disabled', false);
				frappe.show_alert({ message: __('{0} of {1} orders queued. The rest are still drafts.',
					[ok, pending.length]), indicator: 'orange' });
			}
		});
	}

	// ------------------------------------------------------------ tracking

	// Every Track load bumps the sequence; a response for an older one is dropped,
	// so a slow answer never overwrites a newer filter's.
	loadTrack(refresh) {
		this._seq = (this._seq || 0) + 1;
		if (refresh) this._outside = null;
		const view = this.$body.find('.t-view').val();
		this.$body.find('.v-orders').toggle(view === 'orders');
		this.$body.find('.v-invoices').toggle(view === 'invoices');
		if (view === 'invoices') this.loadInvoices(); else this.loadOrders();
	}

	loadOrders() {
		const seq = this._seq;
		const status = this.$body.find('.t-status').val();
		frappe.call({
			method: 'ffl_integrations.distributor.api.list_orders',
			args: {
				distributor: this.$body.find('.t-house').val() || null,
				order_type: this.$body.find('.t-type').val() || null,
				status: status && status !== '__open' ? status : null,
				open_only: status === '__open' ? 1 : 0,
				with_lines: 1,
				limit: 200,
			},
			callback: (r) => { if (seq === this._seq) this.renderOrders(r.message || []); },
		});
		// Orders on a house's account placed elsewhere and not invoiced yet (houses
		// that can list their orders). They carry no type, so a type filter hides them.
		// One live read per page visit (Refresh re-reads); filters apply client-side.
		const $out = this.$body.find('.outside').empty();
		if (this.$body.find('.t-type').val() || (status && status !== '__open')) return;
		this._outside = this._outside
			|| call('ffl_integrations.distributor.invoices.outside_open_orders', {});
		this._outside.then((rows) => {
			if (seq !== this._seq) return;
			const house = this.$body.find('.t-house').val();
			rows = (rows || []).filter((o) => !house || o.distributor === house);
			if (!rows.length) return;
			const esc = frappe.utils.escape_html;
			$out.html(`<h3>${__('Placed outside POS, not invoiced yet')}</h3>
				<table><thead><tr><th>${__('Distributor')}</th><th>${__('Order number')}</th>
				<th>${__('PO')}</th><th>${__('Ordered')}</th><th>${__('Status code')}</th></tr></thead>
				<tbody>${rows.map((o) => `<tr><td>${esc(o.distributor)}</td><td>${esc(o.order_ref)}</td>
					<td>${esc(o.po_number || '')}</td><td>${o.order_date ? frappe.datetime.str_to_user(o.order_date) : '—'}</td>
					<td>${esc(o.status || '')}</td></tr>`).join('')}</tbody></table>`);
		});
	}

	loadInvoices() {
		const seq = this._seq;
		frappe.call({
			method: 'ffl_integrations.distributor.invoices.list_invoices',
			args: {
				distributor: this.$body.find('.t-house').val() || null,
				outside_pos: this.$body.find('.t-outside').is(':checked') ? 1 : 0,
				limit: 200,
			},
			callback: (r) => { if (seq === this._seq) this.renderInvoices(r.message || []); },
		});
	}

	renderInvoices(rows) {
		const $i = this.$body.find('.invoices');
		this.$body.find('.t-count').text(ffl.count(rows.length, 'invoice', 'invoices'));
		if (!rows.length) {
			$i.html(`<div class="muted">${__('No invoices.')}</div>`);
			return;
		}
		const esc = frappe.utils.escape_html;
		// Where the goods went. Only a Store invoice no POS order matches can be
		// received (Receive Goods → Incoming shipments); "Received" says it was.
		const receipt = (v) => {
			if (!v.outside_pos || v.destination !== 'Store') return '';
			// Same item as an open POS order, invoice not linked yet: receive the order.
			if (v.likely_order) return `<br>${__('Probably {0}. Receive that order.', [doLink('distributor-order', v.likely_order)])}`;
			return v.received ? `<br><span class="muted">${__('Received')}</span>`
				: `<br><a class="warn" href="/desk/receive-goods">${__('To receive')}</a>`;
		};
		const body = rows.map((v, i) => `<tr class="order-row" data-i="${i}">
			<td class="nowrap">${doLink('distributor-invoice', v.name, v.invoice_number)}
				<br><span class="muted">${v.invoice_date ? frappe.datetime.str_to_user(v.invoice_date) : ''}</span></td>
			<td class="wide">${esc(v.distributor)}${v.account ? `<br><span class="muted">${esc(v.account)}</span>` : ''}</td>
			<td>${__(v.destination || 'Unknown')}${receipt(v)}</td>
			<td class="wide">${v.distributor_order ? doLink('distributor-order', v.distributor_order) : __('Outside POS')}
				${v.po_number && v.po_number !== v.distributor_order ? `<br><span class="muted">PO ${esc(v.po_number)}</span>` : ''}</td>
			<td>${doLinesButton(v.lines)}</td>
			<td class="nowrap wide">${splitList(v.tracking_numbers).map(esc).join('<br>') || '—'}</td>
			<td class="num wide">${v.freight ? fmt_money(v.freight) : '—'}${v.fees ? `<br><span class="muted">${__('fees')} ${fmt_money(v.fees)}</span>` : ''}</td>
			<td class="num">${fmt_money(v.total)}</td>
		</tr>
		<tr class="order-lines" data-i="${i}" style="display:none;"><td colspan="8">
			<table><thead><tr><th class="wide">${__('SKU')}</th><th>${__('Description')}</th><th class="num">${__('Qty')}</th>
				<th class="num wide">${__('Unit Cost')}</th><th class="num">${__('Amount')}</th><th>${__('Serials')}</th><th class="wide">${__('Tracking')}</th></tr></thead>
			<tbody>${(v.lines || []).map((l) => `<tr><td class="wide">${esc(l.sku || '')}</td><td>${esc(l.description || '')}</td>
				<td class="num">${l.qty || 0}</td><td class="num wide">${fmt_money(l.unit_cost)}</td>
				<td class="num">${fmt_money(l.amount)}</td><td class="nowrap">${splitList(l.serials).map(esc).join('<br>')}</td>
				<td class="nowrap wide">${esc(l.tracking_number || '')}</td></tr>`).join('')}</tbody></table>
		</td></tr>`).join('');
		$i.html(`<table><thead><tr><th>${__('Invoice')}</th><th class="wide">${__('Distributor')}</th><th>${__('Goods went to')}</th><th class="wide">${__('POS Order')}</th>
			<th>${__('Lines')}</th><th class="wide">${__('Tracking')}</th><th class="num wide">${__('Freight')}</th>
			<th class="num">${__('Total')}</th></tr></thead><tbody>${body}</tbody></table>`);
		doBindLines($i);
	}

	renderOrders(orders) {
		const $o = this.$body.find('.orders');
		this.$body.find('.t-count').text(ffl.count(orders.length, 'order', 'orders'));
		if (!orders.length) { $o.html(`<div class="muted">${__('No orders.')}</div>`); return; }
		const esc = frappe.utils.escape_html;
		// poll_order_now is gated to the receive roles (receive_bridge.RECEIVE_ROLES).
		const canPoll = frappe.user.has_role(['Stock Manager', 'System Manager']);
		const body = orders.map((o, i) => {
			const lines = o.lines || [];
			const sum = (f) => lines.reduce((s, l) => s + (l[f] || 0), 0);
			const tracking = uniq(lines.flatMap((l) => splitList(l.tracking_numbers)));
			const invoices = uniq(lines.flatMap((l) => splitList(l.invoices)));
			const source = o.source_name
				? doLink(frappe.router.slug(o.source_doctype), o.source_name)
				: `<span class="muted">${__('Stock')}</span>`;
			const note = o.status === 'Hold' && o.hold_status ? `<br><span class="muted">${esc(o.hold_status)}</span>`
				: o.status === 'Error' && o.error ? `<br><span class="muted">${esc(o.error.split('\n')[0])}</span>` : '';
			return `<tr class="order-row" data-i="${i}">
				<td class="nowrap">${doLink('distributor-order', o.name)}
					<br><span class="muted">${frappe.datetime.str_to_user(String(o.placed_at || o.creation).slice(0, 10))}</span></td>
				<td class="wide">${esc(o.distributor)}</td>
				<td class="wide">${__(o.order_type)}<br>${source}</td>
				<td>${frappe.ui.badge.html({ label: __(o.status), theme: STATUS_THEMES[o.status] })}${note}</td>
				<td class="num">${__('{0} of {1}', [sum('invoiced_qty'), sum('wish_qty')])}<br><span class="muted">${__('{0} received', [sum('received_qty')])}</span></td>
				<td class="nowrap wide">${tracking.map(esc).join('<br>') || '—'}</td>
				<td class="nowrap wide">${invoices.map(esc).join('<br>') || '—'}</td>
				<td class="num wide">${fmt_money(o.total_cost)}</td>
				<td class="num">${doLinesButton(lines)}${canPoll && POLLABLE.includes(o.status) ? `<br><button class="btn btn-xs btn-default btn-poll" style="margin-top:4px">${__('Check now')}</button>` : ''}</td>
			</tr>
			<tr class="order-lines" data-i="${i}" style="display:none;"><td colspan="9">
				<table><thead><tr><th class="wide">${__('SKU')}</th><th>${__('Description')}</th>
					<th class="num">${__('Ordered')}</th><th class="num">${__('Shipped')}</th>
					<th class="num">${__('Received')}</th><th class="wide">${__('Line Status')}</th><th class="wide">${__('Tracking')}</th></tr></thead>
				<tbody>${lines.map((l) => `<tr><td class="wide">${esc(l.sku || '')}</td><td>${esc(l.description || '')}</td>
					<td class="num">${l.wish_qty || 0}</td><td class="num">${l.invoiced_qty || 0}</td>
					<td class="num">${l.received_qty || 0}</td><td class="wide">${esc(l.line_status || '')}</td>
					<td class="nowrap wide">${splitList(l.tracking_numbers).map(esc).join(', ')}</td></tr>`).join('')}</tbody></table>
			</td></tr>`;
		}).join('');
		$o.html(`<table><thead><tr>
			<th>${__('Order')}</th><th class="wide">${__('Distributor')}</th><th class="wide">${__('Type / Source')}</th>
			<th>${__('Status')}</th><th class="num">${__('Shipped')}</th>
			<th class="wide">${__('Tracking')}</th><th class="wide">${__('Invoices')}</th><th class="num wide">${__('Total')}</th><th></th>
			</tr></thead><tbody>${body}</tbody></table>`);
		doBindLines($o);
		$o.find('.btn-poll').on('click', (e) => {
			const o = orders[$(e.currentTarget).closest('tr').data('i')];
			$(e.currentTarget).prop('disabled', true);
			call('ffl_integrations.distributor.tasks.poll_order_now', { do_name: o.name })
				.then(() => { if (this.$body.find('.t-view').val() === 'orders') this.loadTrack(); });
		});
	}
}

// Statuses the 30-minute poll (and "Check now") refreshes — order_state.POLLABLE_STATES.
const POLLABLE = ['Placed', 'Acknowledged', 'Hold', 'Partially Shipped'];

// "764503026850, FFL required": what names a product in the results and the cart.
function doIdText(row, sku) {
	return [row.upc || sku, row.ffl_required && __('FFL required')].filter(Boolean)
		.map((t) => frappe.utils.escape_html(t)).join(', ');
}

function doLink(slug, name, label) {
	return `<a href="/app/${slug}/${encodeURIComponent(name)}" target="_blank">${frappe.utils.escape_html(label || name)}</a>`;
}

function doLinesButton(lines) {
	return `<button class="btn btn-xs btn-default btn-lines" aria-expanded="false">${ffl.count((lines || []).length, 'line', 'lines')}</button>`;
}

// The row, or its lines button, opens the row's lines below it.
function doBindLines($table) {
	$table.find('tr.order-row').on('click', (e) => {
		if ($(e.target).closest('a, button:not(.btn-lines)').length) return;
		const $lines = $(e.currentTarget).next('.order-lines').toggle();
		$(e.currentTarget).find('.btn-lines').attr('aria-expanded', String($lines.is(':visible')));
	});
}

// A search row from a named house carries no offers list — give it one, so the
// cart treats both shapes alike.
function normalizeRow(row) {
	if (!row.offers || !row.offers.length) {
		row.offers = [{ distributor: row.distributor, sku: row.sku, cost: row.cost, qty: row.qty || 0 }];
	}
	return row;
}

function pickBest(offers, want) {
	return ffl_integrations.cart.pickBest(offers, want);
}

function availCell(c) {
	const o = chosen(c);
	if (!o.checked) return '';
	const mark = o.qty >= c.qty ? __('{0} in stock', [o.qty]) : `<span class="warn">${__('Only {0}', [o.qty])}</span>`;
	return c.switched_from
		? `${mark}<br><span class="muted">${__('Switched from {0} (short)', [frappe.utils.escape_html(c.switched_from)])}</span>`
		: mark;
}

function chosen(c) {
	return c.offers.find((o) => o.distributor === c.pick) || c.offers[0];
}

// frappe.call as a promise that resolves to the message, or null on a server error
// (frappe has already shown the error dialog). `always` settles it too: frappe
// answers some failures (deadlock, timeout, some 403s) with neither callback nor
// error, and an unsettled promise would leave the page frozen.
function call(method, args) {
	return new Promise((resolve) => {
		frappe.call({
			method, args,
			callback: (r) => resolve(r.message === undefined ? null : r.message),
			error: () => resolve(null),
			always: () => resolve(null),
		});
	});
}

function splitList(v) {
	return String(v || '').split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
}

function uniq(a) {
	return Array.from(new Set(a));
}

function fmt_money(v) {
	if (v == null || v === '') return '—';
	return format_currency(v);
}
