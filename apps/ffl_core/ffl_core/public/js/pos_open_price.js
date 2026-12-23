// The register asks for the price of a service that has none (server side: ffl_core/open_price.py).
//
// ERPNext refuses a new cart line at rate 0 ("Price is not set for the item."). For a non-stock,
// non-firearm item with no price, on a register whose POS Profile allows a rate change, one Price
// box opens instead; the typed price is that line's rate. Called from the bundle's on_cart_update
// wrap (setupPosPerGunPricing), which already knows whether the line is new.
//
// The pure half (mayAsk, validPrice) is Node-tested.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.posOpenPrice = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	// Whether a NEW cart line is worth asking the server about. Without a customer ERPNext asks
	// for one first; without Allow Rate Change its own refusal stands.
	function mayAsk(item, doc, settings) {
		return !!(item && item.item_code && !item.serial_no && !(parseFloat(item.rate) > 0)
			&& doc && doc.customer && !doc.is_return
			&& settings && parseInt(settings.allow_rate_change, 10));
	}

	// The typed price as a rate, or 0 when it is not one.
	function validPrice(value) {
		var n = Math.round(parseFloat(value) * 100) / 100;
		return n > 0 && isFinite(n) ? n : 0;
	}

	var asking = false;

	// Resolves the typed price; null when nothing is to be added (cancelled, 0, or a second tap
	// while the box is open); 0 when this item is not asked about, so ERPNext's refusal stands.
	async function ask(item, doc) {
		if (asking) return null;
		asking = true;
		try {
			var r = await frappe.call({
				method: 'ffl_core.open_price.asks_price',
				args: { item_code: item.item_code, price_list: doc.selling_price_list },
			});
			return r && r.message ? await prompt(item.item_code) : 0;
		} finally {
			asking = false;
		}
	}

	function prompt(title) {
		return new Promise(function (resolve) {
			var price = null;
			var d = new frappe.ui.Dialog({
				title: frappe.utils.escape_html(title),
				size: 'small',
				fields: [{ fieldtype: 'Currency', fieldname: 'price', label: __('Price') }],
				primary_action_label: __('Add'),
				primary_action: function (v) {
					price = validPrice(v.price) || null;
					d.hide();
				},
			});
			d.onhide = function () { resolve(price); };
			d.show();
		});
	}

	return { mayAsk: mayAsk, validPrice: validPrice, ask: ask };
});
