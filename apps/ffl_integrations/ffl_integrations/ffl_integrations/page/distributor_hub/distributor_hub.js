// Distributors hub — Settings entry for every wholesale house (one card per
// Distributor row). Provider-agnostic: everything renders from hub.overview();
// account and shipping settings stay in each provider's own Single (card links
// to it), so a new house shows up here with ZERO page changes.

frappe.pages['distributor-hub'].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __('Distributors'),
		single_column: true,
	});
	new DistributorHubApp(page);
};

class DistributorHubApp {
	constructor(page) {
		this.page = page;
		this.data = null;
		this.$body = $(`
			<div class="dist-hub">
				<style>
					.dist-hub { max-width: 860px; margin: 0 auto; padding: 4px 16px 60px; }
					.dist-hub .hub-card { border: 1px solid var(--border-color); border-radius: var(--border-radius-md);
						padding: 16px; margin-bottom: 16px; }
					.dist-hub .head, .dist-hub .foot { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
					.dist-hub h3 { margin: 0; font-size: 14px; font-weight: 600; }
					.dist-hub .move { display: flex; gap: 4px; margin-left: auto; }
					.dist-hub .toggles { display: flex; gap: 4px 24px; flex-wrap: wrap; margin: 12px 0; }
					.dist-hub .toggles label { display: inline-flex; align-items: center; gap: 6px; margin: 0; }
					.dist-hub .facts { display: grid; grid-template-columns: 140px minmax(0, 1fr); gap: 4px 16px; margin: 0 0 16px; }
					.dist-hub dt { font-weight: 400; color: var(--text-muted); }
					.dist-hub dd { margin: 0; }
					.dist-hub .warn { color: var(--orange-600); }
					.dist-hub .bad { color: var(--red-600); }
				</style>
				<div class="cards"></div>
			</div>`);
		this.$body.appendTo(this.page.main);
		this.refresh();
	}

	refresh() {
		frappe.call({ method: 'ffl_integrations.distributor.hub.overview' }).then((r) => {
			this.data = r.message || { distributors: [], providers: [], can_write: false };
			// The overview carries the site's capabilities: keep the desk's copy current.
			if (this.data.capabilities && frappe.boot) {
				frappe.boot.ffl_capabilities = Object.assign({}, frappe.boot.ffl_capabilities, this.data.capabilities);
			}
			this.render();
		});
	}

	render() {
		const d = this.data;
		const $cards = this.$body.find('.cards').empty();
		// No distributor catalog on this site: one notice, not an error on every card.
		const local = d.catalog_local || {};   // its own warning says what is missing
		if ((d.capabilities || {}).catalog === 'off' && !local.local && window.ffl && ffl.capabilities) {
			$(`<div style="margin-bottom:12px">${ffl.capabilities.notice('catalog')}</div>`).appendTo($cards);
		}
		if (local.warning) {
			$('<p class="warn"></p>').text(local.warning).appendTo($cards);
		}
		if (!d.distributors.length) {
			$cards.append(`<p class="text-muted">${__('No distributors.')}</p>`);
		}
		d.distributors.forEach((row, idx) => this.renderCard($cards, row, idx));

		if (d.can_write) this.page.set_primary_action(__('Add Distributor'), () => this.addDialog(), 'add');
		else this.page.clear_primary_action();
	}

