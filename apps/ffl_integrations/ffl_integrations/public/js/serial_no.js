// Serial No form: Reassign Item, Sync with FastBound, and the GunBroker listing of one gun.
// An edited manufacturer, importer, model or caliber always saves here; whether FastBound's bound book
// is changed too is asked after the save.

frappe.ui.form.on('Serial No', {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.item_code) return;
		frm.add_custom_button(__('Reassign Item'), () => _reassignDialog(frm), __('Actions'));
	},

	manufacturer(frm) { _markFbDirty(frm); },
	importer(frm) { _markFbDirty(frm); },
	model_name(frm) { _markFbDirty(frm); },
	caliber(frm) { _markFbDirty(frm); },

	after_save(frm) {
		if (!frm._fbAttrsDirty) return;
		frm._fbAttrsDirty = false;
		_confirmPush(frm,
			__('Also change the manufacturer, importer, model and caliber of {0} in the FastBound bound book?', [frappe.utils.escape_html(frm.doc.name)]),
			__('Saved here. FastBound was not updated.'));
	},
});

// Flag a FastBound-relevant edit. Ignore brand-new docs (no acquisition yet)
// and programmatic loads (Frappe only fires field handlers on real changes).
function _markFbDirty(frm) {
	if (!frm.is_new()) frm._fbAttrsDirty = true;
}

// Only a gun already in the book has something to update: another one's acquisition carries the
// current values when it is sent.
function _confirmPush(frm, promptMsg, dismissMsg) {
	if (!frm.doc.fastbound_item_id) return;
	frappe.confirm(
		promptMsg,
		() => _pushToFastBound(frm),
		() => frappe.show_alert({ message: dismissMsg, indicator: 'orange' }),
	);
}

function _reassignDialog(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Reassign to another Item'),
		fields: [{
			fieldtype: 'HTML',
			options: `<p>${__('The gun keeps its serial, A&D record, price and photos. FastBound is not changed.')}</p>`,
		}, {
			fieldtype: 'Link', fieldname: 'target_item', label: __('Target Item'),
			options: 'Item', reqd: 1,
			get_query: () => ({ filters: { is_firearm: 1, name: ['!=', frm.doc.item_code] } }),
		}],
		primary_action_label: __('Reassign'),
		primary_action(values) {
			d.hide();
			frappe.call({
				method: 'ffl_integrations.fastbound.importer.reassign_serial_to_item',
				args: { serial: frm.doc.name, target_item: values.target_item },
				freeze: true,
				freeze_message: __('Reassigning…'),
				callback: (r) => {
					const m = r.message || {};
					if (!m.ok) return;
					frappe.show_alert({ message: __('Reassigned from {0} to {1}.', [m.from, m.to]), indicator: 'green' }, 6);
					frm.reload_doc();
				},
			});
		},
	});
	d.show();
}

function _pushToFastBound(frm) {
	frappe.call({
		method: 'ffl_integrations.fastbound.tasks.push_serial_to_fastbound',
		args: { serial: frm.doc.name },
		freeze: true,
		freeze_message: __('Updating FastBound…'),
		callback: (r) => {
			const m = r.message || {};
			if (m.ok) {
				frappe.show_alert({
					message: __('FastBound bound book updated.'), indicator: 'green',
				});
			} else if (m.reason === 'not_in_fastbound') {
				frappe.show_alert({
					message: __('This gun is not in FastBound yet.'), indicator: 'blue',
				});
			} else if (m.reason === 'not_configured') {
				frappe.show_alert({
					message: __('FastBound is not set up, so it was not updated.'), indicator: 'orange',
				});
			}
		},
	});
}

// Sync with FastBound: the fields that differ, and for each which side is right.
frappe.ui.form.on('Serial No', {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.item_code) return;
		const sw = window.ffl && window.ffl.switches;
		if (sw && !sw.fastboundEnabled()) return;
		frm.add_custom_button(__('Sync with FastBound'), () => _fbSyncStart(frm), __('Actions'));
	},
});

function _fbSyncStart(frm) {
	frappe.call({
		method: 'ffl_integrations.fastbound.reconcile.compute_serial_fb_diff',
		args: { serial: frm.doc.name },
		freeze: true,
		freeze_message: __('Checking FastBound…'),
		callback: (r) => _fbSyncHandle(frm, r.message || {}),
	});
}

