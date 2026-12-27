// POS item search: Enter adds the one match, never the whole list.
//
// ERPNext's Enter handler clicks every `.item-wrapper` on screen when `this.items` holds one
// item. `load_items_data` (run when a customer is picked) redraws the grid with the full list
// but leaves `this.items` as the last search set it, so Enter then added all 40 cards: in-stock
// ones to the cart, the rest as "Not Available" popups. The handler also listens to the whole page:
// Enter in an amount or on a customer added one more of the card. Wraps on ItemSelector's prototype:
//
// • attach_shortcuts: Enter typed into another field is that field's.
// • render_item_list: `this.items` is always the list on screen.
// • load_items_data: with a search still typed, reload that search instead of the full list.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.posSearchGuard = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	function patch(Cls) {
		if (!Cls || !Cls.prototype || Cls.prototype.__fflSearchGuard) return;
		Cls.prototype.__fflSearchGuard = true;

		var shortcuts = Cls.prototype.attach_shortcuts;
		Cls.prototype.attach_shortcuts = function () {
			var keys = frappe.ui.keys, on = keys.on, self = this;
			keys.on = function (key, handler) {
				return on.call(keys, key, key !== 'enter' ? handler : function (e) {
					var at = e && e.target, search = self.search_field && self.search_field.$input;
					if (at && /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName) && !(search && at === search[0])) return;
					return handler.apply(this, arguments);
				});
			};
			try {
				return shortcuts.apply(this, arguments);
			} finally {
				keys.on = on;
			}
		};

		var render = Cls.prototype.render_item_list;
		Cls.prototype.render_item_list = function (items) {
			this.items = items || [];
			return render.apply(this, arguments);
		};

		var load = Cls.prototype.load_items_data;
		Cls.prototype.load_items_data = function () {
			var term = this.search_field ? this.search_field.get_value() : '';
			var frm = this.events.get_frm();
			if (!term || !this.price_list || !frm || !frm.doc) return load.apply(this, arguments);
			// As ERPNext's own reload does: forget cached results so stock is current.
			this.search_index = {};
			this.cache_epoch = (this.cache_epoch || 0) + 1;
			return this.filter_items({ search_term: term });
		};
	}

	return { patch: patch };
});

(function fflSearchGuardWire() {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	function wire() {
		if (!window.frappe || typeof frappe.provide !== 'function') return;
		frappe.provide('erpnext.PointOfSale');
		if (window.ffl && ffl.installClassHook) ffl.installClassHook(erpnext.PointOfSale, 'ItemSelector', ffl.posSearchGuard.patch);
	}
	if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
	else wire();
})();
