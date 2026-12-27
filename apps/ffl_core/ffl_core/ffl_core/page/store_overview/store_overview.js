// Overview — the Gun Shop's landing page: today's sales, the forms and guns waiting on someone, the
// cash drawer, the bound book, what is arriving, and every list in one place.
//
// One call (ffl_core.api.store_overview.get_overview) brings every block; a block this user may not
// see comes back null and is left out, one that failed says so in its own card. The page asks again
// every minute while it is on screen.
//
// The functions below are a PURE KERNEL (no DOM, no frappe, no __()), unit-tested under Node in
// tests/js/store_overview.test.js. The `sov` prefix keeps them clear of the other desk pages, which
// share one global scope.

const SOV_OLD_PICKUP_DAYS = 21;
const SOV_ROWS_4473 = 5;
const SOV_WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const SOV_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function sovMoney(n) {
	const v = Math.round((Number(n) || 0) * 100) / 100;
	const s = Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	return (v < 0 ? '-$' : '$') + s;
}

function sovEsc(text) {
	return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => (
		{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// "2026-10-08" -> Date at local noon (no timezone slip to the day before).
function sovDate(text) {
	const m = /(\d{4})-(\d{2})-(\d{2})/.exec(String(text || ''));
	return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12) : null;
}

function sovWeekday(today) {
	const d = sovDate(today);
	return d ? SOV_WEEKDAYS[d.getDay()] : '';
}

// "2026-10-08 14:03:11.12" -> "2:03 PM"; a day other than today -> "Yesterday" / "Oct 6".
function sovStarted(when, today) {
	const m = /(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(when || ''));
	if (!m) return '';
	const day = `${m[1]}-${m[2]}-${m[3]}`;
	if (day !== today) {
		const t = sovDate(today);
		const y = t ? new Date(t.getFullYear(), t.getMonth(), t.getDate() - 1, 12) : null;
		const d = sovDate(day);
		if (y && d && y.getTime() === d.getTime()) return 'Yesterday';
		return d ? `${SOV_MONTHS[d.getMonth()]} ${d.getDate()}` : day;
	}
	const h = Number(m[4]);
	return `${h % 12 || 12}:${m[5]} ${h < 12 ? 'AM' : 'PM'}`;
}

// How long ago a server datetime was, against the server's now: "just now", "4 min ago", "3 h ago", "2 days ago".
function sovAgo(when, now) {
	const parse = (t) => {
		const m = /(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(t || ''));
		return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] || 0)) : null;
	};
	const a = parse(when);
	const b = parse(now);
	if (!a || !b) return '';
	const min = Math.floor((b - a) / 60000);
	if (min < 1) return 'just now';
	if (min < 60) return `${min} min ago`;
	if (min < 60 * 24) return `${Math.floor(min / 60)} h ago`;
	const days = Math.floor(min / (60 * 24));
	return `${days} day${days === 1 ? '' : 's'} ago`;
}

// ---- Open 4473s

// No NICS result yet: a new order is stamped 'N/A' (pos_4473.start_4473, the field's default);
// older rows can be blank.
function sovNoNics(nics) {
	return !nics || nics === 'N/A';
}

// The page's four tabs over the Pending 4473 Orders rows, by NICS result.
function sovNicsState(nics) {
	if (nics === 'Proceed') return 'Ready';
	if (nics === 'Delayed') return 'Delayed';
	if (sovNoNics(nics)) return 'In progress';
	return ''; // Denied / Cancelled: only under All
}

function sovNicsPill(nics) {
	if (nics === 'Proceed') return { cls: 'ok', label: 'Proceed' };
	if (nics === 'Delayed') return { cls: 'warn', label: 'Delayed' };
	if (nics === 'Denied') return { cls: 'bad', label: 'Denied' };
	if (sovNoNics(nics)) return { cls: 'mute', label: 'No NICS result' };
	return { cls: 'mute', label: nics };
}

const SOV_TABS = ['All', 'Ready', 'Delayed', 'In progress'];

function sovTabs(rows) {
	return SOV_TABS.map((t) => ({
		key: t,
		n: t === 'All' ? (rows || []).length : (rows || []).filter((r) => sovNicsState(r.nics_status) === t).length,
	}));
}