function _fbSyncHandle(frm, m) {
	if (m.status === 'not_in_fastbound') {
		frappe.confirm(
			__('This gun is not linked to FastBound. Look for serial {0} there?', [frappe.utils.escape_html(frm.doc.name)]),
			() => frappe.call({
				method: 'ffl_integrations.fastbound.reconcile.match_serial_to_fastbound',
				args: { serial: frm.doc.name }, freeze: true,
				callback: (r) => {
					const mm = r.message || {};
					if (mm.ok) { _fbSyncStart(frm); }
					else {
						frappe.show_alert({ message: mm.reason === 'not_configured' ? __('FastBound is not set up.')
							: __('FastBound has no gun with this serial.'), indicator: 'orange' });
					}
				},
			}),
		);
		return;
	}
	if (m.status === 'not_configured') { frappe.msgprint(__('FastBound is not set up.')); return; }
	if (m.status === 'fb_missing') { frappe.msgprint(__('FastBound has no record for this gun.')); return; }
	if (m.status === 'fb_disposed') { frappe.msgprint(__('FastBound shows this gun as disposed. Fix the stock here first, then sync.')); return; }
	if (m.status !== 'ok') { frappe.msgprint(__('Could not check FastBound.')); return; }
	if (m.serial_diff) {
		// A serial is changed with Correct Serial, not by picking a side in the dialog.
		frappe.msgprint(__('The serial is {0} in FastBound and {1} here. Use Correct Serial to fix the wrong one.',
			[frappe.utils.escape_html(m.serial_diff.fb_value || ''), frappe.utils.escape_html(m.serial_diff.pos_value || '')]));
		if (m.in_sync) return;
	}
	if (m.in_sync) { frappe.show_alert({ message: __('Already in sync with FastBound.'), indicator: 'green' }); return; }
	_fbSyncDialog(frm, m.diffs);
}

function _fbSyncDialog(frm, diffs) {
	const fields = [{
		fieldtype: 'HTML', fieldname: 'intro',
		options: `<p>${__('Use POS changes the FastBound bound book.')}</p>`,
	}];
	diffs.forEach((d) => {
		fields.push({
			fieldtype: 'Select', fieldname: `choice_${d.field}`,
			label: __('{0}: {1} in the POS, {2} in FastBound', [d.label,
				...[d.pos_value, d.fb_value].map((v) => (v ? `<b>${frappe.utils.escape_html(v)}</b>` : __('blank')))]),
			options: ['Use FastBound', 'Use POS'].join('\n'), default: 'Use FastBound',
		});
	});
	const d = new frappe.ui.Dialog({
		title: __('Reconcile with FastBound'),
		fields,
		primary_action_label: __('Apply'),
		primary_action(values) {
			const resolutions = {};
			diffs.forEach((df) => {
				resolutions[df.field] = {
					choice: values[`choice_${df.field}`] === 'Use POS' ? 'pos' : 'fb',
					fb_value: df.fb_value,
				};
			});
			d.hide();
			frappe.call({
				method: 'ffl_integrations.fastbound.reconcile.apply_serial_fb_resolution',
				args: { serial: frm.doc.name, resolutions: JSON.stringify(resolutions) },
				freeze: true, freeze_message: __('Applying…'),
				callback: (r) => {
					const m = r.message || {};
					if (!m.ok) { frappe.show_alert({ message: __('Nothing was changed. Sync with FastBound again.'), indicator: 'red' }); return; }
					const skipped = (m.skipped || []).filter((s) => s.reason === 'changed' || s.reason === 'already_resolved');
					frappe.show_alert({
						message: m.fastbound_updated ? __('Applied here and in FastBound.') : __('Applied here. FastBound was not changed.'),
						indicator: 'green',
					}, 6);
					frm.reload_doc().then(() => { if (skipped.length) { _fbSyncStart(frm); } });
				},
			});
		},
	});
	d.show();
}

