// Memberships panel on the Customer form (rules: ffl_core/membership.py).
//   Lists the customer's memberships (plan, status, period, next charge, renewal card) under the
//   Agreements section and sells a new one: pick the plan → the plan's terms signed for that
//   membership (the existing agreement flow, Per document) → the server builds and submits the
//   Sales Invoice → payment the counter's usual way. With auto-renew on the card is charged on the
//   terminal and saved for recurring charges (card-on-file gates apply); untick auto-renew to take
//   any other tender. The membership turns Active once its invoice is paid (server side).
//   An overdue renewal (Past Due / Suspended / not charged) offers Retry card (managers) and Take
//   payment (any tender on the renewal invoice); paid, it is Active again from the original due date.
//   Shown only once the store has an active plan or the customer has a membership.
//   The actions take a context {customer, customer_name, refresh} instead of the form, and are
//   window.ffl.memberships — the Memberships page (page/memberships) sells and settles through
//   the same code. Loaded on every desk page (hooks app_include_js) for that reason.
(function () {
	const M = 'ffl_core.membership.';
	const READ_ROLES = ['Sales User', 'Sales Manager', 'Stock Manager', 'System Manager', 'Accounts User', 'Accounts Manager'];
	const esc = (s) => frappe.utils.escape_html(s == null ? '' : String(s));
	const date = (d) => (d ? frappe.datetime.str_to_user(d) : '');
	const STATUS_COLOR = { Pending: 'orange', Active: 'green', 'Past Due': 'orange', Suspended: 'red', Cancelled: 'gray', Expired: 'gray' };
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

	function render(frm) {
		const field = frm.fields_dict.customer_agreements_html;
		const $anchor = field && field.$wrapper;
		if (!$anchor) return;
		$anchor.siblings('.ffl-memberships').remove();
		if (frm.is_new() || !frappe.user.has_role(READ_ROLES)) return;
		const customer = frm.doc.name;
		frappe.call({ method: M + 'get_memberships', args: { customer } }).then((r) => {
			const out = (r && r.message) || {};
			if (frm.doc.name !== customer || (!(out.plans || []).length && !(out.memberships || []).length)) return;
			const $block = $(`<div class="ffl-memberships" style="margin-top:12px">
				<div class="text-muted small" style="margin-bottom:4px">${esc(__('Memberships'))}</div>
				<table class="table table-sm"><tbody></tbody></table>
				${(out.plans || []).length ? `<button class="btn btn-xs btn-default" data-act="sell">${esc(__('Sell membership'))}</button>` : ''}
			</div>`);
			(out.memberships || []).forEach((m) => $block.find('tbody').append(rowHtml(m, out)));
			$anchor.siblings('.ffl-memberships').remove();
			$anchor.after($block);
			const ctx = { customer, customer_name: frm.doc.customer_name, refresh: () => render(frm) };
			$block.on('click', '[data-act]', (e) => {
				const $b = $(e.currentTarget);
				const m = (out.memberships || []).find((x) => x.name === $b.attr('data-name'));
				act($b.attr('data-act'), ctx, m, out);
			});
		}, () => { /* nothing to show */ });
	}

	function rowHtml(m, out) {
		const btn = (act, label) => `<button class="btn btn-xs btn-default" style="margin-left:4px" data-act="${act}" data-name="${esc(m.name)}">${esc(label)}</button>`;
		let detail = '';
		let buttons = '';
		if (m.status === 'Pending') {
			const needsTerms = m.terms_template && !['signed', 'expiring'].includes(m.terms_state);
			detail = m.unpaid_invoice ? __('Invoice {0}: {1} to pay', [esc(m.unpaid_invoice), format_currency(m.outstanding)])
				: needsTerms ? __('Waiting for {0} to be signed', [esc(m.terms_template)]) : __('Not paid yet');
			buttons = (needsTerms ? btn('terms', __('Get terms signed')) : btn('collect', __('Collect payment'))) + btn('drop', __('Drop'));
		} else {
			const period = m.current_period_start ? `${date(m.current_period_start)} – ${date(m.current_period_end)}` : '';
			const renew = m.cancel_at_period_end ? __('Ends {0}', [date(m.current_period_end)])
				: m.cancel_at_term_end && m.term_end ? __('Ends {0}', [date(m.term_end)])
				: m.next_charge_date ? __('Next charge {0}', [date(m.next_charge_date)]) + (m.card_summary ? ` · ${esc(m.card_summary)}` : '')
					: m.auto_renew ? '' : __('Auto-renew off');
			const owed = m.overdue && m.unpaid_invoice ? __('Invoice {0}: {1} to pay', [esc(m.unpaid_invoice), format_currency(m.outstanding)]) : '';
			const grace = m.status === 'Past Due' && m.grace_until ? __('Grace until {0}', [date(m.grace_until)]) : '';
			const term = midTerm(m) && !m.cancel_at_term_end ? __('Term to {0}', [date(m.term_end)]) : '';
			// The counter chose another term than the plan's when selling it.
			const ownTerm = m.term_months !== m.plan_term_months
				? (m.term_months ? __('{0}-month term', [m.term_months]) : __('No term')) : '';
			const card = m.needs_card ? `<span class="text-warning">${esc(__('No saved card'))}</span>` : '';
			detail = [period, ownTerm, term, renew, grace, card, owed].filter(Boolean).join(' · ');
			if (m.overdue && !m.cancel_at_period_end) {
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
		return `<tr>
			<td>${esc(m.plan)} <span class="indicator-pill ${STATUS_COLOR[m.status] || 'gray'}">${esc(__(m.status))}</span></td>
			<td class="text-muted">${detail}</td>
			<td class="text-right" style="white-space:nowrap">${buttons}</td></tr>`;
	}

	// what: sell | terms | collect | pay | retry | renew-off | renew-on | card | cancel | drop.
	// m: the membership ({name, current_period_end, saved_card, terms_template}); out: {plans, cards}.
	async function act(what, ctx, m, out) {
		const refresh = ctx.refresh;
		out = out || {};
		try {
			if (what === 'sell') return sell(ctx, out.plans);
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
		const fees = (p) => (p.fees || []).map((f) => ` ${feeText(f, p)}`).join('');
		const label = (p) => `${p.name} (${[`${format_currency(p.price)} ${perPeriod(p)}${fees(p)}`, termNote(p)].filter(Boolean).join(', ')})`;
		const byLabel = {};
		plans.forEach((p) => { byLabel[label(p)] = p; });
		const RENEW_NOTE = __('Charges the card on the terminal and saves it for the renewals. Untick to take cash or another tender.');
		// A term longer than one billing period commits the member: auto-renew is then required.
		const syncRenew = () => {
			const p = byLabel[d.get_value('plan')];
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
				{ fieldtype: 'Select', fieldname: 'plan', label: __('Plan'), reqd: 1, options: Object.keys(byLabel), default: Object.keys(byLabel)[0],
					onchange: () => {
						const p = byLabel[d.get_value('plan')];
						if (!p) return;
						d.set_value('term_months', p.term_months || null);
						d.set_df_property('term_months', 'hidden', p.billing_period === 'Whole term' ? 1 : 0);
						syncRenew();
					} },
				{ fieldtype: 'Int', fieldname: 'term_months', label: __('Term (months)'), default: plans.length && plans[0].term_months ? plans[0].term_months : null,
					hidden: plans.length && plans[0].billing_period === 'Whole term' ? 1 : 0, onchange: () => syncRenew() },
				{ fieldtype: 'Check', fieldname: 'auto_renew', label: __('Auto-renew'),
					default: plans.length && (plans[0].auto_renew_default || plans[0].committed) ? 1 : 0,
					read_only: plans.length && plans[0].committed ? 1 : 0,
					description: plans.length && plans[0].committed ? '' : RENEW_NOTE },
			],
			primary_action_label: __('Continue'),
			primary_action: async (v) => {
				const p = byLabel[v.plan];
				d.hide();
				let c = ctx;
				try {
					if (!ctx.customer) {
						const r = await frappe.db.get_value('Customer', v.customer, 'customer_name');
						c = Object.assign({}, ctx, { customer: v.customer, customer_name: r.message.customer_name });
					}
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
		return tender(ctx, si, owed);
	}

	function tender(ctx, si, owed) {
		const tr = window.ffl && window.ffl.tenderReference;
		const d = new frappe.ui.Dialog({
			title: __('Membership payment — {0}', [si]),
			fields: [
				{ fieldtype: 'HTML', fieldname: 'note', options: `<p>${__('Amount due: <b>{0}</b>', [format_currency(owed)])}</p>` },
				{ fieldtype: 'Select', fieldname: 'mode', label: __('Payment Method'), reqd: 1,
					options: ['Cash', cardMop(), 'Zelle', 'ACH', 'Check/Money Order'].join('\n'), default: terminalLive() ? cardMop() : 'Cash' },
				...(tr && tr.fields ? tr.fields({ terminal: true }) : []),
			],
			primary_action_label: __('Take payment'),
			primary_action: async (v) => {
				d.hide();
				try {
					// Card on the live terminal: the server books the Payment Entry on approval. Anything
					// else (cash, Zelle, a card already taken elsewhere) is the counter's Record Payment.
					if (v.mode === cardMop() && terminalLive() && !v.charged_outside) {
						await window.ffl.chargeSalesInvoice(si, owed);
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
			frappe.confirm(__('This store cannot save the card on the terminal right now. Take this payment without saving the card?'),
				() => tender(ctx, si, owed), ctx.refresh);
			return;
		}
		if (!offer) {
			// The Pending row has no auto-renew switch: offer to drop auto-renew here and take payment.
			frappe.confirm(__('This store cannot save the card on the terminal right now, so auto-renew cannot be set up. Take this payment without auto-renew?'),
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
		const whenOptions = [
			{ value: 'term_end', label: __('At the term end ({0})', [date(m.term_end)]) },
			{ value: 'period_end', label: __('At the end of the paid period ({0})', [date(m.current_period_end)]) },
			{ value: 'now', label: __('Today') },
		];
		const d = new frappe.ui.Dialog({
			title: __('Cancel membership {0}', [m.name]),
			fields: [
				{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Reason'), reqd: 1 },
				committed ? { fieldtype: 'Select', fieldname: 'when', label: __('Ends'), reqd: 1, options: whenOptions, default: 'term_end' }
					: { fieldtype: 'Check', fieldname: 'end_now', label: __('End it today'),
						description: __('Off: it runs to {0} and is not renewed. On: it ends today.', [date(m.current_period_end)]) },
				// Ending today: the refund is decided now (0 = none); a credit note dated today holds it.
				{ fieldtype: 'Currency', fieldname: 'refund_amount', label: __('Refund'),
					depends_on: committed ? "eval:doc.when=='now'" : 'eval:doc.end_now',
					mandatory_depends_on: committed ? "eval:doc.when=='now'" : 'eval:doc.end_now' },
			],
			primary_action_label: __('Cancel membership'),
			primary_action: async (v) => {
				d.hide();
				const args = committed ? { when: v.when } : { end_now: v.end_now ? 1 : 0 };
				if (args.when === 'now' || args.end_now) args.refund_amount = v.refund_amount || 0;
				try { await call('cancel_membership', Object.assign({ membership: m.name, reason: v.reason }, args)); } catch (e) { /* shown */ }
				ctx.refresh();
			},
		});
		d.show();
	}

	function drop(ctx, m) {
		const d = new frappe.ui.Dialog({
			title: __('Drop membership {0}', [m.name]),
			fields: [{ fieldtype: 'Small Text', fieldname: 'reason', label: __('Reason'), reqd: 1,
				description: __('Only for a membership nobody paid for: its unpaid invoice is cancelled.') }],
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
	window.ffl.memberships = { act, feeText, STATUS_COLOR };
	frappe.ui.form.on('Customer', { refresh: render });
})();
