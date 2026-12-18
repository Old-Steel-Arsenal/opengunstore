// Register quick access: the store's own tabs of tiles over ERPNext's item grid
// (server: ffl_core/api/quick_access.py, kept on the POS Profile).
//
// • Selling: a tab shows its tiles; a tile is a real `.item-wrapper`, so ERPNext's own click
//   handler adds it to the cart and the bundle's per-gun price range paints firearm tiles.
//   Typing or scanning in ERPNext's search swaps the tiles for its results; clearing the search
//   brings the tab back. "All items" is ERPNext's list as it was. A store with no tabs shows it.
// • Editing: the pencil. A manager signed in edits at once; anyone else asks a manager for
//   their counter PIN (quick_access.unlock). Drag to reorder, × to remove, + to add (search;
//   membership plans and fees cannot be added), Top sellers fills the tab from the last 30
//   days, a tab's × removes it and clicking the open tab renames it. Done saves for the store.
//
// The ERPNext class is patched through its prototype (ffl.installClassHook), never edited.
// The pure half (moveItem, addItems, stockLabel, isLow, payload, showTiles) is Node-tested.
(function (root, factory) {
	var api = factory();
	if (typeof module === 'object' && module.exports) module.exports = api;
	else { root.ffl = root.ffl || {}; root.ffl.posQuickAccess = api; }
})(typeof self !== 'undefined' ? self : this, function () {
	'use strict';

	var MAX_TILES = 48;   // quick_access.MAX_TILES
	var LOW_STOCK = 5;

	// A copy of `items` with the one at `from` moved to `to`.
	function moveItem(items, from, to) {
		var out = items.slice();
		if (from < 0 || from >= out.length || to < 0 || to >= out.length || from === to) return out;
		var m = out.splice(from, 1)[0];
		out.splice(to, 0, m);
		return out;
	}

	// `items` plus each of `more` not already there (by item_code), up to MAX_TILES.
	function addItems(items, more) {
		var have = {};
		var out = items.slice();
		out.forEach(function (t) { have[t.item_code] = 1; });
		(more || []).forEach(function (t) {
			if (out.length < MAX_TILES && t && t.item_code && !have[t.item_code]) {
				have[t.item_code] = 1;
				out.push(t);
			}
		});
		return out;
	}

	// The tile's stock text: '' for a non-stock item.
	function stockLabel(qty) {
		if (qty == null) return '';
		var n = Math.round(Number(qty) || 0);
		return n > 999 ? (n / 1000).toFixed(1) + 'K' : String(n);
	}

	function isLow(qty) {
		return qty != null && Number(qty) <= LOW_STOCK;
	}

	// What quick_access.save takes.
	function payload(tabs) {
		return (tabs || []).map(function (t) {
			return { name: t.name, items: (t.items || []).map(function (i) { return i.item_code; }) };
		});
	}

	// Tiles or ERPNext's list: tiles on a tab, unless a search is typed (editing ignores the search).
	function showTiles(active, searchTerm, editing) {
		return active >= 0 && (editing || !String(searchTerm || '').trim());
	}

	return { MAX_TILES: MAX_TILES, moveItem: moveItem, addItems: addItems, stockLabel: stockLabel,
		isLow: isLow, payload: payload, showTiles: showTiles };
});