// GunBroker menu. Drawn only when the integration is on and the gun is priced one by one (the others are
// listed from the Item form); the server checks every action again.
frappe.ui.form.on('Serial No', {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.item_code) return;

		const sw = window.ffl && window.ffl.switches;
		if (!sw || !sw.gunbrokerEnabled()) return;

		frappe.db
			.get_value('Item', frm.doc.item_code, ['is_firearm', 'uniform_sell_price'])
			.then(function (r) {
				const item = (r && r.message) || {};
				// cint(), not Boolean(): get_value can answer "0", which Boolean() reads as true.
				const isPerSerial = cint(item.is_firearm) && !cint(item.uniform_sell_price);
				if (!isPerSerial) return;

				_gbAddButtons(frm);
			});
	},
});

// The Send dialog, filled with what the listing would carry. A title or fixed price left as offered is not
// saved, so the gun keeps following its item name and POS price; the type and auction terms always are.
function _gbAskListing(frm, then) {
	frappe.call({
		method: 'ffl_integrations.gunbroker.client_api.listing_offer',
		args: { serial_no: frm.doc.name },
		callback(resp) {
			const o = resp.message || {};
			const ship = o.shipping || {};
			const own = flt(ship.own), dflt = flt(ship.default), free = cint(ship.free);
			const cat = o.category || {};
			const premium = o.premium || {};
			const COND = { 1: __('Factory New'), 2: __('New Old Stock'), 3: __('Used') };
			const condCodes = (o.condition_options || []).length ? o.condition_options : [1, 2, 3];
			const condOptions = condCodes.map((c) => `${c} ${COND[c] || ''}`.trim());
			const derivedCond = cint(o.derived_condition);
			const condStart = condCodes.indexOf(cint(o.condition)) !== -1 ? cint(o.condition) : derivedCond;
			const condDefault = condOptions.find((x) => cint(x) === condStart) || condOptions[0];
			const catOptions = (cat.options || []).map((x) => `${x.id} ${x.name}`.trim());
			const catDefault = catOptions.find((x) => cint(x) === cint(cat.id)) || catOptions[0];
			const auction = 'eval:doc.listing_type === "Auction"';
			const fixed = 'eval:doc.listing_type !== "Auction"';
			const relistOptions = (o.auto_relist_options || [])
				.map((x) => `${x.value} ${x.label}`);
			const relistDefault = relistOptions.find((x) => cint(x) === cint(o.auto_relist)) || relistOptions[0];
			frappe.prompt([
				{ fieldtype: 'Data', fieldname: 'title', label: __('Title'), reqd: 1, length: 75,
					default: o.title },
				{ fieldtype: 'Section Break', fieldname: 'gb_sec_1' },
				{ fieldtype: 'Select', fieldname: 'listing_type', label: __('Listing type'), reqd: 1,
					options: (o.types || []).join('\n'), default: o.type },
				{ fieldtype: 'Currency', fieldname: 'price', label: __('Fixed price'),
					default: o.price, depends_on: fixed, mandatory_depends_on: fixed,
					description: flt(o.price) === flt(o.pos_price) ? '' : __('POS price: {0}', [format_currency(o.pos_price)]) },
				{ fieldtype: 'Currency', fieldname: 'starting_bid', label: __('Starting bid'),
					default: o.starting_bid, depends_on: auction, mandatory_depends_on: auction },
				{ fieldtype: 'Currency', fieldname: 'reserve_price', label: __('Reserve (optional)'),
					default: o.reserve_price || null, depends_on: auction,
					description: __('GunBroker charges for a reserve, and refuses one on a 1- or 3-day auction.') },
				{ fieldtype: 'Currency', fieldname: 'buy_now_price', label: __('Buy Now (optional)'),
					default: o.buy_now_price || null, depends_on: auction,
					description: __('At least the starting bid and the reserve.') },
				{ fieldtype: 'Select', fieldname: 'duration', label: __('Auction length (days)'),
					options: (o.durations || []).join('\n'), default: String(o.duration), depends_on: auction },
				{ fieldtype: 'Select', fieldname: 'auto_relist', label: __('If it does not sell'),
					options: relistOptions.join('\n'), default: relistDefault, depends_on: auction },
				{ fieldtype: 'Column Break', fieldname: 'gb_col_1' },
				// No category resolves → no field; the push refuses with the reason.
				{ fieldtype: 'Select', fieldname: 'category', label: __('Category'),
					options: catOptions.join('\n'), default: catDefault,
					hidden: catOptions.length ? 0 : 1, read_only: catOptions.length < 2 ? 1 : 0,
					description: catOptions.length < 2 ? '' : __('Applies to every gun of this item.') },
				// Sent as 0 when it equals what the item gives, so the gun keeps
				// following the model; only a different choice is recorded.
				{ fieldtype: 'Select', fieldname: 'condition', label: __('GunBroker condition'),
					options: condOptions.join('\n'), default: condDefault,
					read_only: condOptions.length < 2 ? 1 : 0,
					description: condOptions.length < 2 ? __('An antique is always listed as Used.') : '' },
				// A checkbox, not a typed 0: a dialog's refresh_input turns a number
				// field's 0 into empty (`doc[field] || ""`), so 0 never reaches here.
				{ fieldtype: 'Check', fieldname: 'free_shipping', label: __('Free shipping (seller pays)'),
					default: free },
				{ fieldtype: 'Currency', fieldname: 'ship_cost', label: __('Shipping cost (buyer pays)'),
					default: own > 0 ? own : dflt,
					depends_on: 'eval:!doc.free_shipping', mandatory_depends_on: 'eval:!doc.free_shipping',
					description: own > 0 ? __('Store default: {0}', [format_currency(dflt)]) : '' },
				// Pre-ticked from what the gun last carried: a POS relist sends them again, and GunBroker
				// charges again.
				{ fieldtype: 'Section Break', fieldname: 'gb_sec_premium', label: __('Paid promotion') },
				{ fieldtype: 'HTML', fieldname: 'premium_note',
					options: `<div class="text-muted small" style="margin-bottom:8px">${
						__('GunBroker charges extra for each one ticked, every time the gun is listed. They cannot be added to a live listing.')
						}${premium.featured || premium.showcase || premium.sponsored_onsite || premium.view_counter
							? ` ${__('Ticked: this gun had them last time.')}` : ''}</div>` },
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
				const type = v.listing_type;
				const listing = { type: type, title: v.title === o.derived_title ? '' : v.title };
				const chosenCond = cint(v.condition);
				listing.condition = chosenCond === derivedCond ? 0 : chosenCond;
				// All four every time, so unticking a recorded one clears it.
				listing.premium = {
					featured: cint(v.premium_featured), showcase: cint(v.premium_showcase),
					sponsored_onsite: cint(v.premium_sponsored_onsite),
					view_counter: cint(v.premium_view_counter),
				};
				if (type === 'Auction') {
					listing.starting_bid = flt(v.starting_bid);
					listing.reserve_price = flt(v.reserve_price);
					listing.buy_now_price = flt(v.buy_now_price);
					listing.duration = cint(v.duration);
					listing.auto_relist = cint(v.auto_relist);
				} else {
					listing.price = flt(v.price) === flt(o.pos_price) ? 0 : flt(v.price);
				}
				const freeNow = cint(v.free_shipping);
				const chosen = flt(v.ship_cost);
				const category = cint(v.category);
				then(freeNow || (own <= 0 && chosen === dflt) ? null : chosen, listing,
					category && category !== cint(cat.id) ? category : null,
					freeNow !== free ? freeNow : null);
			}, __('Send to GunBroker'), __('Send'));
		},
	});
}

