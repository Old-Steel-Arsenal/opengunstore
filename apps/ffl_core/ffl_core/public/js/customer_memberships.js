// Memberships panel on the Customer form (rules: ffl_core/membership.py).
//   Lists the customer's memberships (plan, status, period, next charge, renewal card) under the
//   Agreements section and sells a new one: pick the plan → the plan's terms signed for that
//   membership (the existing agreement flow, Per document) → the server builds and submits the
//   Sales Invoice → payment the counter's usual way. With auto-renew on the card is charged on the
//   terminal and saved for recurring charges (card-on-file gates apply); untick auto-renew to take
//   any other tender. The membership turns Active once its invoice is paid (server side).
//   An overdue renewal (Past Due / Suspended / not charged) offers Retry card (managers) and Take
//   payment (any tender on the renewal invoice); paid, it is Active again from the original due date.
//   A family or group plan (People per Membership above 1) lists the membership's members under its
//   row with Add member / Remove; a customer who is a member of someone else's membership sees it
//   as a read-only row naming the holder.
//   Shown only once the store has an active plan or the customer has a membership.
//   Verifications (rules: ffl_core/verification.py) sit under it once the store has a category:
//   Verify (any counter role), Revoke (managers). A plan that asks for one opens Verify before
//   the sale when the customer has none current; a row waiting on one shows Verify first.
//   The actions take a context {customer, customer_name, refresh} instead of the form, and are
//   window.ffl.memberships: the Memberships page (page/memberships) sells and settles through
//   the same code. Loaded on every desk page (hooks app_include_js) for that reason.
(function () {
	const M = 'ffl_core.membership.';
	const READ_ROLES = ['Sales User', 'Sales Manager', 'Stock Manager', 'System Manager', 'Accounts User', 'Accounts Manager'];
	const esc = (s) => frappe.utils.escape_html(s == null ? '' : String(s));
	const date = (d) => (d ? frappe.datetime.str_to_user(d) : '');
	const THEME = { Pending: 'amber', Active: 'green', 'Past Due': 'amber', Suspended: 'red' };
	const badge = (status) => frappe.ui.badge.html({ label: __(status), theme: THEME[status] || 'gray' });
	const cardMop = () => window.ffl.switches.cardMop();
	const terminalLive = () => {
		const card = frappe.boot && frappe.boot.ffl_card_processor;
		return !!(Number(card && card.enabled) && window.ffl && window.ffl.chargeSalesInvoice);
	};
	// "per month" / "per year" / "per 36 months", and the term a commitment runs for.
	const perPeriod = (p) => (p.billing_period === 'Whole term' ? __('per {0} months', [p.term_months])
		: p.billing_period === 'Yearly' ? __('per year') : __('per month'));
	const termNote = (p) => (p.committed ? __('{0}-month term', [p.term_months]) : '');
	const midTerm = (m) => !!(m.committed && m.term_end && m.current_period_end && m.current_period_end < m.term_end);
	const call = (method, args) => frappe.call({ method: M + method, args, freeze: true }).then((r) => r && r.message);
	const V = 'ffl_core.verification.';
	const vcall = (method, args) => frappe.call({ method: V + method, args, freeze: true }).then((r) => r && r.message);

	function render(frm) {
		const field = frm.fields_dict.customer_agreements_html;
		const $anchor = field && field.$wrapper;
		if (!$anchor) return;
		$anchor.siblings('.ffl-memberships').remove();
		renderVerifications(frm);
		if (frm.is_new() || !frappe.user.has_role(READ_ROLES)) return;
		const customer = frm.doc.name;
		frappe.call({ method: M + 'get_memberships', args: { customer } }).then((r) => {
			const out = (r && r.message) || {};
			if (frm.doc.name !== customer || (!(out.plans || []).length && !(out.memberships || []).length
				&& !(out.shared || []).length)) return;
			const $block = $(`<div class="ffl-memberships" style="margin-top:12px">
				<div class="text-muted small" style="margin-bottom:4px">${esc(__('Memberships'))}</div>
				<div class="ffl-membership-rows" style="margin-bottom:12px"></div>
				${(out.plans || []).length ? `<button class="btn btn-xs btn-default" data-act="sell">${esc(__('Sell membership'))}</button>` : ''}
			</div>`);
			(out.memberships || []).forEach((m) => $block.find('.ffl-membership-rows').append(rowHtml(m, out) + membersHtml(m)));
			(out.shared || []).forEach((m) => $block.find('.ffl-membership-rows').append(sharedHtml(m)));
			$anchor.siblings('.ffl-memberships').remove();
			$anchor.after($block);
			const ctx = { customer, customer_name: frm.doc.customer_name, refresh: () => render(frm) };
			$block.on('click', '[data-act]', (e) => {
				const $b = $(e.currentTarget);
				const m = (out.memberships || []).find((x) => x.name === $b.attr('data-name'));
				act($b.attr('data-act'), ctx, m, out, $b.attr('data-member'));
			});
		}, () => { /* nothing to show */ });
	}

	// Its own form section (setup/agreements.py), hidden until the store has a category.
	function renderVerifications(frm) {
		const field = frm.fields_dict.customer_verifications_html;
		const $w = field && field.$wrapper;
		if (!$w) return;
		$w.off('click').empty();
		frm.toggle_display('section_customer_verifications', false);
		if (frm.is_new() || !frappe.user.has_role(READ_ROLES)) return;
		const customer = frm.doc.name;
		frappe.call({ method: V + 'get_verifications', args: { customer } }).then((r) => {
			const out = (r && r.message) || {};
			if (frm.doc.name !== customer || !(out.categories || []).length) return;
			frm.toggle_display('section_customer_verifications', true);
			const ctx = { customer, customer_name: frm.doc.customer_name, refresh: () => render(frm) };
			const rows = (out.rows || []).map((v) => {
				const state = frappe.ui.badge.html(v.revoked ? { label: __('Revoked') }
					: v.valid ? { label: __('Until {0}', [date(v.valid_until)]), theme: 'green' }
						: { label: __('Expired {0}', [date(v.valid_until)]) });
				const text = (parts) => parts.filter(Boolean).map(esc).join(', ');
				const detail = text([__(v.method), date(v.verified_on), v.verified_by_name || v.verified_by])
					+ (v.revoked ? `<div>${text([date(v.revoked_on), v.revoked_by_name, v.revoke_reason])}</div>` : '');
				const file = v.attachment ? ` <a href="${encodeURI(v.attachment)}" target="_blank" rel="noopener">${esc(__('File'))}</a>` : '';
				const revoke = out.can_revoke && !v.revoked ? `<button class="btn btn-xs btn-default" data-revoke="${esc(v.name)}">${esc(__('Revoke'))}</button>` : '';
				return `<tr><td>${esc(v.category)} ${state}</td><td class="text-muted">${detail}${file}</td><td class="text-right">${revoke}</td></tr>`;
			}).join('');
			$w.html(`${rows ? `<table class="table table-sm"><tbody>${rows}</tbody></table>` : ''}
				<button class="btn btn-xs btn-default" data-verify="1">${esc(__('Verify'))}</button>`);
			$w.on('click', '[data-verify]', () => verify(ctx, (out.categories || []).map((c) => c.name)).then(ctx.refresh));
			$w.on('click', '[data-revoke]', (e) => {
				const v = (out.rows || []).find((x) => x.name === $(e.currentTarget).attr('data-revoke'));
				if (v) revoke(ctx, v);
			});
		}, () => { /* nothing to show */ });
	}

	// Resolves true once a verification is saved for one of *categories*, false when closed.
	function verify(ctx, categories) {
		return new Promise((resolve) => {
			let saved = false;
			const d = new frappe.ui.Dialog({
				title: __('Verify {0}', [esc(ctx.customer_name || ctx.customer)]),
				fields: [
					{ fieldtype: 'Select', fieldname: 'category', label: __('Category'), reqd: 1, options: categories, default: categories[0] },
					{ fieldtype: 'Select', fieldname: 'method', label: __('Method'), reqd: 1, default: 'In person',
						options: [{ value: 'In person', label: __('In person') }, { value: 'Document', label: __('Document') }, { value: 'Other', label: __('Other') }] },
					{ fieldtype: 'Attach', fieldname: 'attachment', label: __('Attachment') },
				],
				primary_action_label: __('Verify'),
				primary_action: async (v) => {
					try {
						await vcall('verify_customer', { customer: ctx.customer, category: v.category, method: v.method, attachment: v.attachment || '' });
						saved = true;
						d.hide();
					} catch (e) { /* the server message already showed; the dialog stays open */ }
				},
			});
			d.onhide = () => resolve(saved);
			d.show();
		});
	}

	// True when *categories* is empty or the customer has one of them current; else Verify first.
	async function ensureVerified(ctx, categories) {
		if (!(categories || []).length) return true;
		const out = await vcall('get_verifications', { customer: ctx.customer });
		if ((out.rows || []).some((v) => v.valid && categories.includes(v.category))) return true;
		return verify(ctx, categories);
	}

	function revoke(ctx, v) {
		const d = new frappe.ui.Dialog({
			title: __('Revoke {0} verification', [esc(v.category)]),
			fields: [{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Reason'), reqd: 1 }],
			primary_action_label: __('Revoke'),
			primary_action: async (values) => {
				d.hide();
				try { await vcall('revoke_verification', { verification: v.name, reason: values.reason }); } catch (e) { /* shown */ }
				ctx.refresh();
			},
		});
		d.show();
	}

	// One line of the panel: what, details, buttons; it wraps on a narrow screen.
	const line = (what, detail, buttons, cls) => `<div class="${cls || ''}" style="display:flex;flex-wrap:wrap;gap:4px 16px;padding:8px 0;border-top:1px solid var(--border-color)">
		<div style="flex:0 1 160px">${what}</div><div style="flex:1 1 240px">${detail}</div><div>${buttons || ''}</div></div>`;

	function rowHtml(m, out) {
		const btn = (act, label) => ` <button class="btn btn-xs btn-default" data-act="${act}" data-name="${esc(m.name)}">${esc(label)}</button>`;
		const needsVerify = (m.needs_verification || []).length > 0;
		let detail = '';
		let buttons = '';
		if (m.status === 'Pending') {
			const needsTerms = m.terms_template && !['signed', 'expiring'].includes(m.terms_state);
			detail = m.unpaid_invoice ? __('Invoice {0}: {1} to pay', [esc(m.unpaid_invoice), format_currency(m.outstanding)])
				: needsTerms ? __('Waiting for {0} to be signed', [esc(m.terms_template)]) : __('Not paid yet');
			buttons = (needsVerify ? btn('verify', __('Verify')) : needsTerms ? btn('terms', __('Get terms signed')) : btn('collect', __('Collect payment')))
				+ btn('drop', __('Drop'));
		} else {
			const period = m.current_period_start ? __('{0} to {1}', [date(m.current_period_start), date(m.current_period_end)]) : '';
			const renew = m.cancel_at_period_end ? __('Ends {0}', [date(m.current_period_end)])
				: m.cancel_at_term_end && m.term_end ? __('Ends {0}', [date(m.term_end)])
				: m.next_charge_date ? __('Next charge {0}', [date(m.next_charge_date)]) + (m.card_summary ? `, ${esc(m.card_summary)}` : '')
					: m.auto_renew ? '' : __('Auto-renew off');
			const owed = m.unpaid_invoice ? __('Invoice {0}: {1} to pay', [esc(m.unpaid_invoice), format_currency(m.outstanding)]) : '';
			const grace = m.status === 'Past Due' && m.grace_until ? __('Grace until {0}', [date(m.grace_until)]) : '';
			const term = midTerm(m) && !m.cancel_at_term_end ? __('Term to {0}', [date(m.term_end)]) : '';
			// The counter chose another term than the plan's when selling it.
			const ownTerm = m.term_months !== m.plan_term_months
				? (m.term_months ? __('{0}-month term', [m.term_months]) : __('No term')) : '';
			const card = m.needs_card ? `<span style="color:var(--orange-600)">${esc(__('No saved card'))}</span>` : '';
			detail = [period, ownTerm, term, renew, grace, card, owed].filter(Boolean).map((t) => `<div>${t}</div>`).join('');
			if (m.overdue && !m.cancel_at_period_end && needsVerify) {
				buttons += btn('verify', __('Verify'));
			} else if (m.overdue && !m.cancel_at_period_end) {
				if (out.can_cancel && (m.can_retry || m.charge_waiting)) buttons += btn('retry', m.charge_waiting ? __('Look up card charge') : __('Retry card'));
				if (!m.charge_waiting) buttons += btn('pay', __('Take payment'));
			}
			if (['Active', 'Past Due', 'Suspended'].includes(m.status)) {
				if (!m.cancel_at_period_end && !m.cancel_at_term_end && !(m.auto_renew && midTerm(m))) {
					buttons += m.auto_renew ? btn('renew-off', __('Turn auto-renew off')) : btn('renew-on', __('Turn auto-renew on'));
				}
				if ((out.cards || []).length) buttons += btn('card', m.needs_card ? __('Save card') : __('Change card'));
				if (out.can_cancel) buttons += btn('cancel', __('Cancel'));
			}
		}
		return line(`${esc(m.plan)} ${badge(m.status)}`, detail, buttons);
	}

	// Members of a family or group membership, under its row: each linked, with Remove, then Add member.
	function membersHtml(m) {
		if (!(m.max_members > 1) || !['Pending', 'Active', 'Past Due', 'Suspended'].includes(m.status)) return '';
		const people = (m.members || []).map((p) => `<span style="display:inline-block;margin:0 12px 4px 0">`
			+ `<a href="/app/customer/${encodeURIComponent(p.customer)}">${esc(p.customer_name)}</a>`
			+ `${p.relationship ? ` <span class="text-muted">(${esc(__(p.relationship))})</span>` : ''}`
			+ ` <button class="btn btn-xs btn-default" data-act="remove-member" data-name="${esc(m.name)}" data-member="${esc(p.customer)}"`
			+ ` aria-label="${esc(__('Remove {0}', [p.customer_name]))}">${esc(__('Remove'))}</button></span>`).join('');
		const add = m.can_add_member ? `<button class="btn btn-xs btn-default" data-act="add-member" data-name="${esc(m.name)}">${esc(__('Add member'))}</button>` : '';
		return line(esc(__('{0} of {1} people', [m.people, m.max_members])), people + add, '', 'ffl-membership-members');
	}

	function sharedHtml(m) {
		const link = `<a href="/app/customer/${encodeURIComponent(m.holder)}">${esc(m.holder_name)}</a>`;
		const until = m.current_period_end ? ` ${esc(__('to {0}', [date(m.current_period_end)]))}` : '';
		return line(`${esc(m.plan)} ${badge(m.status)}`, __('Member via {0}', [link]) + until);
	}

	// what: sell | verify | terms | collect | pay | retry | renew-off | renew-on | card | cancel | drop | add-member | remove-member.
	// m: the membership ({name, current_period_end, saved_card, terms_template}); out: {plans, cards, family}.
	// member: the customer to remove (remove-member).
	async function act(what, ctx, m, out, member) {
		const refresh = ctx.refresh;
		out = out || {};
		try {
			if (what === 'sell') return sell(ctx, out.plans);
			if (what === 'verify') { await verify(ctx, m.needs_verification || []); return refresh(); }
			if (what === 'terms') return askTerms(ctx, m);
			if (what === 'collect') return collect(ctx, m);
			if (what === 'pay') return collect(ctx, m, 'invoice_renewal');
			if (what === 'retry') {
				const r = await call('retry_renewal', { membership: m.name });
				frappe.msgprint({ message: esc(r.message || ''), indicator: r.outcome === 'renewed' ? 'green' : 'orange', title: __('Renewal') });
				return refresh();
			}
			if (what === 'renew-off' || what === 'renew-on') {
				await call('set_auto_renew', { membership: m.name, enabled: what === 'renew-on' ? 1 : 0 });
				return refresh();
			}
			if (what === 'card') return changeCard(ctx, out, m);
			if (what === 'cancel') return cancel(ctx, m);
			if (what === 'drop') return drop(ctx, m);
			if (what === 'add-member') return addMember(ctx, m, out.family, out.relationships);
			if (what === 'remove-member') {
				const p = (m.members || []).find((x) => x.customer === member);
				frappe.confirm(__('Remove {0} from {1}?', [esc(p ? p.customer_name : member), esc(m.plan)]), async () => {
					try { await call('remove_member', { membership: m.name, customer: member }); } catch (e) { /* shown */ }
					refresh();
				});
				return;
			}
		} catch (e) { refresh(); /* the server message already showed */ }
	}

	// One fee of a plan, as the plan card and the sell dialog show it: "+ $100.00 Registration fee, at sign-up".
	function feeText(f, plan) {
		const when = f.charge === 'Sign-up only' ? __('at sign-up')
			: f.charge === 'Every term' ? (plan.term_months ? __('per {0}-month term', [plan.term_months]) : __('per year'))
				: __(plan.billing_period === 'Yearly' ? 'per year' : 'per month');
		return `+ ${format_currency(f.amount)} ${f.label}, ${when}`;
	}

	// No ctx.customer (the Memberships page): the dialog asks for the customer too.
	function sell(ctx, plans) {
		plans = plans || [];
		// The list names each plan and its price; the picked plan's fees and who may hold it show under it.
		const label = (p) => [p.name, `${format_currency(p.price)} ${perPeriod(p)}`, termNote(p)].filter(Boolean).join(', ');
		const byName = {};
		plans.forEach((p) => { byName[p.name] = p; });
		const feesHtml = (p) => {
			const lines = ((p && p.fees) || []).map((f) => feeText(f, p));
			if (p && (p.eligibility || []).length) lines.push(p.eligibility.join(' / '));
			return lines.length ? `<div class="text-muted" style="margin-bottom:12px">${lines.map((t) => `<div>${esc(t)}</div>`).join('')}</div>` : '';
		};
		const RENEW_NOTE = __('Saves the card for renewals. Untick to take cash or another payment.');
		// A term longer than one billing period commits the member: auto-renew is then required.
		const syncRenew = () => {
			const p = byName[d.get_value('plan')];
			if (!p) return;
			const months = p.billing_period === 'Yearly' ? 12 : p.billing_period === 'Whole term' ? (p.term_months || 1) : 1;
			const committed = (Number(d.get_value('term_months')) || 0) > months;
			d.set_value('auto_renew', p.auto_renew_default || committed ? 1 : 0);
			d.set_df_property('auto_renew', 'read_only', committed ? 1 : 0);
			d.set_df_property('auto_renew', 'description', committed ? '' : RENEW_NOTE);
		};
		const d = new frappe.ui.Dialog({
			title: __('Sell membership'),
			fields: [
				...(ctx.customer ? [] : [{ fieldtype: 'Link', fieldname: 'customer', label: __('Customer'), options: 'Customer', reqd: 1 }]),
				{ fieldtype: 'Select', fieldname: 'plan', label: __('Plan'), reqd: 1, default: plans.length ? plans[0].name : undefined,
					options: plans.map((p) => ({ value: p.name, label: label(p) })),
					onchange: () => {
						const p = byName[d.get_value('plan')];
						d.fields_dict.fees.$wrapper.html(feesHtml(p));
						if (!p) return;
						d.set_value('term_months', p.term_months || null);
						d.set_df_property('term_months', 'hidden', p.billing_period === 'Whole term' ? 1 : 0);
						syncRenew();
					} },
				{ fieldtype: 'HTML', fieldname: 'fees', options: feesHtml(plans[0]) },
				{ fieldtype: 'Int', fieldname: 'term_months', label: __('Term (months)'), default: plans.length && plans[0].term_months ? plans[0].term_months : null,
					hidden: plans.length && plans[0].billing_period === 'Whole term' ? 1 : 0, onchange: () => syncRenew() },
				{ fieldtype: 'Check', fieldname: 'auto_renew', label: __('Auto-renew'),
					default: plans.length && (plans[0].auto_renew_default || plans[0].committed) ? 1 : 0,
					read_only: plans.length && plans[0].committed ? 1 : 0,
					description: plans.length && plans[0].committed ? '' : RENEW_NOTE },
			],
			primary_action_label: __('Continue'),
			primary_action: async (v) => {
				const p = byName[v.plan];
				d.hide();
				let c = ctx;
				try {
					if (!ctx.customer) {
						const r = await frappe.db.get_value('Customer', v.customer, 'customer_name');
						c = Object.assign({}, ctx, { customer: v.customer, customer_name: r.message.customer_name });
					}
					if (!(await ensureVerified(c, p.eligibility))) return c.refresh();
					const m = await call('start_membership', { customer: c.customer, plan: p.name, auto_renew: v.auto_renew ? 1 : 0,
						term_months: p.billing_period === 'Whole term' ? '' : (v.term_months || 0) });
					if (m.terms_template && !['signed', 'expiring'].includes(m.terms_state)) return askTerms(c, m);
					return collect(c, m);
				} catch (e) { c.refresh(); }
			},
		});
		d.show();
	}

	function askTerms(ctx, m) {
		if (!(window.ffl && window.ffl.agreements)) return;
		ctx.refresh();
		window.ffl.agreements.request(ctx.customer, m.terms_template, {
			customer_name: ctx.customer_name, reference_doctype: 'Membership', reference_name: m.name,
			done: ctx.refresh,
		});
		frappe.show_alert({ message: __('Once {0} is signed, click Collect payment.', [esc(m.terms_template)]), indicator: 'blue' }, 8);
	}

	async function collect(ctx, m, method) {
		const inv = await call(method || 'invoice_membership', { membership: m.name });
		const si = inv.sales_invoice;
		const owed = flt(inv.outstanding);
		if (owed <= 0.005) return ctx.refresh();
		if (inv.auto_renew) return chargeAndSave(ctx, m, si, owed);
		return tender(ctx, si, owed, inv.can_save_card);
	}

	// canSave: the membership renews by card, so a card charged here can be kept for the renewals.
	async function tender(ctx, si, owed, canSave) {
		const tr = window.ffl && window.ffl.tenderReference;
		const cof = window.ffl && window.ffl.cardOnFile;
		const offer = canSave && terminalLive() && cof ? await cof.offer(ctx.customer) : null;
		const d = new frappe.ui.Dialog({
			title: __('Membership payment {0}', [si]),
			fields: [
				{ fieldtype: 'HTML', fieldname: 'note', options: `<p>${__('Amount due: <b>{0}</b>', [format_currency(owed)])}</p>` },
				{ fieldtype: 'Select', fieldname: 'mode', label: __('Payment Method'), reqd: 1,
					options: ['Cash', cardMop(), 'Zelle', 'ACH', 'Check/Money Order'].join('\n'), default: terminalLive() ? cardMop() : 'Cash' },
				...(tr && tr.fields ? tr.fields({ terminal: true }) : []),
				...(offer ? [{ ...cof.field(), label: __('Save this card for renewals'), default: 1,
					depends_on: `eval:doc.mode==${JSON.stringify(cardMop())} && !doc.charged_outside` }] : []),
			],
			primary_action_label: __('Take payment'),
			primary_action: async (v) => {
				d.hide();
				try {
					// Card on the live terminal: the server books the Payment Entry on approval. Anything
					// else (cash, Zelle, a card already taken elsewhere) is the counter's Record Payment.
					if (v.mode === cardMop() && terminalLive() && !v.charged_outside) {
						const save = offer && v.save_card;
						if (save && !(await cof.ensureSigned(ctx.customer, offer, ctx.customer_name))) return ctx.refresh();
						await window.ffl.chargeSalesInvoice(si, owed, save ? { saveCard: 1 } : undefined);
					} else {
						await frappe.call({ method: 'ffl_core.api.manual_order.record_payment', freeze: true,
							args: { sales_invoice: si, mode_of_payment: v.mode, amount: owed, transaction_number: v.transaction_number || '' } });
					}
				} catch (e) { /* the server message already showed */ }
				ctx.refresh();
			},
		});
		if (tr && tr.wire) tr.wire(d);
		d.show();
	}

	async function chargeAndSave(ctx, m, si, owed) {
		const cof = window.ffl && window.ffl.cardOnFile;
		const offer = terminalLive() && cof ? await cof.offer(ctx.customer) : null;
		if (!offer && m.committed) {
			// A commitment cannot drop auto-renew: take this payment; the next charge shows under
			// Needs attention until a card is saved or it is paid at the counter.
			frappe.confirm(__('The terminal cannot save a card right now. Take {0} without saving it?', [format_currency(owed)]),
				() => tender(ctx, si, owed), ctx.refresh);
			return;
		}
		if (!offer) {
			// The Pending row has no auto-renew switch: offer to drop auto-renew here and take payment.
			frappe.confirm(__('The terminal cannot save a card right now. Take {0} with auto-renew off?', [format_currency(owed)]),
				async () => {
					try {
						await call('set_auto_renew', { membership: m.name, enabled: 0 });
						await collect(ctx, m);
					} catch (e) { ctx.refresh(); }
				}, ctx.refresh);
			return;
		}
		if (!(await cof.ensureSigned(ctx.customer, offer, ctx.customer_name))) return ctx.refresh();
		await window.ffl.chargeSalesInvoice(si, owed, { saveCard: 1 });
		ctx.refresh();
	}

	function changeCard(ctx, out, m) {
		const cards = out.cards || [];
		const d = new frappe.ui.Dialog({
			title: __('Card for renewals'),
			fields: [{ fieldtype: 'Select', fieldname: 'card', label: __('Saved card'), reqd: 1,
				options: cards.map((c) => ({ value: c.name, label: c.card_summary || c.name })), default: m.saved_card || cards[0].name }],
			primary_action_label: __('Save'),
			primary_action: async (v) => {
				d.hide();
				try { await call('change_card', { membership: m.name, saved_card: v.card }); } catch (e) { /* shown */ }
				ctx.refresh();
			},
		});
		d.show();
	}

	function cancel(ctx, m) {
		// A commitment mid-term: ends at the term end by default; ending sooner is the manager's call.
		const committed = midTerm(m) && m.status !== 'Suspended';
		// The paid period is over (a renewal not paid): there is none left to run to.
		const over = m.current_period_end < frappe.datetime.get_today();
		const whenOptions = [
			{ value: 'term_end', label: __('At the term end ({0})', [date(m.term_end)]) },
			...(over ? [] : [{ value: 'period_end', label: __('At the end of the paid period ({0})', [date(m.current_period_end)]) }]),
			{ value: 'now', label: __('Today') },
		];
		const endsToday = committed ? "eval:doc.when=='now'" : 'eval:doc.end_now';
		const d = new frappe.ui.Dialog({
			title: __('Cancel {0} membership: {1}', [esc(m.plan), esc(ctx.customer_name || ctx.customer)]),
			fields: [
				{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Reason'), reqd: 1 },
				...(committed ? [{ fieldtype: 'Select', fieldname: 'when', label: __('Ends'), reqd: 1, options: whenOptions, default: 'term_end' }]
					: over ? [] : [{ fieldtype: 'Check', fieldname: 'end_now', label: __('End it today'),
						description: __('Unticked: it runs to {0} and is not renewed.', [date(m.current_period_end)]) }]),
				// Ending today: the refund is decided now (0 = none); a credit note dated today holds it.
				...(m.can_refund ? [{ fieldtype: 'Currency', fieldname: 'refund_amount', label: __('Refund'),
					...(over && !committed ? { reqd: 1 } : { depends_on: endsToday, mandatory_depends_on: endsToday }) }] : []),
			],
			primary_action_label: __('Cancel membership'),
			primary_action: async (v) => {
				d.hide();
				const args = committed ? { when: v.when } : { end_now: over || v.end_now ? 1 : 0 };
				if (args.when === 'now' || args.end_now) args.refund_amount = v.refund_amount || 0;
				try { await call('cancel_membership', Object.assign({ membership: m.name, reason: v.reason }, args)); } catch (e) { /* shown */ }
				ctx.refresh();
			},
		});
		d.show();
	}

	// The holder's family (Family Of) first, one click each; anyone else by a licence scan or a
	// customer search. A scan finds the customer (the gunsmith work order's Scan ID lookup) or,
	// with no match, opens New Customer filled from it.
	const SCAN_QUIET_MS = 1200;
	function addMember(ctx, m, family, relationships) {
		const taken = new Set((m.members || []).map((p) => p.customer));
		const quick = (family || []).filter((f) => !taken.has(f.name));
		const d = new frappe.ui.Dialog({
			title: __('Add member to {0}', [esc(m.plan)]),
			fields: [
				...(quick.length ? [{ fieldtype: 'HTML', fieldname: 'family', options: `<div style="margin-bottom:8px">${quick.map((f) =>
					`<button class="btn btn-xs btn-default" style="margin:0 4px 4px 0" data-customer="${esc(f.name)}" data-relationship="${esc(f.relationship || '')}">${esc(f.customer_name)}${f.relationship ? ` (${esc(__(f.relationship))})` : ''}</button>`).join('')}</div>` }] : []),
				{ fieldtype: 'Small Text', fieldname: 'scan', label: __('Scan ID') },
				{ fieldtype: 'Link', fieldname: 'customer', label: __('Customer'), options: 'Customer', reqd: 1,
					get_query: () => ({ filters: { customer_type: 'Individual', disabled: 0 } }) },
				{ fieldtype: 'Select', fieldname: 'relationship', label: __('Relationship'),
					options: [''].concat(relationships || []).map((r) => ({ value: r, label: r ? __(r) : '' })) },
			],
			primary_action_label: __('Add member'),
			primary_action: (v) => add(v.customer, v.relationship),
		});
		const add = async (customer, relationship) => {
			d.hide();
			try { await call('add_member', { membership: m.name, customer, relationship: relationship || '' }); } catch (e) { /* shown */ }
			ctx.refresh();
		};
		d.$wrapper.on('click', 'button[data-customer]', (e) => {
			const $b = $(e.currentTarget);
			add($b.attr('data-customer'), $b.attr('data-relationship'));
		});
		const scan = d.fields_dict.scan;
		let timer;
		scan.$input.on('input', () => {
			clearTimeout(timer);
			timer = setTimeout(() => takeScan(d, scan.$input.val()), SCAN_QUIET_MS);
		});
		d.show();
		setTimeout(() => scan.$input.focus(), 150);
	}

	async function takeScan(d, raw) {
		d.set_value('scan', '');
		const p = window.ffl && ffl.aamva && ffl.aamva.parse(raw, { ids: true });
		if (!p || !p.first || !p.last) {
			frappe.show_alert({ indicator: 'red', message: __('No license could be read. Scan it again.') });
			return;
		}
		const idsStored = !!frappe.boot.ffl_store_customer_id_numbers;
		const r = await frappe.call({ method: 'ffl_core.customer_flags.find_customers_by_scan',
			args: { first: p.first, last: p.last, id_number: idsStored ? p.idNumber : '' } });
		const rows = (r && r.message) || [];
		if (rows.length === 1 && rows[0].by_id) return d.set_value('customer', rows[0].name);
		if (!rows.length) {
			if (ffl.customerQuickEntry && ffl.customerQuickEntry.newFromScan) {
				const name = await ffl.customerQuickEntry.newFromScan(raw);
				if (name) d.set_value('customer', name);
			}
			return;
		}
		// A name match is only a guess: the clerk picks.
		const pick = new frappe.ui.Dialog({
			title: __('Who is this?'),
			fields: [{ fieldtype: 'Select', fieldname: 'customer', label: __('Customer'), reqd: 1,
				options: rows.map((x) => ({ value: x.name, label: x.customer_name + (x.address ? ', ' + x.address : '') })) }],
			primary_action_label: __('Use'),
			primary_action: (v) => { pick.hide(); d.set_value('customer', v.customer); },
		});
		pick.show();
	}

	function drop(ctx, m) {
		const d = new frappe.ui.Dialog({
			title: __('Drop {0} membership: {1}', [esc(m.plan), esc(ctx.customer_name || ctx.customer)]),
			fields: [{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Reason'), reqd: 1,
				description: __('Its unpaid invoice is cancelled.') }],
			primary_action_label: __('Drop'),
			primary_action: async (v) => {
				d.hide();
				try { await call('discard_membership', { membership: m.name, reason: v.reason }); } catch (e) { /* shown */ }
				ctx.refresh();
			},
		});
		d.show();
	}

	window.ffl = window.ffl || {};
	window.ffl.memberships = { act, feeText, perPeriod, termNote, badge };
	frappe.ui.form.on('Customer', { refresh: render });
})();
