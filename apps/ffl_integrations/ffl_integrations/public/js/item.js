// GunBroker menu on the Item form: one listing for the quantity in stock (ammunition, optics, parts, and
// a uniform-price gun). A gun priced one by one is listed from its Serial No form (serial_no.js).
// The server checks every action again.

frappe.ui.form.on('Item', {
	refresh(frm) {
		if (frm.is_new()) return;

		const sw = window.ffl && window.ffl.switches;
		if (!sw || !sw.gunbrokerEnabled()) return;

		// cint(), not Boolean(): a Check field can arrive as "0", which Boolean() reads as true.
		if (cint(frm.doc.is_firearm) && !cint(frm.doc.uniform_sell_price)) return;

		_gbItemButtons(frm);
	},
});

// The store's shipping rate is offered. A different figure is saved on the record; leaving the default
// sends nothing, so the record keeps following it.
function _gbAskShipping(frm, doctype, then) {
	frappe.call({
		method: 'ffl_integrations.gunbroker.client_api.listing_ship_cost',
		args: { doctype: doctype, name: frm.doc.name },
		callback(resp) {
			const m = resp.message || {};
			const own = flt(m.own), dflt = flt(m.default);
			frappe.prompt([{
				fieldtype: 'Currency', fieldname: 'ship_cost', reqd: 1,
				label: __('Shipping cost (buyer pays)'),
				default: own > 0 ? own : dflt,
				description: own > 0 ? __('Store default: {0}', [format_currency(dflt)]) : '',
			}], function (values) {
				const chosen = flt(values.ship_cost);
				then(own <= 0 && chosen === dflt ? null : chosen);
			}, __('Send to GunBroker'), __('Send'));
		},
	});
}

// A uniform-price gun: what the listing would carry now, the shipping rate and GunBroker's paid
// promotions (bought with the listing, never added to a live one).
function _gbAskModel(frm, then) {
	frappe.call({
		method: 'ffl_integrations.gunbroker.client_api.item_listing_offer',
		args: { item_code: frm.doc.name },
		callback(resp) {
			const o = resp.message || {};
			const ship = o.shipping || {};
			const own = flt(ship.own), dflt = flt(ship.default);
			const cat = o.category || {};
			const premium = o.premium || {};
			const esc = frappe.utils.escape_html;
			const catText = cat.id
				? `${cat.id} ${esc(cat.name || '')}`.trim()
				: `<span class="text-danger">${__('none configured')}</span>`;
			const price = format_currency(o.price);
			const priceText = !o.on_sale ? price
				: o.sale_to ? __('{0}, on sale until {1}', [price, frappe.datetime.str_to_user(o.sale_to)])
					: __('{0}, on sale', [price]);
			const sellable = o.sellable === null || o.sellable === undefined
				? `<span class="text-danger">${__('could not be worked out')}</span>`
				: esc(String(o.sellable));
			const rows = [
				[__('Guns to offer'), sellable],
				[__('Price'), priceText],
				...(o.on_sale ? [[__('Regular price'), format_currency(o.regular_price)]] : []),
				[__('Category'), catText + (cat.ambiguous
					? `<div class="text-danger">${__('Set the year made or the GunBroker Category ID on the Item.')}</div>`
					: '')],
			];
			frappe.prompt([
				{ fieldtype: 'HTML', fieldname: 'summary',
					options: `<table class="table table-bordered">${rows.map(
						([k, v]) => `<tr><td style="width:40%"><b>${k}</b></td><td>${v}</td></tr>`,
					).join('')}</table>` },
				{ fieldtype: 'Currency', fieldname: 'ship_cost', reqd: 1,
					label: __('Shipping cost (buyer pays)'),
					default: own > 0 ? own : dflt,
					description: own > 0 ? __('Store default: {0}', [format_currency(dflt)]) : '' },
				{ fieldtype: 'Section Break', fieldname: 'gb_sec_premium', label: __('Paid promotion') },
				{ fieldtype: 'HTML', fieldname: 'premium_note',
					options: `<div class="text-muted small" style="margin-bottom:8px">${
						__('GunBroker charges extra for each one ticked. They can only be chosen now, when the listing is created. A listing put back up after a sell-out never buys them.')
						}${premium.featured || premium.showcase || premium.sponsored_onsite || premium.view_counter
							? ` ${__('Ticked: this model had them last time.')}` : ''}</div>` },
				{ fieldtype: 'Section Break', fieldname: 'gb_sec_premium_checks', hide_border: 1 },
				{ fieldtype: 'Check', fieldname: 'premium_featured', label: __('Featured'),
					default: premium.featured ? 1 : 0 },
				{ fieldtype: 'Check', fieldname: 'premium_showcase', label: __('Showcase'),
					default: premium.showcase ? 1 : 0 },
				{ fieldtype: 'Column Break', fieldname: 'gb_col_premium' },
				{ fieldtype: 'Check', fieldname: 'premium_sponsored_onsite', label: __('Sponsored on-site'),
					default: premium.sponsored_onsite ? 1 : 0 },
				{ fieldtype: 'Check', fieldname: 'premium_view_counter', label: __('View counter'),
					default: premium.view_counter ? 1 : 0 },
			], function (v) {
				const chosen = flt(v.ship_cost);
				// All four every time, so unticking a recorded one clears it.
				const listing = {
					type: 'Fixed Price',
					premium: {
						featured: cint(v.premium_featured), showcase: cint(v.premium_showcase),
						sponsored_onsite: cint(v.premium_sponsored_onsite),
						view_counter: cint(v.premium_view_counter),
					},
				};
				then(own <= 0 && chosen === dflt ? null : chosen, listing);
			}, __('Send to GunBroker'), __('Send'));
		},
	});
}