// A tab's rows, newest order first (the report lists oldest first), five at most.
function sovTabRows(rows, tab, limit) {
	const picked = tab === 'All' ? (rows || []) : (rows || []).filter((r) => sovNicsState(r.nics_status) === tab);
	const newest = picked.slice().sort((a, b) => String(b.started || '').localeCompare(String(a.started || '')));
	return newest.slice(0, limit == null ? SOV_ROWS_4473 : limit);
}

// The button on a row: what the counter does next with that order.
function sovRowAction(nics) {
	if (nics === 'Proceed') return 'Complete';
	if (sovNoNics(nics)) return 'Continue';
	return 'View';
}

// "Glock 19 Gen5" for one gun, "Glock 19 Gen5 +1" for two; the serials, comma-joined.
function sovGunLabel(guns) {
	const g = guns || [];
	if (!g.length) return { name: '', serials: '' };
	const first = g[0].item_name || g[0].serial || '';
	return { name: g.length > 1 ? `${first} +${g.length - 1}` : first, serials: g.map((x) => x.serial).join(', ') };
}

// ---- pickups

function sovDaysClass(days) {
	return Number(days) > SOV_OLD_PICKUP_DAYS ? 'old' : '';
}

// ---- sales

// The sales figures from the per-day list (oldest first, today last, eight days).
// Sales today = the report's Net Sales (returns included); Transactions and Avg. ticket count the
// sales only (the server leaves returns out of transactions / ticket_net). Last week's same day is
// shown as its whole-day figure, not as a change: today is only part of a day.
function sovSales(days) {
	const list = days || [];
	const today = list[list.length - 1] || {};
	const lastWeek = list.length >= 8 ? list[list.length - 8] : null;
	const tx = Number(today.transactions) || 0;
	const last = lastWeek ? Math.round((Number(lastWeek.net_sales) || 0) * 100) / 100 : 0;
	return {
		net: Number(today.net_sales) || 0,
		tx,
		avg: tx ? Math.round(((Number(today.ticket_net) || 0) / tx) * 100) / 100 : 0,
		lastWeek: last,                     // 0 = no sales that day (or no data)
	};
}

// All records is asked for until it has arrived without an error.
function sovNeedRecords(records) {
	return !records || !!records.error;
}

// ---- arriving

// What an order's row says on the right: units received so far once something came in, otherwise
// the order's state. The distributor order carries no arrival date.
function sovArrival(o) {
	const got = Number(o.received) || 0;
	const of = Number(o.expected) || 0;
	if (got > 0 && of > 0) return { kind: 'progress', got, of, pct: Math.min(100, Math.round((got / of) * 100)) };
	if (o.status === 'Partially Shipped' || o.status === 'Complete') return { kind: 'status', label: 'Shipped' };
	if (o.status === 'Hold') return { kind: 'status', label: 'On hold' };
	return { kind: 'status', label: o.status || '' };
}

// ---- all records

function sovFilterRecords(groups, q) {
	const needle = String(q || '').trim().toLowerCase();
	return (groups || [])
		.map((g) => ({ title: g.title, items: needle ? g.items.filter((i) => i.label.toLowerCase().includes(needle)) : g.items }))
		.filter((g) => g.items.length);
}

// A desk route for a link, without the shell: the router writes the shell in on arrival.
function sovRoute(linkType, linkTo) {
	const slug = String(linkTo || '').toLowerCase().replace(/ /g, '-');
	if (linkType === 'DocType') return `/desk/${slug}`;
	if (linkType === 'Report') return `/desk/query-report/${encodeURIComponent(linkTo)}`;
	if (linkType === 'Page') return `/desk/${linkTo}`;
	if (linkType === 'Workspace') return `/desk/${slug}`;
	return '';
}

// An All records link's href: a URL as it is, anything else through Frappe's own route builder
// (``gen`` = frappe.utils.generate_route; passed in so Node can test this). '' = not routable.
const SOV_ROUTED = ['DocType', 'Report', 'Page', 'Dashboard', 'Workspace'];
function sovRecordHref(item, gen) {
	if (item.link_type === 'URL') return String(item.link_to || '');
	if (!SOV_ROUTED.includes(item.link_type)) return '';
	return gen({
		type: item.link_type, name: item.link_to, public: true,
		is_query_report: !!item.is_query_report, report_ref_doctype: item.ref_doctype || null,
	});
}

