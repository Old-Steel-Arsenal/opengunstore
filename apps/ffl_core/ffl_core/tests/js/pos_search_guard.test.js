'use strict';
// POS item search: `items` follows the list on screen, and a reload keeps the typed search,
// so ERPNext's Enter handler can never click the whole grid.
const test = require('node:test');
const assert = require('node:assert');
const guard = require('../../public/js/pos_search_guard.js');

const FULL = Array.from({ length: 40 }, (_, i) => ({ item_code: 'I' + i }));

// ERPNext's ItemSelector, reduced to the methods that set `items` or draw the grid.
function make(term) {
	class ItemSelector {
		constructor() {
			this.price_list = 'Standard Selling';
			this.search_field = { get_value: () => this.term };
			this.events = { get_frm: () => this.frm };
			this.frm = { doc: {} };
			this.term = term;
			this.onScreen = 0;
			this.searches = [];
		}
		attach_shortcuts() {
			frappe.ui.keys.on('ctrl+i', () => {});
			frappe.ui.keys.on('enter', () => { this.entered = (this.entered || 0) + 1; });
		}
		render_item_list(items) { this.onScreen = (items || []).length; }
		load_items_data() { this.render_item_list(FULL); }
		filter_items({ search_term }) {
			this.searches.push(search_term);
			this.items = [FULL[3]];
			this.render_item_list(this.items);
		}
	}
	guard.patch(ItemSelector);
	return new ItemSelector();
}

test('a full reload over a one-item search leaves items matching the grid', () => {
	const s = make('');
	s.items = [FULL[3]];
	s.load_items_data();
	assert.strictEqual(s.onScreen, 40);
	assert.strictEqual(s.items.length, 40);
});

test('a reload with a search typed repeats the search, with cached results dropped', () => {
	const s = make('i3');
	s.search_index = { x: 1 };
	s.cache_epoch = 2;
	s.load_items_data();
	assert.deepStrictEqual(s.searches, ['i3']);
	assert.strictEqual(s.onScreen, 1);
	assert.strictEqual(s.items.length, 1);
	assert.deepStrictEqual(s.search_index, {});
	assert.strictEqual(s.cache_epoch, 3);
});

test('before the price list or the invoice is ready, ERPNext loads as it was', () => {
	const a = make('i3');
	a.price_list = null;
	a.load_items_data();
	const b = make('i3');
	b.frm = null;
	b.load_items_data();
	assert.deepStrictEqual([a.searches, b.searches, a.items.length, b.items.length], [[], [], 40, 40]);
});

test('an empty answer is an empty list; patching twice wraps once', () => {
	const s = make('');
	s.render_item_list(undefined);
	assert.deepStrictEqual(s.items, []);
	const once = s.constructor.prototype.render_item_list;
	guard.patch(s.constructor);
	assert.strictEqual(s.constructor.prototype.render_item_list, once);
});

test('Enter adds the found item from the search box or a scan, not from another field', () => {
	const handlers = {};
	const on = (key, fn) => { handlers[key] = fn; };
	global.frappe = { ui: { keys: { on } } };
	try {
		const s = make('i3');
		const box = { tagName: 'INPUT' };
		s.search_field.$input = [box];
		s.attach_shortcuts();
		assert.strictEqual(frappe.ui.keys.on, on, 'the wrap is off again');
		assert.ok(handlers['ctrl+i']);
		for (const tagName of ['INPUT', 'TEXTAREA', 'SELECT']) handlers.enter({ target: { tagName } });
		assert.strictEqual(s.entered, undefined);
		handlers.enter({ target: box });
		handlers.enter({ target: { tagName: 'BODY' } });
		assert.strictEqual(s.entered, 2);
	} finally {
		delete global.frappe;
	}
});