function _gbItemButtons(frm) {
	const GROUP = __('GunBroker');
	const isModel = cint(frm.doc.is_firearm) && cint(frm.doc.uniform_sell_price);

	if (!frm.doc.gb_item_id) {
		const relist = cint(frm.doc.gb_delisted) ? 1 : 0;
		frm.add_custom_button(__('Send to GunBroker'), function () {
			const ask = isModel
				? _gbAskModel
				: function (f, cb) { _gbAskShipping(f, 'Item', function (ship) { cb(ship, null); }); };
			ask(frm, function (ship_cost, listing) {
				const args = { item_code: frm.doc.name, relist: relist };
				if (ship_cost !== null) args.ship_cost = ship_cost;
				if (listing) args.listing = JSON.stringify(listing);
				_gbItemCall(frm, {
					method: 'ffl_integrations.gunbroker.client_api.push_item_now',
					args: args,
					freeze_message: __('Listing on GunBroker…'),
					onOk(m) {
						frappe.show_alert({
							message: __('Listed on GunBroker as item {0}, {1} available.',
								[m.gb_item_id, m.quantity]),
							indicator: 'green',
						}, 7);
						_gbItemWarnings(m.warnings, m.gb_url);
					},
				});
			});
		}, GROUP);
	}

	if (frm.doc.gb_item_id) {
		frm.add_custom_button(__('Reprice on GunBroker'), function () {
			_gbItemCall(frm, {
				method: 'ffl_integrations.gunbroker.client_api.reprice_item_now',
				args: { item_code: frm.doc.name },
				freeze_message: __('Updating the GunBroker price…'),
				onOk(m) {
					frappe.show_alert({
						message: __('GunBroker price is now {0}.',
							[format_currency(m.fixed_price)]),
						indicator: 'green',
					});
				},
			});
		}, GROUP);

		// Every stock movement sends the quantity; this repairs a count that has drifted.
		frm.add_custom_button(__('Sync GunBroker Quantity'), function () {
			_gbItemCall(frm, {
				method: 'ffl_integrations.gunbroker.client_api.sync_item_quantity_now',
				args: { item_code: frm.doc.name },
				freeze_message: __('Updating the GunBroker quantity…'),
				onOk(m) {
					frappe.show_alert({
						message: m.unchanged
							? __('GunBroker already had {0}.', [m.quantity])
							: __('GunBroker quantity is now {0}.', [m.quantity]),
						indicator: 'green',
					});
				},
			});
		}, GROUP);

		frm.add_custom_button(__('GunBroker Status'), function () {
			frappe.call({
				method: 'ffl_integrations.gunbroker.client_api.item_listing_status',
				args: { item_code: frm.doc.name },
				freeze: true,
				freeze_message: __('Checking GunBroker…'),
				callback(resp) { _gbItemStatusDialog(resp.message || {}); },
			});
		}, GROUP);

		frm.add_custom_button(__('End GunBroker Listing'), function () {
			frappe.confirm(
				__('End the GunBroker listing of {0}? It does not go back up when stock arrives. To list it again, press Send to GunBroker.',
					[frappe.utils.escape_html(frm.doc.item_name || frm.doc.name)]),
				function () {
					_gbItemCall(frm, {
						method: 'ffl_integrations.gunbroker.client_api.end_item_listing_now',
						args: { item_code: frm.doc.name },
						freeze_message: __('Ending the GunBroker listing…'),
						onOk(m) {
							if (m.confirmed) {
								frappe.show_alert({
									message: __('Ended on GunBroker.'),
									indicator: 'green',
								});
								return;
							}
							// Not ended: until somebody ends it there, it can still be bought.
							frappe.msgprint({
								title: __('End it on GunBroker by hand'),
								message: `${frappe.utils.escape_html(m.message || '')}
									<br><br><a href="${frappe.utils.escape_html(m.gb_url || '')}" target="_blank" rel="noopener">${__('Open item {0} on GunBroker', [frappe.utils.escape_html(String(m.gb_item_id || ''))])}</a>`,
								indicator: 'red',
							});
						},
					});
				});
		}, GROUP);
	}
}