// Guarded so Node can require the kernel above. Harmless in the browser, where frappe is always defined.
if (typeof frappe !== 'undefined') {
	frappe.pages['store-overview'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Dashboard'), single_column: true });
		wrapper.store_overview = new StoreOverview(page);
	};
	frappe.pages['store-overview'].on_page_show = function (wrapper) {
		if (wrapper.store_overview) wrapper.store_overview.refresh();
	};
}

const SOV_API = 'ffl_core.api.store_overview.get_overview';
const SOV_REFRESH_MS = 60 * 1000;
const SOV_CSS = `
	.sov { container-type: inline-size; padding: 4px 16px 64px; }
	.sov .sov-body, .sov .sov-records, .sov .sov-col { display: flex; flex-direction: column; gap: 16px; min-width: 0; }
	.sov .sov-records { margin-top: 24px; }
	.sov .sov-card { border: 1px solid var(--border-color); border-radius: var(--border-radius-md); min-width: 0; }
	.sov .sov-kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }
	.sov .sov-kpi { padding: 12px 16px; }
	.sov .sov-kpi + .sov-kpi { border-left: 1px solid var(--border-color); }
	.sov .sov-kpiv { font-size: 22px; line-height: 1.4; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--heading-color); }
	.sov .sov-muted { color: var(--text-muted); }
	.sov .sov-warnc { color: var(--orange-600); }
	.sov .sov-grid { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 16px; align-items: start; }
	.sov .sov-grid.sov-one { grid-template-columns: minmax(0, 1fr); }
	.sov .sov-ch { display: flex; align-items: center; gap: 12px; min-height: 52px; padding: 8px 16px; }
	.sov .sov-ct { font-weight: 600; font-size: 14px; color: var(--heading-color); }
	.sov .sov-push { margin-left: auto; display: flex; flex-wrap: wrap; gap: 8px; }
	.sov .sov-trow, .sov .sov-prow { display: grid; gap: 12px; align-items: center; padding: 10px 16px; border-top: 1px solid var(--border-color); }
	.sov .sov-trow { grid-template-columns: minmax(0,1fr) minmax(0,1.7fr) 170px 84px 88px; }
	.sov .sov-prow { grid-template-columns: minmax(0,1fr) minmax(0,1.7fr) minmax(0,1.2fr) 72px; }
	.sov .sov-thead { color: var(--text-muted); padding-top: 8px; padding-bottom: 8px; }
	.sov .sov-strong { font-weight: 500; color: var(--text-color); }
	.sov .sov-stack { display: flex; flex-direction: column; gap: 2px; min-width: 0; align-items: flex-start; }
	.sov .sov-endc { text-align: right; }
	.sov .sov-days { text-align: right; font-variant-numeric: tabular-nums; }
	.sov .sov-days.old { color: var(--orange-600); }
	.sov .sov-empty { padding: 14px 16px; color: var(--text-muted); border-top: 1px solid var(--border-color); }
	.sov .sov-pad { display: flex; flex-direction: column; gap: 10px; padding: 0 16px 16px; }
	.sov .sov-kv { display: flex; justify-content: space-between; gap: 12px; font-variant-numeric: tabular-nums; }
	.sov .sov-kv > :first-child { color: var(--text-muted); }
	.sov .sov-kvt { border-top: 1px solid var(--border-color); padding-top: 10px; font-weight: 600; }
	.sov .sov-kvt > :first-child { color: inherit; }
	.sov .sov-arr { border-top: 1px solid var(--border-color); padding-top: 10px; }
	.sov .sov-two { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
	.sov .sov-recs { column-width: 170px; column-gap: 20px; padding: 16px 16px 0; }
	.sov .sov-recg { display: flex; flex-direction: column; gap: 6px; break-inside: avoid; padding-bottom: 20px; }
	.sov .sov-rec { color: var(--text-color); width: fit-content; }
	.sov .sov-rec:hover { text-decoration: underline; }
	@container (max-width: 1000px) {
		.sov .sov-grid { grid-template-columns: minmax(0,1fr); }
		.sov .sov-side { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); align-items: start; }
		.sov .sov-span2 { grid-column: 1 / -1; }
	}
	@container (max-width: 760px) {
		.sov .sov-kpis { grid-template-columns: repeat(2, minmax(0,1fr)); }
		.sov .sov-kpi:nth-child(odd) { border-left: 0; }
		.sov .sov-kpi:nth-child(n+3) { border-top: 1px solid var(--border-color); }
		.sov .sov-side { grid-template-columns: minmax(0,1fr); }
		.sov .sov-trow { grid-template-columns: minmax(0,1fr) 150px 80px; }
		.sov .sov-trow > :nth-child(2), .sov .sov-trow > :nth-child(4) { display: none; }
		.sov .sov-prow { grid-template-columns: minmax(0,1fr) minmax(0,1.4fr) 64px; }
		.sov .sov-prow > :nth-child(3) { display: none; }
		.sov .sov-ch { flex-wrap: wrap; }
	}
`;