	renderCard($cards, row, idx) {
		const esc = frappe.utils.escape_html;
		const d = this.data;
		const $card = $('<div class="hub-card"></div>').appendTo($cards);

		// ---- header: place in the order, name, buttons to move it
		const $head = $('<div class="head"></div>').appendTo($card);
		$head.append(`<h3>${idx + 1}. ${esc(row.distributor_name || row.name)}</h3>`);
		if (row.supplier) $head.append(`<span class="text-muted">${esc(row.supplier)}</span>`);
		if (!row.provider_registered) {
			$head.append(frappe.ui.badge.html({ label: __('{0} is not registered', [row.provider]), theme: 'red' }));
		}
		if (d.can_write && d.distributors.length > 1) {
			const $move = $('<div class="move"></div>').appendTo($head);
			[[-1, 'arrow-up', __('Move up'), 0], [1, 'arrow-down', __('Move down'), d.distributors.length - 1]]
				.forEach(([step, icon, label, end]) => {
					$(`<button class="btn btn-default btn-xs" title="${label}" aria-label="${label}">${frappe.utils.icon(icon, 'xs')}</button>`)
						.prop('disabled', idx === end).on('click', () => this.move(idx, step)).appendTo($move);
				});
		}

		// ---- routing flag toggles
		const $tg = $('<div class="toggles"></div>').appendTo($card);
		[['enabled', __('Enabled')], ['dropship_enabled', __('Drop-ship')],
			['stocking_enabled', __('Stocking')], ['poll_enabled', __('Order tracking')]]
			.forEach(([flag, label]) => {
				const $label = $('<label></label>').appendTo($tg);
				const $cb = $(`<input type="checkbox">`).prop('checked', !!row[flag])
					.prop('disabled', !d.can_write).appendTo($label);
				$label.append(document.createTextNode(label));
				$cb.on('change', () => {
					const value = $cb.prop('checked') ? 1 : 0;
					$cb.prop('disabled', true);
					// frappe.call does not return a standard Promise (no .catch/.finally) --
					// Success and failure go through the callback/error options.
					frappe.call({
						method: 'ffl_integrations.distributor.hub.toggle_flag',
						args: { distributor: row.name, flag, value },
						callback: (r) => {
							row[flag] = r.message.value;
							this.render();
						},
						error: () => {
							$cb.prop('checked', !!row[flag]).prop('disabled', !d.can_write);
						},
					});
				});
			});

		// ---- what the page knows of it, one fact a row
		const $facts = $('<dl class="facts"></dl>').appendTo($card);
		const fact = (label, value) => $facts.append(`<dt>${esc(label)}</dt><dd>${value}</dd>`);
		// Ordering / Ship to store open their tab (the hash) on the provider's settings page.
		(row.summary || []).forEach((item) => fact(item.label, row.settings_doctype
			? `<a href="/desk/${frappe.router.slug(row.settings_doctype)}#${item.tab}">${esc(item.value)}</a>` : esc(item.value)));
		const o = row.orders;
		fact(__('Orders'), `<a href="/desk/distributor-order?distributor=${encodeURIComponent(row.name)}">${[
			o.draft && __('{0} draft', [o.draft]),
			o.in_flight && __('{0} on order', [o.in_flight]),
			o.attention && `<span class="warn">${ffl.count(o.attention, 'needs attention', 'need attention')}</span>`,
		].filter(Boolean).join(', ') || __('None open')}</a>`);
		if (row.poll_enabled) fact(__('Orders last checked'), this.when(row.last_poll_run_at));
		if (row.markup_rules || row.default_markup_pct) {  // the drop-ship layer's columns
			fact(__('Markup'), [ffl.count(row.markup_rules || 0, 'rule', 'rules'),
				row.default_markup_pct && __('default {0}%', [row.default_markup_pct])].filter(Boolean).join(', '));
		}

		// ---- health. A catalog that is off is a state: the notice above says what to do.
		if (row.health.error && row.provider_registered) {
			fact(__('Catalog'), `<span class="bad">${esc(row.health.error)}</span>`);
		} else if (!row.health.catalog_off && !row.health.error) {
			fact(__('Quantity feed'), this.when(row.health.feed_heartbeat));
			fact(__('Catalog'), this.when(row.health.catalog_heartbeat));
		}
		const cl = row.catalog_lanes;
		if (cl) {
			const n = (v) => format_number(v, null, 0);
			fact(__('Local catalog'), __('{0} offers, {1} active', [n(cl.offers_total), n(cl.offers_active)]));
			cl.lanes.forEach((ln) => {
				const failed = ln.last_status === 'failed';
				fact(__('Local {0}', [ln.lane]), `<span${failed ? ' class="bad"' : ''}>${[this.when(ln.last_success_at),
					ln.last_success_at && __('{0} rows', [n(ln.rows)]),
					failed && __('last run failed ({0})', [esc(ln.error_class)])].filter(Boolean).join(', ')}</span>`);
			});
		}

		// ---- action buttons
		const $foot = $('<div class="foot"></div>').appendTo($card);
		$('<button class="btn btn-default btn-sm"></button>').text(__('Test Connection'))
			.prop('disabled', !row.provider_registered)
			.on('click', (e) => this.testConnection(row, $(e.currentTarget))).appendTo($foot);
		if (d.can_sync_now && row.catalog_lanes) {
			$('<button class="btn btn-default btn-sm"></button>').text(__('Sync now'))
				.on('click', (e) => this.syncNow(row, $(e.currentTarget))).appendTo($foot);
		}
		// Named by what each page holds: the Distributor record (markup, stock
		// publishing, supplier) and the provider's own settings page.
		$('<button class="btn btn-default btn-sm"></button>').text(__('Pricing & stock'))
			.on('click', () => frappe.set_route('Form', 'Distributor', row.name)).appendTo($foot);
		if (row.settings_doctype) {
			$('<button class="btn btn-default btn-sm"></button>').text(__('Account & shipping'))
				.on('click', () => frappe.set_route('Form', row.settings_doctype)).appendTo($foot);
		}
		if (row.remote_catalog && this.data.dropship_layer) {
			$('<button class="btn btn-default btn-sm"></button>').text(__('Catalog Service'))
				.on('click', () => frappe.set_route('catalog-service', row.name)).appendTo($foot);
		}
		if (row.enabled && row.dropship_enabled && this.data.dropship_layer) {
			// Listings, rules, markup and stock publishing for this house's web store.
			$('<button class="btn btn-default btn-sm"></button>').text(__('Drop-ship Center'))
				.on('click', () => frappe.set_route('dropship-center', row.name)).appendTo($foot);
		}
	}