(function fflQuickAccessWire() {
	if (typeof window === 'undefined' || typeof module === 'object') return;
	var api = ffl.posQuickAccess;
	var M = 'ffl_core.api.quick_access.';
	var esc = function (s) { return frappe.utils.escape_html(s == null ? '' : String(s)); };
	var icon = function (d, size) {
		return '<svg width="' + (size || 14) + '" height="' + (size || 14) + '" viewBox="0 0 24 24" fill="none" '
			+ 'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true">' + d + '</svg>';
	};
	var X = '<path d="M18 6 6 18M6 6l12 12"/>';
	var PLUS = '<path d="M12 5v14M5 12h14"/>';
	var PENCIL = '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>';

	var CSS = ''
		+ '.point-of-sale-app > .items-selector.ffl-qa-on > .filter-section > .label{display:none}'
		+ '.point-of-sale-app > .items-selector.ffl-qa-on > .filter-section{display:flex;gap:var(--margin-sm)}'
		+ '.point-of-sale-app > .items-selector.ffl-qa-on > .filter-section > .search-field{flex:1;min-width:0;margin:0}'
		+ '.point-of-sale-app > .items-selector.ffl-qa-on > .filter-section > .item-group-field{flex:0 0 25%}'
		+ '.ffl-qa-bar{display:flex;align-items:center;gap:4px;flex-wrap:wrap;padding:0 var(--padding-lg) var(--padding-sm)}'
		+ '.ffl-qa-tab{position:relative;border:0;background:transparent;color:var(--text-muted);height:30px;padding:0 12px;border-radius:var(--border-radius-md);font-size:var(--text-md);font-weight:500;cursor:pointer}'
		+ '.ffl-qa-tab:hover{background:var(--control-bg)}'
		+ '.ffl-qa-tab.on{background:var(--gray-900);color:#fff}'
		+ '.ffl-qa-tabx{position:absolute;top:-7px;right:-7px;width:18px;height:18px;border-radius:9px;border:1px solid var(--border-color);background:var(--fg-color);color:var(--text-muted);display:flex;align-items:center;justify-content:center;padding:0;cursor:pointer}'
		+ '.ffl-qa-sep{width:1px;height:18px;background:var(--border-color);margin:0 4px}'
		+ '.ffl-qa-grow{flex:1}'
		+ '.ffl-qa-grid{flex:1;min-height:0;overflow-y:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(136px,1fr));grid-auto-rows:92px;gap:10px;padding:var(--padding-sm) var(--padding-lg) var(--padding-lg);align-content:start}'
		+ '.ffl-qa-grid .ffl-qa-tile{position:relative;border-radius:10px;padding:9px 11px;display:flex;flex-direction:column;justify-content:space-between;cursor:pointer;border:1px solid;box-shadow:none;margin:0;height:auto;min-height:0;user-select:none}'
		+ '.ffl-qa-grid .ffl-qa-tile:hover{filter:brightness(.97)}'
		+ '.ffl-qa-grid .ffl-qa-tile:active{transform:translateY(1px)}'
		+ '.ffl-qa-name{font-size:var(--text-md);font-weight:600;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}'
		+ '.ffl-qa-foot{display:flex;justify-content:space-between;align-items:baseline;gap:6px}'
		+ '.ffl-qa-foot .item-rate{font-size:var(--text-md);font-weight:600;color:var(--text-color);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'
		+ '.ffl-qa-stock{font-size:var(--text-xs);color:var(--text-muted);white-space:nowrap}'
		+ '.ffl-qa-stock.low{color:var(--red-600)}'
		+ '.ffl-qa-edit{cursor:grab}'
		+ '.ffl-qa-edit.dragging{opacity:.4}'
		+ '.ffl-qa-x{position:absolute;top:-7px;right:-7px;width:22px;height:22px;border-radius:11px;border:1px solid var(--border-color);background:var(--fg-color);color:var(--text-muted);display:flex;align-items:center;justify-content:center;padding:0;cursor:pointer}'
		+ '.ffl-qa-add{border:1.5px dashed var(--gray-400);background:transparent;border-radius:10px;color:var(--text-muted);display:flex;align-items:center;justify-content:center;cursor:pointer}'
		+ '.ffl-qa-c-amber{background:#fff6e5;border-color:#f6dfb0!important}.ffl-qa-c-amber .ffl-qa-name{color:#7a4b00}'
		+ '.ffl-qa-c-green{background:#eaf7ee;border-color:#c6e8d0!important}.ffl-qa-c-green .ffl-qa-name{color:#166534}'
		+ '.ffl-qa-c-blue{background:#ebf2ff;border-color:#c9dbfb!important}.ffl-qa-c-blue .ffl-qa-name{color:#1e40af}'
		+ '.ffl-qa-c-purple{background:#f3eefe;border-color:#ddd0fb!important}.ffl-qa-c-purple .ffl-qa-name{color:#5b21b6}'
		+ '.ffl-qa-c-teal{background:#e6f6f5;border-color:#bfe5e2!important}.ffl-qa-c-teal .ffl-qa-name{color:#115e59}'
		+ '.ffl-qa-c-pink{background:#fdedf3;border-color:#f6cfdd!important}.ffl-qa-c-pink .ffl-qa-name{color:#9d174d}'
		+ '.ffl-qa-c-gray{background:#f5f5f5;border-color:#e5e5e5!important}.ffl-qa-c-gray .ffl-qa-name{color:#404040}'
		+ '.ffl-qa-dot{width:10px;height:10px;border-radius:3px;border:5px solid;flex:none}'
		+ '.ffl-qa-row{display:flex;align-items:center;gap:10px;padding:8px 2px;border-bottom:1px solid var(--border-color)}'
		+ '.ffl-qa-row.blocked{opacity:.55}'
		+ '.ffl-qa-row .nm{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}'
		+ '.ffl-qa-tag{font-size:var(--text-xs);background:var(--control-bg);border-radius:6px;padding:1px 7px;color:var(--text-muted)}';

	function money(v) { return v == null ? '' : format_currency(v, null, Number(v) % 1 ? 2 : 0); }

	function QuickAccess(sel) {
		this.sel = sel;
		this.tabs = [];
		this.active = -1;
		this.editing = false;
		this.token = null;
		this.canEdit = false;
		this.approvers = [];
		this.mount();
		this.load(true);
	}

	QuickAccess.prototype.mount = function () {
		var me = this;
		if (!document.getElementById('ffl-qa-css')) $('<style id="ffl-qa-css">').text(CSS).appendTo('head');
		this.sel.$component.addClass('ffl-qa-on');
		this.$bar = $('<div class="ffl-qa-bar"></div>').insertAfter(this.sel.$component.find('.filter-section'));
		this.$grid = $('<div class="ffl-qa-grid"></div>').insertAfter(this.$bar).hide();
		this.$bar.on('click', '.ffl-qa-tab[data-t]', function () {
			var t = Number($(this).attr('data-t'));
			if (me.editing && t === me.active && t >= 0) return me.renameTab(t);
			me.active = t;
			if (!me.editing && me.sel.search_field.get_value()) me.sel.set_search_value('');
			me.render();
			if (!me.editing) me.load(false);
		});
		this.$bar.on('click', '.ffl-qa-tabx', function (e) {
			e.stopPropagation();
			var t = Number($(this).attr('data-t'));
			me.tabs.splice(t, 1);
			me.active = me.tabs.length ? Math.min(t, me.tabs.length - 1) : -1;
			me.render();
		});
		this.$bar.on('click', '[data-act]', function () { me[$(this).attr('data-act')](); });
		this.$grid.on('click', '.ffl-qa-x', function (e) {
			e.stopPropagation();
			var tab = me.tabs[me.active];
			tab.items.splice(Number($(this).attr('data-i')), 1);
			me.render();
		});
		this.$grid.on('click', '.ffl-qa-add', function () { me.openAdd(); });
		this.$grid.on('dragstart', '.ffl-qa-edit', function (e) {
			me.dragFrom = Number($(this).attr('data-i'));
			$(this).addClass('dragging');
			e.originalEvent.dataTransfer.effectAllowed = 'move';
			e.originalEvent.dataTransfer.setData('text/plain', String(me.dragFrom));
		});
		this.$grid.on('dragend', '.ffl-qa-edit', function () { $(this).removeClass('dragging'); });
		this.$grid.on('dragover', '.ffl-qa-edit', function (e) { e.preventDefault(); });
		this.$grid.on('drop', '.ffl-qa-edit', function (e) {
			e.preventDefault();
			var tab = me.tabs[me.active];
			if (!tab || me.dragFrom == null) return;
			tab.items = api.moveItem(tab.items, me.dragFrom, Number($(this).attr('data-i')));
			me.dragFrom = null;
			me.render();
		});
		this.sel.search_field.$input.on('input', function () { me.render(); });
	};

	QuickAccess.prototype.load = function (first) {
		var me = this;
		return frappe.call({ method: M + 'get', args: { pos_profile: this.sel.pos_profile, token: this.token || undefined } })
			.then(function (r) {
				var m = r.message || {};
				me.canEdit = !!m.can_edit;
				if (!me.canEdit) me.token = null;
				if (me.editing) return;
				me.tabs = m.tabs || [];
				me.approvers = m.approvers || [];
				if (first || me.active >= me.tabs.length) me.active = me.tabs.length ? 0 : -1;
				me.render();
			});
	};

	QuickAccess.prototype.render = function () {
		var me = this;
		var tiles = api.showTiles(this.active, this.sel.search_field.get_value(), this.editing);
		var bar = this.tabs.map(function (t, i) {
			return '<button class="ffl-qa-tab' + (i === me.active && tiles ? ' on' : '') + '" data-t="' + i + '">' + esc(t.name)
				+ (me.editing ? '<span class="ffl-qa-tabx" role="button" aria-label="' + esc(__('Remove tab')) + '" data-t="' + i + '">' + icon(X, 9) + '</span>' : '')
				+ '</button>';
		}).join('');
		if (this.editing) {
			bar += '<button class="ffl-qa-tab" data-act="addTab">' + icon(PLUS, 13) + ' ' + esc(__('Tab')) + '</button>'
				+ '<div class="ffl-qa-grow"></div>'
				+ (this.active >= 0 ? '<button class="btn btn-default btn-sm" data-act="fillTop">' + esc(__('Top sellers')) + '</button>' : '')
				+ '<button class="btn btn-default btn-sm" data-act="cancelEdit">' + esc(__('Cancel')) + '</button>'
				+ '<button class="btn btn-primary btn-sm" data-act="saveEdit">' + esc(__('Done')) + '</button>';
		} else {
			bar += (this.tabs.length ? '<div class="ffl-qa-sep"></div>' : '')
				+ '<button class="ffl-qa-tab' + (this.active < 0 ? ' on' : '') + '" data-t="-1">' + esc(__('All items')) + '</button>'
				+ '<div class="ffl-qa-grow"></div>'
				+ '<button class="btn btn-default btn-sm icon-btn" data-act="startEdit" aria-label="' + esc(__('Edit quick access')) + '" title="' + esc(__('Edit quick access')) + '">' + icon(PENCIL, 14) + '</button>';
		}
		this.$bar.html(bar);

		this.$grid.toggle(tiles);
		this.sel.$items_container.toggle(!tiles);
		this.sel.$component.find('.item-group-field').toggle(!tiles);
		this.sel.$component.find('.search-field').toggle(!this.editing);
		if (!tiles) return;
		var tab = this.tabs[this.active] || { items: [] };
		var html = tab.items.map(function (t, i) {
			var stock = api.stockLabel(t.actual_qty);
			var inner = '<div class="ffl-qa-name">' + esc(t.item_name) + '</div><div class="ffl-qa-foot">'
				+ '<span class="item-rate">' + esc(money(t.rate)) + '</span>'
				+ '<span class="ffl-qa-stock' + (api.isLow(t.actual_qty) ? ' low' : '') + '">' + esc(stock) + '</span></div>';
			if (me.editing) {
				return '<div class="ffl-qa-tile ffl-qa-edit ffl-qa-c-' + esc(t.color) + '" draggable="true" data-i="' + i + '">' + inner
					+ '<button class="ffl-qa-x" data-i="' + i + '" aria-label="' + esc(__('Remove')) + '">' + icon(X, 10) + '</button></div>';
			}
			return '<div class="item-wrapper ffl-qa-tile ffl-qa-c-' + esc(t.color) + '" role="button" tabindex="0"'
				+ ' data-item-code="' + esc(t.item_code) + '" data-uom="' + esc(t.uom) + '" data-stock-uom="' + esc(t.uom) + '"'
				+ ' data-rate="' + esc(t.rate || 0) + '" title="' + esc(t.item_name) + '">' + inner + '</div>';
		}).join('');
		if (this.editing && tab.items.length < api.MAX_TILES) {
			html += '<button class="ffl-qa-add" aria-label="' + esc(__('Add')) + '">' + icon(PLUS, 22) + '</button>';
		}
		this.$grid.html(html);
	};

	QuickAccess.prototype.startEdit = function () {
		var me = this;
		var go = function () {
			me.saved = JSON.parse(JSON.stringify(me.tabs));
			me.editing = true;
			if (me.sel.search_field.get_value()) me.sel.set_search_value('');
			if (!me.tabs.length) return me.addTab();
			if (me.active < 0) me.active = 0;
			me.render();
		};
		// The unlock lasts 15 minutes and belongs to whoever took it: ask the server, not memory.
		this.load(false).then(function () {
			if (me.canEdit) return go();
			me.unlock().then(function (ok) { if (ok) go(); });
		});
	};

	QuickAccess.prototype.unlock = function () {
		var me = this;
		return this.askPin().then(function (token) {
			if (!token) return false;
			me.token = token;
			me.canEdit = true;
			return true;
		});
	};

	QuickAccess.prototype.cancelEdit = function () {
		this.tabs = this.saved || [];
		this.editing = false;
		if (this.active >= this.tabs.length) this.active = this.tabs.length ? 0 : -1;
		this.render();
	};

	QuickAccess.prototype.saveEdit = function () {
		var me = this;
		return frappe.call({ method: M + 'save', freeze: true,
			args: { pos_profile: this.sel.pos_profile, tabs: api.payload(this.tabs), token: this.token || undefined },
			error: function (r) {
				// The unlock ran out mid-edit: keep the edits, ask for the PIN again, save.
				if (r && r.exc_type === 'PermissionError') {
					me.token = null;
					me.canEdit = false;
					me.unlock().then(function (ok) { if (ok) me.saveEdit(); });
				}
			} })
			.then(function (r) {
				if (!r || !r.message) return;
				var m = r.message || {};
				me.editing = false;
				me.tabs = m.tabs || [];
				if (me.active >= me.tabs.length) me.active = me.tabs.length ? 0 : -1;
				me.render();
			});
	};

	QuickAccess.prototype.addTab = function () {
		var me = this;
		frappe.prompt({ fieldname: 'name', fieldtype: 'Data', label: __('Tab name'), reqd: 1 }, function (v) {
			me.tabs.push({ name: v.name, items: [] });
			me.active = me.tabs.length - 1;
			me.render();
		}, __('New tab'), __('Add'));
		if (!me.tabs.length) me.render();
	};

	QuickAccess.prototype.renameTab = function (t) {
		var me = this;
		frappe.prompt({ fieldname: 'name', fieldtype: 'Data', label: __('Tab name'), reqd: 1, default: this.tabs[t].name },
			function (v) { me.tabs[t].name = v.name; me.render(); }, __('Rename tab'), __('Save'));
	};

	QuickAccess.prototype.fillTop = function () {
		var me = this;
		frappe.call({ method: M + 'top_sellers', freeze: true, args: { pos_profile: this.sel.pos_profile } })
			.then(function (r) {
				var tab = me.tabs[me.active];
				if (!tab) return;
				var before = tab.items.length;
				tab.items = api.addItems(tab.items, r.message || []);
				if (tab.items.length === before) frappe.show_alert({ message: __('Nothing new to add.'), indicator: 'orange' });
				me.render();
			});
	};

	QuickAccess.prototype.openAdd = function () {
		var me = this;
		var tab = this.tabs[this.active];
		if (!tab) return;
		var rows = [];
		var d = new frappe.ui.Dialog({
			title: __('Add to {0}', [esc(tab.name)]),
			fields: [
				{ fieldtype: 'Data', fieldname: 'txt', label: __('Item') },
				{ fieldtype: 'HTML', fieldname: 'list' },
			],
		});
		var draw = function () {
			var have = {};
			tab.items.forEach(function (t) { have[t.item_code] = 1; });
			d.fields_dict.list.$wrapper.html('<div style="max-height:420px;overflow:auto">' + rows.map(function (r, i) {
				var added = have[r.item_code];
				var tag = r.blocked ? __('Membership') : '';
				return '<div class="ffl-qa-row' + (r.blocked ? ' blocked' : '') + '">'
					+ '<span class="ffl-qa-dot ffl-qa-c-' + esc(r.color) + '"></span>'
					+ '<span class="nm">' + esc(r.item_name) + '</span>'
					+ (tag ? '<span class="ffl-qa-tag">' + esc(tag) + '</span>' : '')
					+ '<span class="text-muted" style="width:84px;text-align:right">' + esc(money(r.rate)) + '</span>'
					+ '<button class="btn btn-xs ' + (added || r.blocked ? 'btn-default' : 'btn-primary') + '" data-i="' + i + '"'
					+ (added || r.blocked ? ' disabled' : '') + ' style="width:64px">' + esc(added ? __('Added') : __('Add')) + '</button></div>';
			}).join('') + '</div>');
		};
		var find = function () {
			frappe.call({ method: M + 'search', args: { pos_profile: me.sel.pos_profile, txt: d.get_value('txt') || '' } })
				.then(function (r) { rows = r.message || []; draw(); });
		};
		var timer;
		d.fields_dict.txt.$input.on('input', function () { clearTimeout(timer); timer = setTimeout(find, 250); });
		d.fields_dict.list.$wrapper.on('click', 'button[data-i]', function () {
			var r = rows[Number($(this).attr('data-i'))];
			if (!r || r.blocked || tab.items.length >= api.MAX_TILES) return;
			frappe.call({ method: M + 'get_tiles', args: { pos_profile: me.sel.pos_profile, item_codes: [r.item_code] } })
				.then(function (res) {
					tab.items = api.addItems(tab.items, res.message || []);
					draw();
					me.render();
				});
		});
		d.show();
		find();
		setTimeout(function () { d.fields_dict.txt.set_focus(); }, 300);
	};

	// The manager's PIN (or password) → an unlock token, or null when cancelled.
	QuickAccess.prototype.askPin = function () {
		var me = this;
		return new Promise(function (resolve) {
			var done = false;
			var usePassword = false;
			var byUser = {};
			me.approvers.forEach(function (u) { byUser[u.user] = u; });
			var d = new frappe.ui.Dialog({
				title: __('Manager PIN'),
				fields: [
					{ fieldtype: 'Select', fieldname: 'approver', label: __('Manager'), reqd: 1,
						options: [{ value: '', label: '' }].concat(me.approvers.map(function (u) { return { value: u.user, label: u.full_name }; })),
						change: function () { mode(); } },
					{ fieldtype: 'Password', fieldname: 'secret', label: __('PIN') },
					{ fieldtype: 'HTML', fieldname: 'switch' },
					{ fieldtype: 'HTML', fieldname: 'err' },
				],
				primary_action_label: __('Unlock'),
				primary_action: function (v) {
					var m = currentMode();
					if (!v.approver || !v.secret) return error(__('Pick the manager and type the {0}.', [m === 'pin' ? __('PIN') : __('password')]));
					error('');
					var args = { pos_profile: me.sel.pos_profile, approver: v.approver };
					args[m === 'pin' ? 'pin' : 'password'] = v.secret;
					d.get_primary_btn().prop('disabled', true);
					ffl.staffSwitch.post(M + 'unlock', args, __('That PIN is not right.'))
						.then(function (body) { done = true; d.hide(); resolve(body.message.token); },
							function (err) { d.set_value('secret', ''); error(err.message); })
						.finally(function () { d.get_primary_btn().prop('disabled', false); });
				},
			});
			function currentMode() { return ffl.staffSwitch.authMode(byUser[d.get_value('approver')], usePassword); }
			function mode() {
				d.fields_dict.secret.set_label(currentMode() === 'pin' ? __('PIN') : __('Password'));
				var u = byUser[d.get_value('approver')];
				d.fields_dict.switch.$wrapper.html(u && u.has_pin && !u.pin_off
					? '<a href="#" class="small ffl-qa-switch">' + esc(usePassword ? __('Use PIN instead') : __('Use password instead')) + '</a>' : '');
				d.fields_dict.switch.$wrapper.find('.ffl-qa-switch').on('click', function (e) {
					e.preventDefault();
					usePassword = !usePassword;
					d.set_value('secret', '');
					mode();
				});
			}
			function error(text) {
				d.fields_dict.err.$wrapper.html(text ? '<div class="text-danger small">' + esc(text) + '</div>' : '');
			}
			if (d.fields_dict.secret.$input) d.fields_dict.secret.$input.attr({ autocomplete: 'off', inputmode: 'numeric' });
			d.onhide = function () { if (!done) resolve(null); };
			mode();
			d.show();
		});
	};

	function patch(Cls) {
		if (!Cls || !Cls.prototype || Cls.prototype.__fflQuickAccess) return;
		Cls.prototype.__fflQuickAccess = true;
		var orig = Cls.prototype.inti_component;
		Cls.prototype.inti_component = function () {
			var out = orig.apply(this, arguments);
			try { this.ffl_quick_access = new QuickAccess(this); } catch (e) { console.error('ffl quick access', e); }
			return out;
		};
	}

	function wire() {
		if (!window.frappe || typeof frappe.provide !== 'function') return;
		frappe.provide('erpnext.PointOfSale');
		if (window.ffl && ffl.installClassHook) ffl.installClassHook(erpnext.PointOfSale, 'ItemSelector', patch);
	}
	if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
	else wire();
})();