// sovNicsPill's class -> frappe.ui.badge's theme.
const SOV_THEMES = { ok: 'green', warn: 'amber', bad: 'red', mute: 'gray' };

class StoreOverview {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.tab = 'All';
		this.q = '';
		// The live blocks are redrawn on every refresh; All records is drawn once (its filter box keeps
		// what was typed and its focus across refreshes).
		this.$root = $(`<div class="sov"><style>${SOV_CSS}</style><div class="sov-body"></div>
			<div class="sov-records"></div></div>`).appendTo(this.page.main);
		this.$body = this.$root.find('.sov-body');
		this.$records = this.$root.find('.sov-records');
		this.records = null;
		this.$body.html(`<div class="text-muted">${__('Loading…')}</div>`);
		this.$root.on('click', '[data-sov-review]', () => this.showReview());
		this.$root.on('click', '[data-sov-refresh]', () => this.refresh({ fresh_ad: 1 }));
		this.$root.on('input', '.sov-filter', (e) => { this.q = e.target.value; this.renderRecords(); });
		// Every minute while the page is the one on screen and the tab is visible.
		this.timer = setInterval(() => {
			if (document.visibilityState === 'visible' && (frappe.get_route() || [])[0] === 'store-overview') this.refresh();
		}, SOV_REFRESH_MS);
		this.refresh();
	}

	// All records is asked for until it has arrived once; the A&D refresh button recounts that block.
	refresh(opts) {
		if (this.loading) {
			// The A&D button pressed while a refresh is out: ask again, recounting, once it is back.
			if (opts && opts.fresh_ad) this.loading.always(() => this.refresh(opts));
			return this.loading;
		}
		const args = Object.assign({ with_records: sovNeedRecords(this.records) ? 1 : 0 }, opts || {});
		this.loading = frappe.call({ method: SOV_API, args }).then((r) => {
			if (!r || !r.message) return;
			this.data = r.message;
			this.makeActions();
			this.render();
			if ('records' in r.message) {
				this.records = r.message.records;
				this.drawRecords();
			}
		}).always(() => { this.loading = null; });
		return this.loading;
	}

	makeActions() {
		const l = this.data.links || {};
		const key = JSON.stringify(l);
		if (this.actionsKey === key) return;
		this.actionsKey = key;
		this.page.clear_primary_action();
		this.page.clear_inner_toolbar();
		this.page.clear_actions_menu && this.page.clear_actions_menu();
		if (this.page.btn_secondary) this.page.btn_secondary.addClass('hide');
		if (l.add_customer) this.page.add_inner_button(__('Add customer'), () => frappe.new_doc('Customer'));
		if (l.receive) this.page.add_inner_button(__('Receive goods'), () => frappe.set_route('receive-goods'));
		if (l.new_order) this.page.add_inner_button(__('New order'), () => frappe.set_route('create-order'));
		if (l.pos) this.page.set_primary_action(__('Open POS'), () => frappe.set_route('point-of-sale'), 'monitor');
	}

	render() {
		const d = this.data;
		if (!d) return;
		const kpis = [this.salesTiles(), this.tile4473(), this.tileStock()].join('');
		const main = [this.card4473(), this.cardPickups()].filter(Boolean).join('');
		const side = [this.cardDrawer(), this.cardAD(), this.cardArriving()].filter(Boolean).join('');
		this.$body.html(`
			${kpis ? `<div class="sov-card sov-kpis">${kpis}</div>` : ''}
			${main || side ? `<div class="sov-grid${main && side ? '' : ' sov-one'}">
				${main ? `<div class="sov-col">${main}</div>` : ''}
				${side ? `<div class="sov-col sov-side">${side}</div>` : ''}
			</div>` : ''}`);
		this.drawTabs();
	}

	header(title, right) {
		return `<div class="sov-ch"><div class="sov-ct">${sovEsc(title)}</div>${right ? `<div class="sov-push">${right}</div>` : ''}</div>`;
	}

	error(title) {
		return `<section class="sov-card">${this.header(title)}<div class="sov-empty">${__('Could not be loaded.')}</div></section>`;
	}

	tile(label, value, sub) {
		return `<div class="sov-kpi"><div class="sov-muted">${sovEsc(label)}</div>
			<div class="sov-kpiv">${value}</div><div class="sov-muted">${sub || '&nbsp;'}</div></div>`;
	}

	salesTiles() {
		const s = this.data.sales;
		if (!s) return '';
		if (s.error) return this.tile(__('Sales today'), '—', __('Could not be loaded')) + this.tile(__('Transactions'), '—', '');
		const k = sovSales(s.days);
		const day = __(sovWeekday(this.data.today));
		const value = s.report
			? `<a href="${sovRoute('Report', 'Sales Report')}" style="color:inherit">${sovMoney(k.net)}</a>` : sovMoney(k.net);
		return this.tile(__('Sales today'), value, k.lastWeek ? __('{0} last {1}', [sovMoney(k.lastWeek), day]) : __('No sales last {0}', [day]))
			+ this.tile(__('Transactions'), String(k.tx), k.tx ? __('{0} average', [sovMoney(k.avg)]) : '');
	}

	tile4473() {
		const b = this.data.open_4473;
		if (!b) return '';
		if (b.error) return this.tile(__('Open 4473s'), '—', __('Could not be loaded'));
		const delayed = b.rows.filter((r) => r.nics_status === 'Delayed').length;
		const sub = delayed ? `<span class="sov-warnc">${__('{0} delayed by NICS', [delayed])}</span>` : '';
		return this.tile(__('Open 4473s'), String(b.rows.length), sub);
	}

	tileStock() {
		const b = this.data.stock;
		if (!b) return '';
		if (b.error) return this.tile(__('Firearms in stock'), '—', __('Could not be loaded'));
		const parts = [];
		if (b.consignment) parts.push(__('{0} on consignment', [b.consignment]));
		if (b.transfers) parts.push(__('{0} customer transfers', [b.transfers]));
		const value = `<a href="${sovRoute('Report', 'Firearms In Stock')}" style="color:inherit">${b.total}</a>`;
		return this.tile(__('Firearms in stock'), value, sovEsc(parts.join(', ')));
	}

	card4473() {
		const b = this.data.open_4473;
		if (!b) return '';
		if (b.error) return this.error(__('Open 4473s'));
		const records = b.records
			? `<a class="btn btn-default btn-sm" href="${sovRoute('Report', 'Form 4473 Records')}">${__('All records')}</a>` : '';
		return `<section class="sov-card">
			${this.header(__('Open 4473s'), `<span class="sov-tabs"></span> ${records}`)}
			<div class="sov-trow sov-thead"><span>${__('Customer')}</span><span>${__('Firearm')}</span><span>${__('NICS')}</span><span>${__('Started')}</span><span></span></div>
			<div class="sov-4473-rows">${this.rows4473()}</div>
		</section>`;
	}

	rows4473() {
		const b = this.data.open_4473;
		return sovTabRows(b.rows, this.tab).map((r) => {
			const gun = sovGunLabel(r.guns);
			const pill = sovNicsPill(r.nics_status);
			return `<div class="sov-trow">
				<span class="sov-strong">${sovEsc(r.customer_name)}</span>
				<span class="sov-stack"><span>${sovEsc(gun.name)}</span>
					<span class="sov-muted">${sovEsc(gun.serials)}</span></span>
				<span class="sov-stack">${frappe.ui.badge.html({ label: __(pill.label), theme: SOV_THEMES[pill.cls] })}
					<span class="sov-muted">${r.form_4473_status ? sovEsc(__('4473 {0}', [r.form_4473_status])) : ''}</span></span>
				<span>${sovEsc(sovStarted(r.started, this.data.today))}</span>
				<span class="sov-endc">${b.can_open ? `<a class="btn btn-default btn-xs" href="${sovRoute('DocType', 'POS Invoice')}/${encodeURIComponent(r.invoice)}">${__(sovRowAction(r.nics_status))}</a>` : ''}</span>
			</div>`;
		}).join('') || `<div class="sov-empty">${__('None')}</div>`;
	}

	// The tabs redraw only the rows, so the keyboard focus stays on them.
	drawTabs() {
		const b = this.data.open_4473;
		if (!b || b.error) return;
		new frappe.ui.TabButtons({
			label: __('NICS result'), value: this.tab,
			options: sovTabs(b.rows).map((t) => ({ label: `${__(t.key)} ${t.n}`, value: t.key })),
			on_change: (value) => { this.tab = value; this.$body.find('.sov-4473-rows').html(this.rows4473()); },
		}).$el.appendTo(this.$body.find('.sov-tabs'));
	}

	cardPickups() {
		const b = this.data.pickups;
		if (!b) return '';
		if (b.error) return this.error(__('Transfers waiting on pickup'));
		const rows = b.rows.map((p) => `<div class="sov-prow">
			<span class="sov-strong">${sovEsc(p.customer)}</span>
			<span class="sov-stack"><span>${sovEsc(p.item_name)}</span><span class="sov-muted">${sovEsc(p.serial)}</span></span>
			<span class="sov-muted">${p.source_name ? __('from {0}', [sovEsc(p.source_name)]) : ''}</span>
			<span class="sov-days ${sovDaysClass(p.days_in_store)}">${ffl.count(p.days_in_store, 'day', 'days')}</span>
		</div>`).join('');
		const all = this.data.links.pickups
			? `<a class="btn btn-default btn-sm" href="${sovRoute('Report', 'Pending Transfer Pickups')}">${__('View all {0}', [b.total])}</a>` : '';
		return `<section class="sov-card">${this.header(__('Transfers waiting on pickup'), all)}
			${rows || `<div class="sov-empty">${__('None')}</div>`}
		</section>`;
	}

	cardDrawer() {
		const b = this.data.drawer;
		if (!b) return '';
		if (b.error) return this.error(__('Cash drawer'));
		const status = b.counted ? { label: __('Counted'), theme: 'green' } : { label: __('Not counted'), theme: 'amber' };
		const go = this.data.links.cash_drawer
			? `<div class="sov-two"><a class="btn btn-default" href="/desk/cash-drawer">${__('Cash expense')}</a>
				<a class="btn btn-default" href="/desk/cash-drawer">${__('Close the day')}</a></div>` : '';
		const row = (label, value, cls) => `<div class="sov-kv${cls || ''}"><span>${label}</span><span>${value}</span></div>`;
		return `<section class="sov-card">${this.header(__('Cash drawer'), frappe.ui.badge.html(status))}<div class="sov-pad">
			${b.open_shifts ? row(__('Open register shifts'), b.open_shifts) : ''}
			${row(__('Opening'), sovMoney(b.opening))}
			${row(__('Cash in'), sovMoney(b.cash_in))}
			${row(__('Paid out'), sovMoney(-b.cash_out))}
			${row(__('Expected in drawer'), sovMoney(b.expected), ' sov-kvt')}
			${go}
		</div></section>`;
	}

	cardAD() {
		const b = this.data.ad;
		if (!b) return '';
		if (b.error) return this.error(__('A&D'));
		if (b.off) {
			return `<section class="sov-card">${this.header(__('A&D'), `<span class="sov-muted">${__('FastBound off')}</span>`)}</section>`;
		}
		const open = (b.retrying || 0) + (b.needs_person || 0);
		const row = (label, value) => `<div class="sov-kv"><span>${label}</span><span>${value}</span></div>`;
		const refresh = `<button class="btn btn-default btn-xs" data-sov-refresh="1" title="${__('Refresh')}" aria-label="${__('Refresh')}">${frappe.utils.icon('refresh', 'xs')}</button>`;
		return `<section class="sov-card">${this.header(__('A&D'), refresh)}<div class="sov-pad">
			${row(__('Acquired today'), b.acquired)}
			${row(__('Disposed today'), b.disposed)}
			${b.retrying ? row(__('Not logged, will retry'), b.retrying) : ''}
			${b.needs_person ? row(__('Not logged, needs a person'), `<span class="sov-warnc">${b.needs_person}</span>`) : ''}
			${row(__('FastBound synced'), b.synced_at ? sovEsc(sovAgo(b.synced_at, this.data.now || '')) : __('never'))}
			${b.can_review && open ? `<button class="btn btn-default" data-sov-review="1">${__('Review {0} not logged', [open])}</button>` : ''}
		</div></section>`;
	}

	showReview() {
		const recs = (this.data.ad && this.data.ad.records) || [];
		const row = (r) => `<tr><td><a href="${sovRoute('DocType', r.doctype)}/${encodeURIComponent(r.name)}">${sovEsc(r.name)}</a></td>
			<td>${frappe.ui.badge.html(r.terminal ? { label: __('Needs a person'), theme: 'amber' } : { label: __('Will retry') })}</td>
			<td class="small text-muted">${sovEsc(r.error || __('Not pushed yet'))}</td></tr>`;
		const d = new frappe.ui.Dialog({ title: __('Not in FastBound yet'), size: 'large', fields: [{ fieldtype: 'HTML', fieldname: 'list' }] });
		d.fields_dict.list.$wrapper.html(`<table class="table table-sm"><thead><tr><th>${__('Record')}</th><th>${__('State')}</th><th>${__('Last error')}</th></tr></thead>
			<tbody>${recs.map(row).join('')}</tbody></table>`);
		d.show();
	}

	cardArriving() {
		const b = this.data.arriving;
		if (!b) return '';
		if (b.error) return this.error(__('Arriving'));
		const rows = b.orders.map((o) => {
			const a = sovArrival(o);
			const right = a.kind === 'progress' ? __('{0} of {1} received', [a.got, a.of]) : __(a.label);
			return `<div class="sov-kv sov-arr"><span class="sov-stack"><span class="sov-strong">${sovEsc(o.distributor)}</span>
				<span class="sov-muted">${sovEsc(o.name)}</span></span><span class="sov-muted">${sovEsc(right)}</span></div>`;
		}).join('');
		const receive = this.data.links.receive ? `<a class="btn btn-default" href="/desk/receive-goods">${__('Receive goods')}</a>` : '';
		return `<section class="sov-card sov-span2">${this.header(__('Arriving'))}<div class="sov-pad">
			${rows || `<div class="sov-muted">${__('None')}</div>`}
			${b.total > b.orders.length ? `<div class="sov-muted">${__('and {0} more', [b.total - b.orders.length])}</div>` : ''}
			${receive}
		</div></section>`;
	}

	drawRecords() {
		const b = this.records;
		if (!b || b.error) {
			this.$records.empty();
			return;
		}
		this.$records.html(`<section class="sov-card">${this.header(__('All records'),
			`<input type="search" class="form-control input-sm sov-filter" aria-label="${__('Filter records')}" placeholder="${__('Filter')}" value="${sovEsc(this.q)}">`)}
			<div class="sov-recs"></div></section>`);
		this.renderRecords();
	}

	renderRecords() {
		const b = this.records;
		if (!b || b.error) return;
		const groups = sovFilterRecords(b, this.q);
		this.$records.find('.sov-recs').html(groups.length ? groups.map((g) => `<div class="sov-recg">
			<div class="sov-muted">${sovEsc(g.title)}</div>
			${g.items.map((i) => `<a class="sov-rec" href="${sovEsc(sovRecordHref(i, (o) => frappe.utils.generate_route(o)))}">${sovEsc(i.label)}</a>`).join('')}
		</div>`).join('') : `<div class="sov-muted sov-recg">${__('None')}</div>`);
	}
}

// Node (the unit tests) has `module`; the browser does not.
if (typeof module !== 'undefined' && module.exports) {
	module.exports = {
		sovMoney, sovEsc, sovNoNics, sovWeekday, sovStarted, sovAgo, sovNicsState, sovNicsPill,
		sovTabs, sovTabRows, sovRowAction, sovGunLabel, sovDaysClass, sovSales, sovArrival,
		sovFilterRecords, sovRoute, sovRecordHref, sovNeedRecords,
	};
}