function _gbAddButtons(frm) {
	const GROUP = __('GunBroker');

	if (frm.doc.gb_item_id && frm.doc.gb_listing_type === 'Auction') {
		const bids = cint(frm.doc.gb_bid_count);
		const text = [__('GunBroker auction'), ffl.count(bids, 'bid', 'bids')];
		if (frm.doc.gb_auction_ends_at) text.push(__('ends {0}', [moment(frm.doc.gb_auction_ends_at).format('MMM D, h:mm A')]));
		frm.dashboard.add_indicator(text.join(', '), cint(frm.doc.gb_bid_locked) ? 'red' : 'blue');
	}

	if (frm.doc.status === 'Active' && !frm.doc.gb_item_id && !frm.doc.gb_sold_unknown) {
		const relist = cint(frm.doc.gb_delisted) ? 1 : 0;
		frm.add_custom_button(__('Send to GunBroker'), function () {
			_gbAskListing(frm, function (ship_cost, listing, category_id, free_shipping) {
				const args = { serial_no: frm.doc.name, relist: relist, listing: JSON.stringify(listing) };
				if (ship_cost !== null) args.ship_cost = ship_cost;
				if (category_id !== null) args.category_id = category_id;
				if (free_shipping !== null) args.free_shipping = free_shipping;
				_gbCall(frm, {
					method: 'ffl_integrations.gunbroker.client_api.push_serial_now',
					args: args,
					freeze_message: __('Listing on GunBroker…'),
					onOk(m) {
						// The gun was listed already and this press linked that listing.
						const adopted = (m.warnings || []).indexOf('claimed_existing') !== -1;
						frappe.show_alert({
							message: adopted
								? __('Already listed on GunBroker. Linked to item {0}.', [m.gb_item_id])
								: __('Listed on GunBroker. Item {0}.', [m.gb_item_id]),
							indicator: 'green',
						}, 7);
						_gbShowWarnings(m.warnings, m.gb_url);
					},
				});
			});
		}, GROUP);
	}

	if (frm.doc.gb_item_id) {
		frm.add_custom_button(__('Reprice on GunBroker'), function () {
			_gbCall(frm, {
				method: 'ffl_integrations.gunbroker.client_api.reprice_serial_now',
				args: { serial_no: frm.doc.name },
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

		frm.add_custom_button(__('GunBroker Status'), function () {
			frappe.call({
				method: 'ffl_integrations.gunbroker.client_api.listing_status',
				args: { serial_no: frm.doc.name },
				freeze: true,
				freeze_message: __('Checking GunBroker…'),
				callback(resp) { _gbStatusDialog(resp.message || {}); },
			});
		}, GROUP);

		frm.add_custom_button(__('End GunBroker Listing'), function () {
			frappe.confirm(
				__('End the GunBroker listing of {0}? Listing it again later makes a new listing with a new item number.',
					[frappe.utils.escape_html(frm.doc.name)]),
				function () {
					_gbCall(frm, {
						method: 'ffl_integrations.gunbroker.client_api.end_listing_now',
						args: { serial_no: frm.doc.name },
						freeze_message: __('Ending the GunBroker listing…'),
						onOk(m) { _gbEndResult(m); },
					});
				},
			);
		}, GROUP);
	}

	if (cint(frm.doc.gb_sold_unknown)) {
		frm.add_custom_button(__('Clear "Sold Unknown"'), function () {
			frappe.prompt(
				[{
					fieldtype: 'HTML', fieldname: 'warn',
					options: `<p>${__('Look at GunBroker first. Clearing the flag puts {0} back on sale, even if it was sold there.',
						[`<b>${frappe.utils.escape_html(frm.doc.name)}</b>`])}</p>`,
				}, {
					fieldtype: 'Small Text', fieldname: 'note', reqd: 1,
					label: __('What did you check on GunBroker?'),
				}],
				function (values) {
					_gbCall(frm, {
						method: 'ffl_integrations.gunbroker.client_api.clear_sold_unknown_now',
						args: { serial_no: frm.doc.name, note: values.note },
						freeze_message: __('Clearing…'),
						onOk() {
							frappe.show_alert({
								message: __('Cleared. This gun can be sold again.'),
								indicator: 'green',
							});
						},
					});
				},
				__('Confirm with GunBroker'), __('Clear the flag'),
			);
		}, GROUP);
	}
}

// A refusal comes back as ok:false with a message, not as an error.
function _gbCall(frm, opts) {
	frappe.call({
		method: opts.method,
		args: opts.args,
		freeze: true,
		freeze_message: opts.freeze_message,
		callback(resp) {
			const m = resp.message || {};
			if (m.ok) {
				opts.onOk(m);
			} else if (m.skipped) {
				frappe.msgprint({
					title: __('Not sent to GunBroker'),
					message: m.message,
					indicator: 'orange',
				});
			}
			frm.reload_doc();
		},
	});
}

function _gbShowWarnings(warnings, url) {
	const notable = (warnings || []).filter((w) => w !== 'claimed_existing');
	if (!notable.length) return;
	const link = url
		? `<a href="${encodeURI(url)}" target="_blank" rel="noopener">${__('open the listing')}</a>`
		: __('open the listing on GunBroker');
	const LABELS = {
		no_upc: __('No UPC, so GunBroker could not fill Manufacturer, Model and Caliber. Add them by hand: {0}, then Edit.', [link]),
		states_from_item: __('This Item\'s State Restrictions replaced the excluded states of your GunBroker account. Check that the list is complete.'),
		title_truncated: __('The title was shortened to GunBroker\'s 75-character limit.'),
		pictures_truncated: __('Some photos were left off: the listing is at GunBroker\'s photo limit.'),
		pictures_partial: __('The listing is live, but some of the extra photos failed to upload. Add them on GunBroker.'),
		condition_antique_used: __('An antique is always listed as Used, so the condition you picked was not used.'),
		image_format_skipped: __('A photo was skipped: GunBroker takes JPG, PNG and GIF only.'),
		image_unreadable: __('A photo could not be read and was left off the listing.'),
		image_private: __('A photo belongs to another record and was left off. Upload it again on this gun.'),
		insecure_image_removed: __('An image in the description was removed: buyers could not have opened its address.'),
		upgraded_to_https: __('Links in the description were changed to https.'),
		plain_http_in_text: __('An http:// address in the description will show as plain text.'),
	};
	frappe.msgprint({
		title: __('Listed, with notes'),
		message: '<ul>' + notable.map(
			(w) => `<li>${LABELS[w] || frappe.utils.escape_html(w)}</li>`).join('') + '</ul>',
		indicator: 'orange',
	});
}

// Ended, or somebody has to end it on GunBroker: every other outcome gets the same dialog, because what
// the person must do is the same.
function _gbEndResult(m) {
	if (m.confirmed) {
		frappe.show_alert({
			message: __('Ended on GunBroker.'),
			indicator: 'green',
		}, 7);
		return;
	}

	const esc = (v) => frappe.utils.escape_html(String(v || ''));
	const link = `<a href="${esc(m.gb_url || 'https://www.gunbroker.com/My/Selling')}" target="_blank" rel="noopener">${
		__('item {0} on GunBroker', [esc(m.gb_item_id)])}</a>`;
	const lines = [
		`<b>${__('This listing was not ended, so the gun can still be bought there.')}</b>`,
		__('Open {0} and use End Item Early.', [link]),
		m.detail ? __('Reason: {0}.', [esc(m.detail)]) : '',
		m.downgraded ? __('GunBroker no longer lets the POS end listings. End Listing Strategy is now Manual Only: end every listing by hand.') : '',
	];
	frappe.msgprint({
		title: __('End it on GunBroker by hand'),
		message: lines.filter(Boolean).map((l) => `<p>${l}</p>`).join(''),
		indicator: 'orange',
	});
}

function _gbStatusDialog(m) {
	if (!m.ok) { frappe.msgprint(__('Could not read the GunBroker status.')); return; }
	const remote = m.remote || {};
	const rows = [
		[__('State in this POS'), (m.state || '—').replace(/_/g, ' ')],
		[__('GunBroker item'), m.gb_item_id || '—'],
		[__('GunBroker answered'), remote.state || '—'],
		[__('Active on GunBroker'), remote.is_active === undefined ? '—' : remote.is_active ? __('yes') : __('no')],
		[__('Has a winning bid'), remote.has_winning_bid === undefined ? '—' : remote.has_winning_bid ? __('yes') : __('no')],
		[__('Price on GunBroker'), remote.fixed_price === undefined || remote.fixed_price === null
			? '—' : format_currency(remote.fixed_price)],
		[__('Last error'), m.gb_sync_error || '—'],
	];
	frappe.msgprint({
		title: __('GunBroker status'),
		message: '<table class="table table-bordered"><tbody>' + rows.map(
			([k, v]) => `<tr><td style="width:45%">${k}</td><td>${frappe.utils.escape_html(String(v))}</td></tr>`,
		).join('') + '</tbody></table>',
	});
}