function _gbItemCall(frm, opts) {
	frappe.call({
		method: opts.method,
		args: opts.args,
		freeze: true,
		freeze_message: opts.freeze_message,
		callback(resp) {
			const m = resp.message || {};
			if (m.ok) {
				opts.onOk(m);
			} else {
				frappe.msgprint({
					title: __('Not sent to GunBroker'),
					message: m.message || __('GunBroker did not answer. Nothing was changed.'),
					indicator: 'orange',
				});
			}
			frm.reload_doc();
		},
	});
}

function _gbItemWarnings(warnings, url) {
	// Unknown keys are shown too, so a new one is never dropped. Same table as in serial_no.js.
	const notable = (warnings || []).filter((w) => w !== 'claimed_existing');
	if (!notable.length) return;
	const link = url
		? `<a href="${encodeURI(url)}" target="_blank" rel="noopener">${__('open the listing')}</a>`
		: __('open the listing on GunBroker');
	const LABELS = {
		no_upc: __('No UPC, so GunBroker could not fill Manufacturer, Model and Caliber. Add them by hand: {0}, then Edit.', [link]),
		title_truncated: __('The title was shortened to GunBroker\'s 75-character limit.'),
		pictures_truncated: __('Some photos were left off: the listing is at GunBroker\'s photo limit.'),
		pictures_partial: __('The listing is live, but some of the extra photos failed to upload. Add them on GunBroker.'),
		condition_antique_used: __('An antique is always listed as Used, so the condition you picked was not used.'),
		image_format_skipped: __('A photo was skipped: GunBroker takes JPG, PNG and GIF only.'),
		image_unreadable: __('A photo could not be read and was left off the listing.'),
		image_private: __('A photo belongs to another record and was left off. Upload it again on this item.'),
		insecure_image_removed: __('An image in the description was removed: buyers could not have opened its address.'),
		upgraded_to_https: __('Links in the description were changed to https.'),
		plain_http_in_text: __('An http:// address in the description will show as plain text.'),
	};
	frappe.msgprint({
		title: __('Listed, with notes'),
		message: notable.map((w) => `<div>${LABELS[w] || frappe.utils.escape_html(w)}</div>`).join(''),
		indicator: 'orange',
	});
}

function _gbItemStatusDialog(m) {
	if (!m.ok) { frappe.msgprint(__('Could not read the GunBroker status.')); return; }
	const remote = m.remote || {};
	const rows = [
		[__('State in this POS'), (m.state || '—').replace(/_/g, ' ')],
		[__('GunBroker item'), m.gb_item_id || '—'],
		[__('In stock here'), m.quantity_local],
		[__('Last sent to GunBroker'), m.quantity_pushed],
		[__('GunBroker answered'), remote.state || '—'],
		[__('Active on GunBroker'), remote.is_active === undefined ? '—' : remote.is_active ? __('yes') : __('no')],
		[__('Quantity on GunBroker'), remote.quantity === undefined ? '—' : String(remote.quantity)],
		[__('Price on GunBroker'), remote.fixed_price === undefined || remote.fixed_price === null
			? '—' : format_currency(remote.fixed_price)],
		[__('Last error'), m.gb_sync_error || '—'],
	];
	frappe.msgprint({
		title: __('GunBroker status'),
		message: `<table class="table table-bordered" style="margin:0">${rows.map(
			([k, v]) => `<tr><td style="width:45%">${k}</td><td>${frappe.utils.escape_html(String(v))}</td></tr>`,
		).join('')}</table>`,
		wide: true,
	});
}