	when(value) {
		return value ? frappe.datetime.comment_when(value) : __('never');
	}

	move(idx, delta) {
		const names = this.data.distributors.map((r) => r.name);
		const [n] = names.splice(idx, 1);
		names.splice(idx + delta, 0, n);
		frappe.call({
			method: 'ffl_integrations.distributor.hub.reorder',
			args: { names },
		}).then(() => this.refresh());
	}

	syncNow(row, $btn) {
		$btn.prop('disabled', true).text(__('Queuing…'));
		frappe.call({
			method: 'ffl_integrations.distributor.hub.sync_now',
			args: { distributor: row.name },
			// Not a standard Promise: the reset button must use the always option, .finally throws a TypeError.
			always: () => $btn.prop('disabled', false).text(__('Sync now')),
			callback: (r) => {
				const m = r.message || {};
				const feeds = ffl.count((m.enqueued || []).length + (m.deduplicated || []).length, 'catalog feed', 'catalog feeds');
				frappe.show_alert({
					message: m.worker_running === false
						? __('{0} queued, but the catalog worker is not running.', [feeds])
						: __('{0} queued.', [feeds]),
					indicator: m.worker_running === false ? 'orange' : 'green',
				});
				this.refresh();
			},
		});
	}

	testConnection(row, $btn) {
		$btn.prop('disabled', true).text(__('Testing…'));
		frappe.call({
			method: 'ffl_integrations.distributor.hub.test_connection',
			args: { distributor: row.name },
			// Not a standard Promise: the reset button must use the always option, .finally throws a TypeError.
			always: () => $btn.prop('disabled', false).text(__('Test Connection')),
			callback: (r) => {
				ffl.showConnectionChecks(row.name, (r.message || {}).checks || []);
			},
		});
	}

	addDialog() {
		const esc = frappe.utils.escape_html;
		const providers = this.data.providers;
		const dialog = new frappe.ui.Dialog({
			title: __('Add Distributor'),
			fields: [
				{
					fieldname: 'provider', fieldtype: 'Select', label: __('Provider'),
					reqd: 1, options: providers.map((p) => p.code).join('\n'),
				},
				{ fieldname: 'info', fieldtype: 'HTML' },
			],
			primary_action_label: __('Create'),
			primary_action: (values) => {
				dialog.hide();
				frappe.route_options = { provider: values.provider };
				frappe.new_doc('Distributor');
			},
		});
		const renderInfo = () => {
			const p = providers.find((x) => x.code === dialog.get_value('provider'));
			dialog.get_field('info').$wrapper.html(p && p.used_by.length
				? `<p class="text-muted">${__('Already used by {0}', [p.used_by.map(esc).join(', ')])}</p>`
				: '');
		};
		dialog.fields_dict.provider.df.onchange = renderInfo;
		dialog.show();
		if (providers.length === 1) dialog.set_value('provider', providers[0].code);
		renderInfo();
	}
}
