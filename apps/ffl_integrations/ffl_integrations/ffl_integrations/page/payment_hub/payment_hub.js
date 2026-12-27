// Payments hub — Settings entry for every card processor (one card per
// registry entry). Processor-agnostic: everything renders from
// payments.hub.overview(); credentials stay in each processor's own Single
// (card links to it), so the next processor shows up here with ZERO page
// changes — the registry lives in ffl_integrations/payments/hub.py.

frappe.pages['payment-hub'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __('Payments'),
		single_column: true,
	});
	new PaymentHubApp(page);
};

class PaymentHubApp {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.$body = $(`
			<div class="pay-hub">
				<style>
					.pay-hub { max-width: 640px; padding: 4px 16px 60px; }
					.pay-hub .hub-card { border: 1px solid var(--border-color); border-radius: var(--border-radius-md);
						padding: 12px 16px; margin-bottom: 16px; }
					.pay-hub .head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
					.pay-hub .hname { font-size: 14px; font-weight: 600; color: var(--heading-color); }
					.pay-hub .hub-switch { display: inline-flex; align-items: center; gap: 6px; margin: 0 0 8px; }
					.pay-hub .meta { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; }
					.pay-hub .meta > :nth-child(odd) { color: var(--text-muted); }
					.pay-hub .foot { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; }
				</style>
				<div class="cards"></div>
			</div>`);
		this.$body.appendTo(this.page.main);
		this.refresh();
	}

	refresh() {
		frappe.call({ method: 'ffl_integrations.payments.hub.overview' }).then((r) => {
			this.data = r.message || { processors: [], can_write: false };
			this.render();
		});
	}

	render() {
		const $cards = this.$body.find('.cards').empty();
		this.data.processors.forEach((row) => this.renderCard($cards, row));
		if (this.data.card_on_file) this.renderCardOnFile($cards, this.data.card_on_file);
	}

	card($cards, title, badge, field, label) {
		const esc = frappe.utils.escape_html;
		const $card = $(`<div class="hub-card">
			<div class="head"><span class="hname">${esc(title)}</span>${badge ? frappe.ui.badge.html(badge) : ''}</div>
			<label class="hub-switch"><input type="checkbox" ${field.enabled ? 'checked' : ''} ${field.can_write ? '' : 'disabled'}> ${esc(label)}</label>
		</div>`).appendTo($cards);
		return [$card, $card.find('input')];
	}

	renderCard($cards, row) {
		const esc = frappe.utils.escape_html;
		// On without its key is its own state: painted ready, the store finds out at the counter.
		const [$card, $cb] = this.card($cards, row.label, !row.enabled ? null : row.ready
			? { label: __('Ready'), theme: 'green' } : { label: __('Credentials missing'), theme: 'red' }, row, __('Enabled'));
		if (!this.data.processors.some((p) => p.enabled)) $card.append(`<p>${__('The POS records card payments but does not charge the card.')}</p>`);
		$cb.on('change', () => {
			const value = $cb.prop('checked') ? 1 : 0;
			const undo = () => $cb.prop('checked', !!row.enabled).prop('disabled', !row.can_write);
			$cb.prop('disabled', true);
			// frappe.call does not return a standard Promise (no .catch/.finally) —
			// success and failure go through the callback/error options. The most common reason enabling fails is missing credentials
			// (the server runs a real doc.save(), so the settings form's required-field rules apply unchanged).
			const save = () => frappe.call({
				method: 'ffl_integrations.payments.hub.toggle',
				args: { processor: row.code, value },
				callback: () => this.refresh(),
				error: undo,
			});
			if (value) save();
			else frappe.confirm(__('Turn off {0}? The register stops charging cards.', [esc(row.label)]), save, undo);
		});

		$card.append(`<div class="meta">${(row.health || []).map((h) => `<span>${esc(__(h.label))}</span><span>${this.when(h.at)}</span>`).join('')}
			<span>${__('Mode of Payment')}</span><span>${esc(row.mode_of_payment)}</span></div>`);

		// ---- action buttons
		const $foot = $('<div class="foot"></div>').appendTo($card);
		$('<button class="btn btn-default btn-sm"></button>').text(__('Test Connection'))
			.on('click', (e) => this.testConnection(row, $(e.currentTarget))).appendTo($foot);
		$('<button class="btn btn-default btn-sm"></button>').text(__('Credentials'))
			.on('click', () => frappe.set_route('Form', row.settings_doctype)).appendTo($foot);
	}

	// Card on file (payments/saved_cards.py): "Save this card" at the terminal, after the
	// customer signs the authorization picked here. Saved through the Single's own rules.
	renderCardOnFile($cards, cof) {
		const supported = this.data.processors.some((p) => p.enabled && p.ready && p.supports_card_on_file);
		const [$card, $cb] = this.card($cards, __('Card on file'), cof.enabled && !supported
			? { label: __('The active processor cannot save cards'), theme: 'amber' } : null, cof, __('Offer "Save this card"'));
		const $form = $('<div></div>').appendTo($card);
		const control = frappe.ui.form.make_control({
			parent: $form, render_input: true,
			df: { fieldtype: 'Link', fieldname: 'card_on_file_template', options: 'Agreement Template',
				label: __('Authorization the customer signs first'),
				get_query: () => ({ filters: { active: 1, scope: 'Per customer' } }) },
		});
		control.set_value(cof.template || '');
		control.$input.prop('disabled', !cof.can_write);
		const $foot = $('<div class="foot"></div>').appendTo($card);
		$('<button class="btn btn-default btn-sm"></button>').text(__('Save'))
			.prop('disabled', !cof.can_write).appendTo($foot)
			.on('click', () => frappe.call({
				method: 'ffl_integrations.payments.hub.save_card_on_file',
				args: { enabled: $cb.prop('checked') ? 1 : 0, template: control.get_value() || '' },
				callback: () => { frappe.show_alert({ message: __('Saved'), indicator: 'green' }); this.refresh(); },
			}));
	}

	when(value) {
		// An unset Datetime on a Single can come back as 0001-01-01: that is "never" too.
		return value && !String(value).startsWith('0001-') ? frappe.datetime.comment_when(value) : `<span>${__('never')}</span>`;
	}

	testConnection(row, $btn) {
		$btn.prop('disabled', true).text(__('Testing…'));
		frappe.call({
			method: 'ffl_integrations.payments.hub.test_connection',
			args: { processor: row.code },
			// Not a standard Promise: resetting the button has to use the always option; .finally throws a TypeError.
			always: () => $btn.prop('disabled', false).text(__('Test Connection')),
			callback: (r) => {
				ffl.showConnectionChecks(row.label, (r.message || {}).checks || []);
			},
		});
	}
}
