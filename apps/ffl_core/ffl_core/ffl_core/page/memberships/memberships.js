// Memberships: one page for the store's memberships (Gun Shop sidebar → Customers).
//
// Totals, the Needs attention list (managers), the plans and the member list. Selling, taking
// payment, retrying a card, cancelling and dropping go through window.ffl.memberships, the same
// code as the Customer form's Memberships panel (public/js/customer_memberships.js). A new plan is
// three fields; saving it makes the plan's billed item (Membership Plan validate).
// Rules: ffl_core/membership.py. The `mshp` prefix keeps clear of the other desk pages' globals.

const MSHP_API = 'ffl_core.membership.';
const MSHP_STATUSES = ['Active', 'Past Due', 'Suspended', 'Pending', 'Cancelled', 'Expired'];

if (typeof frappe !== 'undefined') {
	frappe.pages['memberships'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Memberships'), single_column: true });
		wrapper.memberships_app = new MembershipsPage(page);
	};
	frappe.pages['memberships'].on_page_show = function (wrapper) {
		if (wrapper.memberships_app) wrapper.memberships_app.load();
	};
}

const mshpEsc = (s) => frappe.utils.escape_html(s == null ? '' : String(s));
const mshpDate = (d) => (d ? frappe.datetime.str_to_user(d) : '');
const mshpLink = (id, name) => `<a href="/app/customer/${encodeURIComponent(id)}">${mshpEsc(name || id)}</a>`;
const mshpTable = (labels, body) => `<table><thead><tr>${labels.map((l) => `<th>${l}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table>`;

class MembershipsPage {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.filters = { search: '', plan: '', status: 'Active' };
		this.start = 0;
		page.set_primary_action(__('Sell membership'), () => this.sell());
		page.add_button(__('Renewal settings'), () => frappe.set_route('Form', 'Membership Settings'));
		this.$body = $(`<div class="mshp">
			<style>
				.mshp { padding: 4px 16px 64px; }
				.mshp .mshp-tiles, .mshp .mshp-card { border: 1px solid var(--border-color); border-radius: var(--border-radius-md); margin-bottom: 16px; }
				.mshp .mshp-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 12px; padding: 12px 16px; }
				.mshp .mshp-tiles b { display: block; font-size: 22px; line-height: 1.4; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--heading-color); }
				.mshp .mshp-title { font-weight: 600; padding: 12px 16px 4px; }
				.mshp .mshp-note { padding: 12px 16px; color: var(--text-muted); }
				.mshp table { width: 100%; }
				.mshp th, .mshp td { padding: 8px 16px; text-align: left; vertical-align: top; }
				.mshp th { font-weight: 400; color: var(--text-muted); }
				.mshp tbody tr { border-top: 1px solid var(--border-color); }
				.mshp .mshp-do { text-align: right; white-space: nowrap; }
				.mshp .mshp-do .btn { margin: -3px 0; }
				.mshp .mshp-controls { display: flex; gap: 8px; flex-wrap: wrap; padding: 4px 16px 8px; }
				.mshp .mshp-controls > * { flex: 1 1 130px; max-width: 220px; }
				.mshp .mshp-controls select { appearance: auto; }
				@media (max-width: 767px) {
					.mshp thead { display: none; }
					.mshp tr { display: flex; flex-wrap: wrap; gap: 2px 12px; padding: 8px 16px; }
					.mshp td { padding: 0; } .mshp td:empty { display: none; }
					.mshp td:first-child { flex: 1 0 100%; }
				}
			</style>
			<div class="mshp-tiles"></div>
			<div class="mshp-attention"></div>
			<div class="mshp-plans-wrap"></div>
			<div class="mshp-members-wrap"></div>
		</div>`).appendTo(page.main);
		this.$body.on('click', '[data-act]', (e) => this.onAct($(e.currentTarget)));
	}

	async load() {
		let out;
		try {
			out = await frappe.xcall(MSHP_API + 'page_overview');
		} catch (e) { return; }
		this.data = out;
		if (out.can_edit_plans && !this.newPlanButton) {
			this.newPlanButton = this.page.add_button(__('New plan'), () => this.planDialog());
		}
		this.renderTiles();
		this.renderAttention();
		this.renderPlans();
		if (!this.$members) this.renderMemberControls();
		this.loadMembers(true);
	}

	activePlans() {
		return ((this.data && this.data.plans) || []).filter((p) => p.active);
	}

	renderTiles() {
		const t = this.data.totals;
		const tile = (label, value) => `<div><span class="text-muted">${label}</span><b>${value}</b></div>`;
		this.$body.find('.mshp-tiles').html(tile(__('Active members'), t.active)
			+ tile(__('Monthly billing'), format_currency(t.monthly)) + tile(__('Renewing in 7 days'), t.renewing_soon));
	}

	renderAttention() {
		const $w = this.$body.find('.mshp-attention').empty();
		const att = this.data.attention;
		if (!att) return;
		const rows = att.rows || [];
		if (!att.renewals_on && this.data.plans.length) {
			$w.append(`<div class="mshp-card mshp-note" style="color:var(--orange-600)">${__('Renewals are not charged automatically. Turn that on in Renewal settings.')}</div>`);
		}
		if (!rows.length) return;
		const btn = (act, i, label) => ` <button class="btn btn-xs btn-default" data-act="${act}" data-row="${i}">${mshpEsc(label)}</button>`;
		const body = rows.map((row, i) => {
			const pending = row.status === 'Pending';
			// can_cancel is false on a live membership only while its card charge waits for the gateway.
			const waiting = !pending && !row.can_cancel;
			const buttons = (row.can_retry ? btn('retry', i, waiting ? __('Look up card charge') : __('Retry card')) : '')
				+ (!pending && row.can_cancel ? btn('pay', i, __('Take payment')) : '')
				+ (pending && row.can_drop ? btn('collect', i, __('Take payment')) + btn('drop', i, __('Drop')) : '')
				+ (row.can_cancel ? btn('cancel', i, __('Cancel')) : '');
			return `<tr>
				<td>${mshpLink(row.customer, row.customer_name)}</td>
				<td>${mshpEsc(row.plan)} ${window.ffl.memberships.badge(row.status)}</td>
				<td>${row.reason === __(row.status) ? '' : `<div>${mshpEsc(row.reason)}</div>`}${mshpEsc(row.detail)}</td>
				<td>${row.sales_invoice ? `<a href="/app/sales-invoice/${encodeURIComponent(row.sales_invoice)}">${mshpEsc(row.sales_invoice)}</a> ${format_currency(row.outstanding)}` : ''}</td>
				<td class="mshp-do">${buttons}</td></tr>`;
		}).join('');
		$w.append(`<div class="mshp-card"><div class="mshp-title">${__('Needs attention')}</div>${
			mshpTable([__('Customer'), __('Plan'), __('Why'), __('Invoice'), ''], body)}</div>`);
	}

	renderPlans() {
		const $w = this.$body.find('.mshp-plans-wrap').empty();
		const plans = this.data.plans || [];
		const canEdit = this.data.can_edit_plans;
		if (!plans.length) {
			$w.append(`<div class="mshp-card mshp-note">${canEdit ? __('No plans yet.') : __('No plans yet. Ask a manager to create one.')}</div>`);
			return;
		}
		const { feeText, perPeriod, termNote, badge } = window.ffl.memberships;
		const lines = (list) => list.filter(Boolean).map((t) => `<div>${mshpEsc(t)}</div>`).join('');
		$w.append(`<div class="mshp-card"><div class="mshp-title">${__('Plans')}</div>${mshpTable(
			[__('Plan'), __('Price'), __('Includes'), '', ''], plans.map((p, i) => `<tr>
				<td>${mshpEsc(p.name)}${p.active ? '' : ` ${badge('Off')}`}</td>
				<td>${lines([`${format_currency(p.price)} ${perPeriod(p)}`, termNote(p), ...(p.fees || []).map((f) => feeText(f, p)),
					p.grace_enabled ? ffl.count(p.grace_days, 'day of grace', 'days of grace') : ''])}</td>
				<td>${lines([p.max_members > 1 ? __('Up to {0} people', [p.max_members]) : '', (p.eligibility || []).join(' / '), ...(p.benefits || [])])}</td>
				<td class="mshp-do">${ffl.count(p.members, 'member', 'members')}</td>
				<td class="mshp-do">${canEdit ? `<button class="btn btn-xs btn-default" data-act="edit-plan" data-plan="${i}">${__('Edit')}</button>` : ''}</td>
			</tr>`).join(''))}</div>`);
	}

	renderMemberControls() {
		const $w = $(`<div class="mshp-card"><div class="mshp-title">${__('Members')}</div></div>`).appendTo(this.$body.find('.mshp-members-wrap'));
		const $c = $('<div class="mshp-controls"></div>').appendTo($w);
		const $search = $(`<input type="search" class="form-control input-sm" placeholder="${__('Name or phone')}" aria-label="${__('Name or phone')}">`).appendTo($c);
		this.$planFilter = $(`<select class="form-control input-sm" aria-label="${__('Plan')}"></select>`).appendTo($c);
		const $status = $(`<select class="form-control input-sm" aria-label="${__('Status')}"><option value="">${__('Every status')}</option>
			${MSHP_STATUSES.map((s) => `<option value="${mshpEsc(s)}" ${s === this.filters.status ? 'selected' : ''}>${mshpEsc(__(s))}</option>`).join('')}</select>`).appendTo($c);
		this.$members = $(mshpTable([__('Member'), __('Plan'), __('Status'), __('Next charge'), __('Card')], '')).appendTo($w);
		this.$more = $(`<button class="btn btn-sm btn-default" style="display:none;margin:4px 16px 12px">${__('Show more')}</button>`).appendTo($w);
		$search.on('input', frappe.utils.debounce(() => { this.filters.search = $search.val(); this.loadMembers(true); }, 300));
		this.$planFilter.on('change', () => { this.filters.plan = this.$planFilter.val(); this.loadMembers(true); });
		$status.on('change', () => { this.filters.status = $status.val(); this.loadMembers(true); });
		this.$more.on('click', () => this.loadMembers(false));
	}

	async loadMembers(reset) {
		const plans = (this.data && this.data.plans) || [];
		this.$body.find('.mshp-members-wrap').toggle(plans.length > 0);
		if (!plans.length) return;
		const current = this.filters.plan;
		this.$planFilter.html(`<option value="">${mshpEsc(__('Every plan'))}</option>`
			+ plans.map((p) => `<option value="${mshpEsc(p.name)}" ${p.name === current ? 'selected' : ''}>${mshpEsc(p.name)}</option>`).join(''));
		if (reset) this.start = 0;
		// Only the latest request draws: a slower earlier search must not land under a newer filter.
		const ticket = (this.ticket = (this.ticket || 0) + 1);
		let out;
		try {
			out = await frappe.xcall(MSHP_API + 'page_members', Object.assign({ start: this.start }, this.filters));
		} catch (e) { return; }
		if (ticket !== this.ticket) return;
		const $tb = this.$members.find('tbody');
		if (reset) $tb.empty();
		(out.rows || []).forEach((m) => {
			const next = m.ends_on ? __('Ends {0}', [mshpDate(m.ends_on)])
				: m.next_charge_date ? mshpDate(m.next_charge_date)
					: m.auto_renew ? '' : __('Auto-renew off');
			$tb.append(`<tr><td>${mshpLink(m.customer, m.customer_name)}${m.members ? ` <span class="text-muted">+${mshpEsc(m.members)}</span>` : ''}</td>
				<td>${mshpEsc(m.plan)}</td><td>${window.ffl.memberships.badge(m.status)}</td><td>${mshpEsc(next)}</td><td>${mshpEsc(m.card_summary)}</td></tr>`);
		});
		if (reset && !(out.rows || []).length) {
			$tb.append(`<tr><td colspan="5" class="text-muted">${__('No members match.')}</td></tr>`);
		}
		this.start += (out.rows || []).length;
		this.$more.toggle(!!out.more);
	}

	sell() {
		const plans = this.activePlans();
		if (!plans.length) {
			frappe.msgprint(this.data && this.data.can_edit_plans ? __('Create a plan first, with New plan.') : __('No membership plan is on sale yet.'));
			return;
		}
		window.ffl.memberships.act('sell', { refresh: () => this.load() }, null, { plans });
	}

	onAct($b) {
		const what = $b.attr('data-act');
		if (what === 'edit-plan') return this.planDialog(this.data.plans[Number($b.attr('data-plan'))]);
		const row = ((this.data.attention && this.data.attention.rows) || [])[Number($b.attr('data-row'))];
		if (!row) return;
		const ctx = { customer: row.customer, customer_name: row.customer_name, refresh: () => this.load() };
		window.ffl.memberships.act(what, ctx, { name: row.membership, plan: row.plan, status: row.status, current_period_end: row.current_period_end,
			term_end: row.term_end, committed: row.committed, can_refund: row.can_refund });
	}

	// New plan: name, period and price; the rest folded under More options. Saving makes the
	// plan's billed item (and the sign-up fee's, when there is one). A plan's fees are edited on
	// the plan form (its Fees table).
	planDialog(plan) {
		const editing = !!plan;
		const d = new frappe.ui.Dialog({
			title: editing ? __('Plan {0}', [plan.name]) : __('New plan'),
			fields: [
				{ fieldtype: 'Data', fieldname: 'plan_name', label: __('Plan name'), reqd: 1, read_only: editing ? 1 : 0, default: editing ? plan.name : '' },
				{ fieldtype: 'Select', fieldname: 'billing_period', label: __('Billed'), reqd: 1, options: 'Monthly\nYearly\nWhole term',
					default: editing ? plan.billing_period : 'Monthly', read_only: editing && plan.members ? 1 : 0 },
				{ fieldtype: 'Int', fieldname: 'term_months', label: __('Term (months)'), default: editing && plan.term_months ? plan.term_months : null,
					read_only: editing && plan.members ? 1 : 0 },
				{ fieldtype: 'Currency', fieldname: 'price', label: __('Price per period'), reqd: 1, default: editing ? plan.price : null },
				{ fieldtype: 'Int', fieldname: 'max_members', label: __('People per membership'), default: editing ? (plan.max_members || 1) : 1 },
				...(editing ? [{ fieldtype: 'Check', fieldname: 'active', label: __('On sale'), default: plan.active,
					description: __('Unticked: no new sign-ups. Current members keep it.') }] : []),
				{ fieldtype: 'Section Break', label: __('More options'), collapsible: 1 },
				...(editing ? [] : [{ fieldtype: 'Currency', fieldname: 'signup_fee', label: __('Sign-up fee'), default: 0 }]),
				{ fieldtype: 'Check', fieldname: 'auto_renew_default', label: __('Auto-renew by default'), default: editing ? plan.auto_renew_default : 1 },
				{ fieldtype: 'Check', fieldname: 'grace_enabled', label: __('Grace period when a renewal is declined'), default: editing ? plan.grace_enabled : 0 },
				{ fieldtype: 'Int', fieldname: 'grace_days', label: __('Grace days'), depends_on: 'grace_enabled', default: editing ? plan.grace_days : 7 },
				{ fieldtype: 'Link', fieldname: 'terms_template', label: __('Membership terms'), options: 'Agreement Template',
					default: editing ? plan.terms_template : '', get_query: () => ({ filters: { scope: 'Per document', active: 1 } }) },
				{ fieldtype: 'Small Text', fieldname: 'description', label: __('Description'), default: editing ? plan.description : '' },
				{ fieldtype: 'HTML', fieldname: 'tax_note', options: `<p class="text-muted">${__('For a tax-exempt plan, set an exempt tax template on its item after saving.')}</p>` },
				...(editing ? [{ fieldtype: 'HTML', fieldname: 'benefits_link', options: `${(plan.fees || []).map((f) => `<div>${mshpEsc(window.ffl.memberships.feeText(f, plan))}</div>`).join('')}<p><a class="btn btn-xs btn-default" href="/app/membership-plan/${encodeURIComponent(plan.name)}">${mshpEsc(__('Edit fees and member prices'))}</a></p>` }] : []),
			],
			primary_action_label: editing ? __('Save') : __('Create plan'),
			primary_action: async (v) => {
				const fields = { billing_period: v.billing_period, term_months: v.term_months || 0, price: v.price, max_members: v.max_members || 1,
					auto_renew_default: v.auto_renew_default ? 1 : 0, grace_enabled: v.grace_enabled ? 1 : 0,
					grace_days: v.grace_enabled ? v.grace_days : 0, terms_template: v.terms_template || null, description: v.description || null };
				try {
					if (editing) {
						fields.active = v.active ? 1 : 0;
						await frappe.xcall('frappe.client.set_value', { doctype: 'Membership Plan', name: plan.name, fieldname: fields });
					} else {
						const fees = v.signup_fee > 0 ? [{ charge: 'Sign-up only', amount: v.signup_fee }] : [];
						await frappe.xcall('frappe.client.insert', { doc: Object.assign({ doctype: 'Membership Plan', plan_name: v.plan_name, active: 1, fees }, fields) });
					}
				} catch (e) { return; /* the server message already showed; the dialog stays open */ }
				d.hide();
				frappe.show_alert({ message: editing ? __('Plan saved') : __('Plan created'), indicator: 'green' });
				this.load();
			},
		});
		d.show();
	}
}
