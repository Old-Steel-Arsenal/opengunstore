// Cash Drawer: what the drawer should hold, the four things staff do with it, and the log.
//
//   Close the day   count the drawer, one confirmation (a reason only when it is far off)
//   Deposit         cash taken to the bank
//   Add from bank   cash taken out of the bank to fill the drawer
//   Cash expense    a small purchase paid from the drawer, receipt photo optional
//   Log (tab)       every cash movement in a date range with the running balance, CSV export
//
// The books decide what the drawer should hold; the page only shows it. The functions below are a
// PURE KERNEL (no DOM, no frappe, no __()), unit-tested under Node in tests/js/cash_drawer.test.js.
// The `cdrw` prefix keeps them clear of the other desk pages, which share one global scope.

function cdrwMoney(n) {
	const v = Math.round((Number(n) || 0) * 100) / 100;
	const s = Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	return (v < 0 ? '-$' : '$') + s;
}

function cdrwEsc(text) {
	return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => (
		{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// "2026-10-02 14:03:11.123456" -> "2:03 PM"
function cdrwTime(text) {
	const m = /(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(text || ''));
	if (!m) return '';
	const h = Number(m[4]);
	return `${h % 12 || 12}:${m[5]} ${h < 12 ? 'AM' : 'PM'}`;
}

// counted minus expected, said the way staff say it.
function cdrwDifferenceText(variance) {
	const v = Math.round((Number(variance) || 0) * 100) / 100;
	if (v === 0) return 'Matches the books';
	return `${cdrwMoney(Math.abs(v))} ${v < 0 ? 'short' : 'over'}`;
}

// A reason is asked for only from the second count on, and only when the drawer is far enough off.
function cdrwNeedsReason(variance, threshold, firstCount) {
	if (firstCount) return false;
	return Math.abs(Math.round((Number(variance) || 0) * 100) / 100) >= Number(threshold);
}

// The message a form should show before it even asks the server, or ''.
function cdrwCheckAmount(amount) {
	const a = Number(amount);
	if (!(a > 0)) return 'Enter the amount.';
	return '';
}

function cdrwCheckExpense(v, cap) {
	const bad = cdrwCheckAmount(v.amount);
	if (bad) return bad;
	if (!v.account) return 'Pick what it was for.';
	if (!String(v.memo || '').trim()) return 'Write what the money was spent on.';
	if (Number(v.amount) > Number(cap)) {
		return `Cash expenses are limited to ${cdrwMoney(cap)} each. Pay this one by card or from the bank.`;
	}
	return '';
}

// The log's lines as table rows: date, time, who, and the drawer balance after each line. The time is when the line
// was entered; one entered on another day than it is dated for says so.
function cdrwLogRows(lines) {
	return (lines || []).map((l) => ({
		date: String(l.posting_date || ''),
		time: String(l.when || '').slice(0, 10) === String(l.posting_date || '') || !l.when
			? cdrwTime(l.when) : `entered ${String(l.when).slice(0, 10)} ${cdrwTime(l.when)}`,
		label: l.label,
		detail: l.detail || '',
		by: l.by || '',
		voucherType: l.voucher_type,
		voucherNo: l.voucher_no,
		amount: Number(l.amount) || 0,
		balance: Number(l.balance) || 0,
	}));
}

// The log as CSV text (quoted where needed), opening and closing balances first and last.
function cdrwLogCsv(log) {
	const cell = (v) => {
		// Text that a spreadsheet would run as a formula (a customer named "=..." ) is kept as text.
		const t = (typeof v === 'string' && /^[=+\-@\t\r]/.test(v) ? "'" : '') + String(v == null ? '' : v);
		return /[",\r\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
	};
	const out = [['Date', 'Time', 'What', 'Details', 'By', 'Document', 'In', 'Out', 'Balance']];
	out.push([log.from_date, '', 'Opening balance', '', '', '', '', '', log.opening]);
	cdrwLogRows(log.lines).forEach((r) => out.push([r.date, r.time, r.label, r.detail, r.by, r.voucherNo,
		r.amount > 0 ? r.amount : '', r.amount < 0 ? -r.amount : '', r.balance]));
	out.push([log.to_date, '', 'Closing balance', '', '', '', log.cash_in, log.cash_out, log.closing]);
	return out.map((row) => row.map(cell).join(',')).join('\n');
}

// Today's lines as table rows, newest last. A line a manager can undo carries its entry name; a seller payment whose
// method may be changed carries its acquisition (a gun) or its Purchase Receipt (received goods).
function cdrwRows(lines, isManager) {
	return (lines || []).map((l) => ({
		time: cdrwTime(l.when),
		label: l.label,
		detail: l.detail || '',
		voucherType: l.voucher_type,
		voucherNo: l.voucher_no,
		amount: Number(l.amount) || 0,
		undo: !!(isManager && l.can_undo && l.entry) ? l.entry : '',
		fix: l.can_fix && l.acquisition ? l.acquisition : '',
		fixReceipt: l.can_fix && l.purchase_receipt ? l.purchase_receipt : '',
	}));
}

function cdrwVoucherUrl(doctype, name) {
	return `/app/${String(doctype).toLowerCase().replace(/ /g, '-')}/${encodeURIComponent(name)}`;
}

// What the Close dialog shows under the counted field.
function cdrwPreviewHtml(p) {
	if (!p) return '';
	const rows = [`<div>The drawer should hold ${cdrwMoney(p.expected)}. <b>${cdrwEsc(cdrwDifferenceText(p.variance))}</b></div>`];
	if (p.first_count) {
		rows.push('<div class="text-muted">This first count sets the books to the cash you counted. Nothing is booked as a loss.</div>');
	} else if (cdrwNeedsReason(p.variance, p.threshold, p.first_count)) {
		rows.push(`<div class="text-danger">${cdrwMoney(p.threshold)} or more off: write a short reason.</div>`);
	}
	return rows.join('');
}

// Guarded so Node can require the kernel above. Harmless in the browser, where frappe is always defined.
if (typeof frappe !== 'undefined') {
	frappe.pages['cash-drawer'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({
			parent: wrapper,
			title: __('Cash Drawer'),
			single_column: true,
		});
		wrapper.cash_drawer_app = new CashDrawerApp(page);
	};
	frappe.pages['cash-drawer'].on_page_show = function (wrapper) {
		const app = wrapper.cash_drawer_app;
		if (app) app.showTab(app.tab);
	};
}

const CDRW_API = 'ffl_core.api.cash_drawer';

class CashDrawerApp {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.$body = $(`
			<div class="cdrw">
				<style>
					.cdrw { padding: 4px 16px 64px; }
					.cdrw .card-box { border: 1px solid var(--border-color); border-radius: var(--border-radius-md); margin-top: 16px; }
					.cdrw .cdrw-title { font-weight: 600; padding: 12px 16px 4px; }
					.cdrw .cdrw-note { padding: 12px 16px; color: var(--text-muted); }
					.cdrw .cdrw-summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px 16px; padding: 12px 16px; }
					.cdrw .cdrw-summary > div { font-variant-numeric: tabular-nums; }
					.cdrw .cdrw-figure { font-size: 22px; line-height: 1.4; font-weight: 600; color: var(--heading-color); }
					.cdrw .cdrw-actions, .cdrw .cdrw-log-filters { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
					.cdrw .cdrw-log-filters { align-items: flex-end; }
					.cdrw .cdrw-log-filters .frappe-control { width: 160px; }
					.cdrw .cdrw-log-filters .frappe-control, .cdrw .cdrw-log-filters .form-group { margin: 0; }
					.cdrw table { width: 100%; }
					.cdrw th, .cdrw td { padding: 8px 16px; vertical-align: top; text-align: left; }
					.cdrw th { font-weight: 400; color: var(--text-muted); }
					.cdrw tr + tr, .cdrw tbody tr { border-top: 1px solid var(--border-color); }
					.cdrw td.num, .cdrw th.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
					.cdrw td.cdrw-when, .cdrw td a { white-space: nowrap; }
					.cdrw td.cdrw-do { width: 1%; padding: 5px 16px 5px 0; text-align: right; white-space: nowrap; }
					@media (max-width: 767px) {
						.cdrw .cdrw-lines thead { display: none; }
						.cdrw .cdrw-lines tr { display: grid; grid-template: "what amount" "details do" "when do" / 1fr auto; gap: 2px 12px; padding: 8px 16px; }
						.cdrw .cdrw-lines td { width: auto; padding: 0; }
						.cdrw .cdrw-lines td:nth-child(1) { grid-area: when; } .cdrw .cdrw-lines td:nth-child(2) { grid-area: what; }
						.cdrw .cdrw-lines td:nth-child(3) { grid-area: details; } .cdrw .cdrw-lines td:nth-child(4) { grid-area: amount; }
						.cdrw .cdrw-lines td:nth-child(5) { grid-area: do; }
					}
				</style>
				<div class="cdrw-tabs"></div>
				<div class="cdrw-today">
					<div class="card-box cdrw-summary"></div>
					<div class="cdrw-actions"></div>
					<div class="cdrw-lines"></div>
				</div>
				<div class="cdrw-log" style="display:none">
					<div class="cdrw-log-filters"></div>
					<div class="cdrw-log-body"></div>
				</div>
			</div>`).appendTo(this.page.main);
		this.$summary = this.$body.find('.cdrw-summary');
		this.$actions = this.$body.find('.cdrw-actions');
		this.$lines = this.$body.find('.cdrw-lines');
		this.$logBody = this.$body.find('.cdrw-log-body');
		this.tab = 'today';
		const tabs = new frappe.ui.TabButtons({ label: __('Show'), value: this.tab, on_change: (tab) => this.showTab(tab),
			options: [{ label: __('Today'), value: 'today' }, { label: __('Log'), value: 'log' }] });
		tabs.pills.forEach((p) => { p.el.dataset.tab = p.option.value; });
		tabs.$el.appendTo(this.$body.find('.cdrw-tabs'));
		this.makeLogFilters();
		this.showTab('today');
	}

	showTab(tab) {
		this.tab = tab;
		this.$body.find('.cdrw-today').toggle(tab === 'today');
		this.$body.find('.cdrw-log').toggle(tab === 'log');
		return tab === 'log' ? this.loadLog() : this.refresh();
	}

	makeLogFilters() {
		const $f = this.$body.find('.cdrw-log-filters');
		const field = (fieldname, label, value) => {
			const c = frappe.ui.form.make_control({ parent: $f, render_input: true,
				df: { fieldtype: 'Date', fieldname, label, change: () => this.loadLog() } });
			c.set_value(value);
			return c;
		};
		this.logFrom = field('from_date', __('From'), frappe.datetime.add_days(frappe.datetime.get_today(), -6));
		this.logTo = field('to_date', __('To'), frappe.datetime.get_today());
		$(`<button class="btn btn-default btn-sm">${__('Export CSV')}</button>`).appendTo($f)
			.on('click', () => this.exportLog());
	}

	loadLog() {
		if (this.tab !== 'log' || !this.logFrom) return Promise.resolve();
		const args = { from_date: this.logFrom.get_value(), to_date: this.logTo.get_value() };
		if (!args.from_date || !args.to_date) return Promise.resolve();
		const seq = (this.logSeq = (this.logSeq || 0) + 1);
		this.log = null; // nothing to export until THIS range has loaded
		this.$logBody.html(`<div class="card-box cdrw-note">${__('Loading…')}</div>`);
		const failed = () => {
			if (seq === this.logSeq) this.$logBody.html(`<div class="card-box cdrw-note">${__('The log could not be loaded. Check the dates and try again.')}</div>`);
		};
		return this.call('get_log', args, { error: failed }).then((r) => {
			if (seq !== this.logSeq) return; // a newer request owns the table
			if (!r.message) return failed();
			this.log = r.message;
			this.renderLog();
		});
	}

	renderLog() {
		const log = this.log;
		const rows = cdrwLogRows(log.lines);
		const body = rows.map((r) => `
			<tr>
				<td class="cdrw-when">${cdrwEsc(frappe.datetime.str_to_user(r.date))} ${cdrwEsc(r.time)}</td>
				<td>${cdrwEsc(r.label)}</td>
				<td>${cdrwEsc(r.detail)} <a href="${cdrwVoucherUrl(r.voucherType, r.voucherNo)}" class="text-muted">${cdrwEsc(r.voucherNo)}</a></td>
				<td>${cdrwEsc(frappe.user.full_name(r.by))}</td>
				<td class="num">${r.amount > 0 ? cdrwMoney(r.amount) : ''}</td>
				<td class="num">${r.amount < 0 ? cdrwMoney(-r.amount) : ''}</td>
				<td class="num">${cdrwMoney(r.balance)}</td>
			</tr>`).join('');
		const empty = rows.length ? '' : `<tr><td colspan="7" class="text-muted">${__('No cash moved in these dates.')}</td></tr>`;
		this.$logBody.html(`<div class="card-box" style="overflow-x:auto"><table>
			<thead><tr><th>${__('When')}</th><th>${__('What')}</th><th>${__('Details')}</th><th>${__('By')}</th>
				<th class="num">${__('In')}</th><th class="num">${__('Out')}</th><th class="num">${__('Balance')}</th></tr></thead>
			<tbody>
				<tr><td colspan="6" class="text-muted">${__('Opening balance')}</td><td class="num">${cdrwMoney(log.opening)}</td></tr>
				${body}${empty}
				<tr><td colspan="4"><b>${__('Totals, without count differences')}</b></td><td class="num">${cdrwMoney(log.cash_in)}</td>
					<td class="num">${cdrwMoney(log.cash_out)}</td><td class="num"><b>${cdrwMoney(log.closing)}</b></td></tr>
			</tbody></table></div>`);
	}

	exportLog() {
		if (!this.log) return;
		const blob = new Blob([cdrwLogCsv(this.log)], { type: 'text/csv' });
		const a = document.createElement('a');
		a.href = URL.createObjectURL(blob);
		a.download = `cash-log-${this.log.from_date}-to-${this.log.to_date}.csv`;
		a.click();
		setTimeout(() => URL.revokeObjectURL(a.href), 1000);
	}

	call(method, args, opts) {
		return frappe.call(Object.assign({ method: `${CDRW_API}.${method}`, args }, opts || {}));
	}

	refresh() {
		return this.call('get_today', {}).then((r) => {
			if (!r.message) return;
			this.data = r.message;
			this.render();
		});
	}

	render() {
		const d = this.data;
		const counted = d.closed_today;
		const cell = (label, value, cls) => `<div><div class="text-muted">${label}</div><div class="${cls || ''}">${value}</div></div>`;
		const status = counted
			? cell(__('Counted at {0}', [cdrwTime(counted.counted_at)]), `${cdrwMoney(counted.counted)}, ${
				counted.is_cutoff ? __('first count') : cdrwEsc(cdrwDifferenceText(counted.variance))}`)
			: `<div>${frappe.ui.badge.html({ label: __('Not counted today'), theme: 'amber' })}</div>`;
		this.$summary.html(cell(__('The drawer should hold'), cdrwMoney(d.expected), 'cdrw-figure')
			+ cell(__('Opening'), cdrwMoney(d.opening)) + cell(__('Cash in'), cdrwMoney(d.cash_in))
			+ cell(__('Paid out'), cdrwMoney(d.cash_out)) + status);
		this.renderActions();
		this.renderLines();
	}

	renderActions() {
		const d = this.data;
		this.$actions.empty();
		const add = (label, cls, fn) => {
			$(`<button class="btn ${cls}">${label}</button>`).appendTo(this.$actions).on('click', fn);
		};
		add(__('Close the day'), 'btn-primary', () => this.closeDialog());
		add(__('Deposit to bank'), 'btn-default', () => this.depositDialog());
		add(__('Add cash from bank'), 'btn-default', () => this.fromBankDialog());
		add(__('Cash expense'), 'btn-default', () => this.expenseDialog());
		if (d.can_undo_close) add(__('Undo the last count'), 'btn-default', () => this.undoClose());
	}

	renderLines() {
		const d = this.data;
		const rows = cdrwRows(d.lines, d.is_manager);
		const button = (attr, id, label) => `<button class="btn btn-default btn-xs" data-${attr}="${cdrwEsc(id)}">${label}</button> `;
		const link = (type, no) => `<a href="${cdrwVoucherUrl(type, no)}" class="text-muted">${cdrwEsc(no)}</a>`;
		// One layout for the three lists: when, what, details, amount, buttons.
		const line = (when, what, details, amount, buttons) => `<tr><td class="cdrw-when">${when}</td><td>${what}</td><td>${details}</td>
			<td class="num">${cdrwMoney(amount)}</td><td class="cdrw-do">${buttons || ''}</td></tr>`;
		const card = (title, head, body) => `<div class="card-box">${title ? `<div class="cdrw-title">${title}</div>` : ''}<table>
			<thead><tr><th>${head[0]}</th><th>${head[1]}</th><th>${head[2]}</th><th class="num">${__('Amount')}</th><th></th></tr></thead>
			<tbody>${body}</tbody></table></div>`;
		let html = '';
		if (!rows.length && !d.other && !d.older_lines) {
			html = `<div class="card-box cdrw-note">${__('No cash has moved since the last close.')}</div>`;
		} else {
			html = card('', [__('Time'), __('What'), __('Details')],
				(d.older_lines ? line('', ffl.count(d.older_lines, 'line before today', 'lines before today'), '', d.older_net) : '')
				+ rows.map((r) => line(cdrwEsc(r.time), cdrwEsc(r.label), `${cdrwEsc(r.detail)} ${link(r.voucherType, r.voucherNo)}`, r.amount,
					(r.fix ? button('fix', r.fix, __('Change method')) : '')
					+ (r.fixReceipt ? button('fix-receipt', r.fixReceipt, __('Change method')) : '')
					+ (r.undo ? button('entry', r.undo, __('Undo')) : ''))).join('')
				+ (d.other ? line('', __('Other changes, not listed'), '', d.other) : ''));
		}
		// Corrections to the days before the first count: in the books, never in the drawer, left out of the figure above.
		if (Math.abs(Number(d.history) || 0) >= 0.005) {
			html += `<div class="card-box cdrw-note">${__('Corrections from before the first count, not in the drawer: {0}',
				[cdrwMoney(d.history)])}</div>`;
		}
		// Seller payments that went to a bank account: not in the drawer, listed so they can be undone or their method changed.
		if ((d.bank_payouts || []).length) {
			html += card(__('Sellers paid from the bank today'), [__('Paid by'), __('Details'), ''], d.bank_payouts.map((b) => line(cdrwEsc(b.method),
				cdrwEsc(b.detail), '', b.amount,
				(!b.can_fix ? '' : b.purchase_receipt ? button('fix-receipt', b.purchase_receipt, __('Change method'))
					: button('fix', b.acquisition, __('Change method')))
				+ (b.can_undo ? button('entry', b.entry, __('Undo')) : ''))).join(''));
		}
		// Receive Goods purchases from private sellers with no seller payment standing (never recorded, or undone):
		// a manager records it from here.
		if ((d.unpaid_goods_receipts || []).length) {
			html += card(__('Private sellers with no payment recorded'), [__('Received'), __('Receipt'), __('Seller')], d.unpaid_goods_receipts.map((u) => line(
				cdrwEsc(frappe.datetime.str_to_user(u.posting_date)), link('Purchase Receipt', u.purchase_receipt),
				cdrwEsc(u.customer || '') + (u.method ? `, ${__('{0} payment undone', [cdrwEsc(u.method)])}` : ''), u.amount,
				u.can_fix ? button('fix-receipt', u.purchase_receipt, u.method ? __('Record again') : __('Record payment'))
					+ button('paid-outside', u.purchase_receipt, __('Paid outside the system')) : '')).join(''));
		}
		this.$lines.html(html);
		this.$lines.find('[data-entry]').on('click', (e) => this.undoEntry($(e.currentTarget).data('entry')));
		this.$lines.find('[data-fix]').on('click', (e) => this.payoutDialog($(e.currentTarget).data('fix')));
		this.$lines.find('[data-fix-receipt]').on('click', (e) => this.goodsPayoutDialog($(e.currentTarget).data('fix-receipt')));
		this.$lines.find('[data-paid-outside]').on('click', (e) => this.paidOutsideDialog($(e.currentTarget).data('paid-outside')));
	}

	done(message) {
		frappe.show_alert({ message, indicator: 'green' }, 6);
		this.log = null;
		return this.refresh();
	}

	// ---- the four actions ------------------------------------------------

	depositDialog() {
		const d = this.data;
		const dialog = new frappe.ui.Dialog({
			title: __('Deposit to the bank'),
			fields: [
				{ fieldtype: 'Currency', fieldname: 'amount', label: __('Amount'), reqd: 1 },
				{ fieldtype: 'Data', fieldname: 'reference', label: __('Deposit slip or reference') },
			],
			primary_action_label: __('Record deposit'),
			primary_action: (v) => {
				const bad = cdrwCheckAmount(v.amount);
				if (bad) return frappe.msgprint(bad);
				this.call('record_deposit', { company: d.company, amount: v.amount, reference: v.reference }, { freeze: true })
					.then((r) => { if (r.message) { dialog.hide(); this.done(__('Deposit recorded: {0}', [cdrwMoney(v.amount)])); } });
			},
		});
		dialog.show();
	}

	fromBankDialog() {
		const d = this.data;
		const dialog = new frappe.ui.Dialog({
			title: __('Add cash from the bank'),
			fields: [
				{ fieldtype: 'Currency', fieldname: 'amount', label: __('Amount put in the drawer'), reqd: 1 },
				{ fieldtype: 'Data', fieldname: 'reference', label: __('Withdrawal slip or reference') },
			],
			primary_action_label: __('Record'),
			primary_action: (v) => {
				const bad = cdrwCheckAmount(v.amount);
				if (bad) return frappe.msgprint(bad);
				this.call('record_from_bank', { company: d.company, amount: v.amount, reference: v.reference }, { freeze: true })
					.then((r) => { if (r.message) { dialog.hide(); this.done(__('Cash added from bank: {0}', [cdrwMoney(v.amount)])); } });
			},
		});
		dialog.show();
	}

	expenseDialog() {
		const d = this.data;
		const dialog = new frappe.ui.Dialog({
			title: __('Cash expense'),
			fields: [
				{ fieldtype: 'Currency', fieldname: 'amount', reqd: 1,
					label: __('Amount with tax, up to {0}', [cdrwMoney(d.expense_cap)]) },
				{ fieldtype: 'Column Break' },
				{ fieldtype: 'Select', fieldname: 'account', label: __('What it was for'), reqd: 1,
					options: [{ value: '', label: '' }, ...d.expense_accounts.map((a) => ({ value: a.name, label: a.label }))] },
				{ fieldtype: 'Section Break' },
				{ fieldtype: 'Small Text', fieldname: 'memo', label: __('What was bought'), reqd: 1 },
				{ fieldtype: 'Attach', fieldname: 'receipt', label: __('Photo of the receipt') },
			],
			primary_action_label: __('Record expense'),
			primary_action: (v) => {
				const bad = cdrwCheckExpense(v, d.expense_cap);
				if (bad) return frappe.msgprint(bad);
				this.call('record_expense', {
					company: d.company, amount: v.amount, expense_account: v.account, memo: v.memo, receipt: v.receipt,
				}, { freeze: true }).then((r) => {
					if (r.message) { dialog.hide(); this.done(__('Expense recorded: {0}', [cdrwMoney(v.amount)])); }
				});
			},
		});
		dialog.show();
	}

	closeDialog() {
		const d = this.data;
		let preview = null;
		let timer = null;
		const hasCount = (v) => !(v === undefined || v === null || v === '');
		const dialog = new frappe.ui.Dialog({
			title: __('Close the day'),
			fields: [
				{ fieldtype: 'Currency', fieldname: 'counted', label: __('Cash counted in the drawer'), reqd: 1,
					onchange: () => schedule() },
				{ fieldtype: 'HTML', fieldname: 'preview' },
				{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Why is it off?'), hidden: 1 },
				{ fieldtype: 'HTML', hidden: d.open_shifts ? 0 : 1, options: `<div class="text-muted">${
					__('This also closes {0}.', [ffl.count(d.open_shifts, 'open register shift', 'open register shifts')])}</div>` },
			],
			primary_action_label: __('Close the day'),
			primary_action: (v) => {
				if (!hasCount(v.counted)) return frappe.msgprint(__('Enter the cash you counted.'));
				// The figures on screen must be for THIS count: look again first when they are not (a quick
				// confirm before the preview arrived), so the reason box is there when it is needed.
				const current = preview && Number(preview.counted) === Number(v.counted) ? Promise.resolve() : refreshPreview();
				current.then(() => {
					const values = dialog.get_values(true) || v;
					if (preview && cdrwNeedsReason(preview.variance, preview.threshold, preview.first_count)
							&& !String(values.reason || '').trim()) {
						return frappe.msgprint(__('Write a short reason for the difference.'));
					}
					this.call('close_day', {
						company: d.company, counted: values.counted, reason: values.reason,
						expected_seen: preview ? preview.expected : null,
					}, {
						freeze: true, freeze_message: __('Closing the day…'),
						// Refused (for instance the books moved while counting): show the new expected figure and
						// let the person confirm once more, on that figure.
						error: () => { preview = null; refreshPreview(); },
					}).then((r) => {
						if (!r.message) return;
						dialog.hide();
						const m = r.message;
						if (m.pos_errors && m.pos_errors.length) {
							frappe.msgprint({ title: __('A register shift did not close'), indicator: 'orange',
								message: __('Your count is saved, but this shift needs a manager: {0}', [cdrwEsc(m.pos_errors.join('; '))]) });
						}
						this.done(__('Day closed: {0}', [cdrwDifferenceText(m.variance)]));
					});
				});
			},
		});
		const refreshPreview = () => {
			const counted = dialog.get_value('counted');
			if (!hasCount(counted)) return Promise.resolve();
			return this.call('preview_close', { company: d.company, counted }).then((r) => {
				if (!r.message) return;
				preview = r.message;
				dialog.fields_dict.preview.$wrapper.html(cdrwPreviewHtml(preview));
				dialog.set_df_property('reason', 'hidden', cdrwNeedsReason(preview.variance, preview.threshold, preview.first_count) ? 0 : 1);
			});
		};
		const schedule = () => {
			clearTimeout(timer);
			timer = setTimeout(refreshPreview, 300);
		};
		dialog.fields_dict.counted.$input.on('input', schedule);
		dialog.onhide = () => clearTimeout(timer);
		dialog.show();
		dialog.fields_dict.counted.$input.trigger('focus');
	}

	payoutDialog(acquisition) {
		const dialog = new frappe.ui.Dialog({
			title: __('How was the seller paid?'),
			fields: [
				{ fieldtype: 'Select', fieldname: 'method', label: __('Paid by'), reqd: 1, options: this.data.payout_methods.join('\n'), default: 'Cash' },
				{ fieldtype: 'HTML', options: `<div class="text-muted">${__('Replaces the payment recorded for {0}.', [cdrwEsc(acquisition)])}</div>` },
			],
			primary_action_label: __('Record'),
			primary_action: (v) => {
				this.call('record_payout', { acquisition, method: v.method }, { freeze: true })
					.then((r) => { if (r.message) { dialog.hide(); this.done(__('Seller payment recorded: {0}', [v.method])); } });
			},
		});
		dialog.show();
	}

	// A seller paid for received goods (Receive Goods): the method, and its reference unless Cash. Replaces the payment
	// recorded at receive, or records an undone one again (refused once a count relied on it).
	goodsPayoutDialog(receipt) {
		const methods = this.data.payout_methods;
		const dialog = new frappe.ui.Dialog({
			title: __('Seller payment for {0}', [cdrwEsc(receipt)]),
			fields: [
				{ fieldtype: 'Select', fieldname: 'method', label: __('Paid by'), reqd: 1, options: methods.join('\n'), default: 'Cash' },
				{ fieldtype: 'Data', fieldname: 'reference', label: __('Check number, Zelle confirmation or ACH reference'),
					depends_on: "eval:doc.method !== 'Cash'", mandatory_depends_on: "eval:doc.method !== 'Cash'" },
			],
			primary_action_label: __('Record'),
			primary_action: (v) => {
				// The shared check (pos_tender_guard.js), against the server's methods.
				const bad = ffl.payoutProblem(v.method, v.reference, methods);
				if (bad) {
					return frappe.msgprint(bad === 'reference' ? __('Enter the {0} reference.', [v.method]) : __('Pick how the seller was paid.'));
				}
				this.call('record_goods_payout', { purchase_receipt: receipt, method: v.method, reference: v.reference }, { freeze: true })
					.then((r) => {
						// Recorded only when the server names the entry it booked.
						if (r.message && r.message.entry) { dialog.hide(); this.done(__('Seller payment recorded: {0}', [v.method])); }
					});
			},
		});
		dialog.show();
	}

	// The seller of this purchase was paid outside the system (a hand journal entry, a check booked in QuickBooks):
	// one click opens this, the note is required, the button confirms. Books nothing; the purchase leaves the list and
	// cannot be paid here until the mark is cleared (on the receipt).
	paidOutsideDialog(receipt) {
		const dialog = new frappe.ui.Dialog({
			title: __('Paid outside the system'),
			fields: [
				{ fieldtype: 'HTML', options: `<p>${__('Nothing is booked, and {0} cannot be paid here after this.', [cdrwEsc(receipt)])}</p>` },
				{ fieldtype: 'Small Text', fieldname: 'note', label: __('How was the seller paid?'), reqd: 1 },
			],
			primary_action_label: __('Mark as paid outside'),
			primary_action: (v) => {
				if (!String(v.note || '').trim()) return frappe.msgprint(__('Write how the seller was paid.'));
				this.call('mark_paid_outside', { purchase_receipt: receipt, note: v.note }, { freeze: true })
					.then((r) => { if (r.message && r.message.purchase_receipt) { dialog.hide(); this.done(__('Marked as paid outside the system')); } });
			},
		});
		dialog.show();
	}

	undoEntry(entry) {
		const l = this.data.lines.concat(this.data.bank_payouts || []).find((x) => String(x.entry) === String(entry)) || {};
		frappe.confirm(__('Undo this entry? {0}, {1}', [cdrwEsc(l.label || __('Seller paid by {0}', [l.method])), cdrwMoney(Math.abs(l.amount))]), () => {
			this.call('undo_entry', { entry }, { freeze: true }).then((r) => { if (r.message) this.done(__('Entry undone')); });
		});
	}

	undoClose() {
		const last = this.data.last_close;
		frappe.confirm(__('Undo the {0} count of {1}? That day has to be counted again. Register shifts stay closed.',
			[frappe.datetime.str_to_user(last.business_date), cdrwMoney(last.counted)]), () => {
			this.call('undo_close', { close: last.name }, { freeze: true }).then((r) => { if (r.message) this.done(__('Count undone')); });
		});
	}
}

// Node (the unit tests) has `module`; the browser does not.
if (typeof module !== 'undefined' && module.exports) {
	module.exports = {
		cdrwMoney, cdrwEsc, cdrwTime, cdrwDifferenceText, cdrwNeedsReason, cdrwCheckAmount,
		cdrwCheckExpense, cdrwRows, cdrwVoucherUrl, cdrwPreviewHtml, cdrwLogRows, cdrwLogCsv,
	};
}
