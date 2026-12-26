// Marketing Contact list: a coloured status and, until someone picks another view, Subscribed contacts only.
// Ticked contacts get Add tag, Remove tag and Unsubscribe (ffl_core.api.marketing, the server loops); a manager
// renames, merges or deletes a whole tag with Manage tags; a tag
// column beside the list counts contacts per tag and filters by one, exactly: Frappe's own tag filter is a
// LIKE on _user_tags, where "gun" would also find "gunsmith".
(function () {
	'use strict';

	var API = 'ffl_core.api.marketing.';
	var MANAGER_ROLES = ['Sales Manager', 'System Manager'];
	var MARKETING_ROLES = ['Marketing User'].concat(MANAGER_ROLES);
	var SUPPRESSED = ['Unsubscribed', 'Bounced', 'Complained'];
	var TOP_TAGS = 8;
	var NAMED = 3;   // an unsubscribe confirmation names up to this many people, then counts them
	var esc = function (value) { return frappe.utils.escape_html(String(value == null ? '' : value)); };

	function hasAny(roles) {
		return roles.some(function (role) { return frappe.user.has_role(role); });
	}

	function tagsOf(row) {
		return (row._user_tags || '').split(',').filter(Boolean);
	}

	function personName(row) {
		return [row.first_name, row.last_name].filter(Boolean).join(' ') || row.name;
	}

	function contacts(n) { return ffl.count(n, 'contact', 'contacts'); }

	function joinNames(names) {
		if (names.length < 2) return names.join('');
		return __('{0} and {1}', [names.slice(0, -1).join(', '), names[names.length - 1]]);
	}

	function checked(listview) {
		var rows = listview.get_checked_items();
		if (!rows.length) frappe.show_alert({ message: __('Tick one or more contacts first.'), indicator: 'orange' });
		return rows;
	}

	function done(listview) {
		listview.clear_checked_items();
		listview.refresh();
		loadTags(listview);
	}

	// ── tags ───────────────────────────────────────────────────────────────────────────────────────────

	// anyTag: a tag that is not among the options is kept as typed (Desk's control empties it otherwise)
	function tagPrompt(listview, title, button, options, call, anyTag) {
		frappe.prompt([{
			fieldname: 'tag', fieldtype: 'Autocomplete', label: __('Tag'), reqd: 1, options: options,
			ignore_validation: anyTag ? 1 : 0,
		}], function (values) {
			call((values.tag || '').trim());
		}, title, button);
	}

	function addTag(listview) {
		var rows = checked(listview);
		if (!rows.length) return;
		var known = (listview.mkt_tags || []).map(function (t) { return t.tag; });
		tagPrompt(listview, __('Add a tag to {0}', [contacts(rows.length)]), __('Add tag'), known, function (tag) {
			frappe.call({
				method: API + 'tag_contacts', freeze: true,
				args: { contacts: rows.map(function (r) { return r.name; }), add: [tag] },
				callback: function (r) {
					frappe.show_alert({ message: __('{0} tagged {1}', [(r.message.added || {})[tag] || 0, tag]), indicator: 'green' });
					done(listview);
				},
			});
		}, true);
	}

	function removeTag(listview) {
		var rows = checked(listview);
		if (!rows.length) return;
		var theirs = [];
		rows.forEach(function (r) { tagsOf(r).forEach(function (t) { if (theirs.indexOf(t) === -1) theirs.push(t); }); });
		if (!theirs.length) {
			frappe.show_alert({ message: __('None of them has a tag.'), indicator: 'orange' });
			return;
		}
		tagPrompt(listview, __('Remove a tag from {0}', [contacts(rows.length)]), __('Remove tag'), theirs.sort(), function (tag) {
			frappe.call({
				method: API + 'tag_contacts', freeze: true,
				args: { contacts: rows.map(function (r) { return r.name; }), remove: [tag] },
				callback: function (r) {
					frappe.show_alert({ message: __('{0} untagged {1}', [(r.message.removed || {})[tag] || 0, tag]), indicator: 'green' });
					done(listview);
				},
			});
		});
	}

	// A whole tag, on every contact at once (ffl_core.api.marketing.manage_tag): Rename becomes Merge when the
	// new name is a tag already.
	function manageTags(listview) {
		var known = (listview.mkt_tags || []).map(function (t) { return t.tag; });
		var count = function (tag) {
			var hit = (listview.mkt_tags || []).filter(function (t) { return t.tag === tag; })[0];
			return hit ? hit.contacts : 0;
		};
		var d = new frappe.ui.Dialog({
			title: __('Manage tags'),
			fields: [
				{ fieldname: 'tag', fieldtype: 'Autocomplete', label: __('Tag'), reqd: 1, options: known,
					'default': listview.mkt_tag || '' },
				{ fieldname: 'to', fieldtype: 'Autocomplete', label: __('New name'), options: known, ignore_validation: 1,
					onchange: function () { label(); } },
			],
			primary_action_label: __('Rename'),
			primary_action: function (values) {
				var tag = (values.tag || '').trim(), to = (values.to || '').trim();
				if (!to) {
					frappe.show_alert({ message: __('Type the new name.'), indicator: 'orange' });
					return;
				}
				var merge = known.indexOf(to) !== -1;
				var question = merge
					? __('Merge {0} into {1} on {2}?', [esc(tag), esc(to), contacts(count(tag))])
					: __('Rename {0} to {1} on {2}?', [esc(tag), esc(to), contacts(count(tag))]);
				frappe.confirm(question, function () { run(tag, to); });
			},
			secondary_action_label: __('Delete'),
			secondary_action: function () {
				var tag = (d.get_value('tag') || '').trim();
				if (!tag) return;
				frappe.confirm(__('Delete {0} from {1}?', [esc(tag), contacts(count(tag))]), function () { run(tag, null); });
			},
		});
		function label() {
			var to = (d.get_value('to') || '').trim();
			d.set_primary_action(known.indexOf(to) !== -1 ? __('Merge') : __('Rename'), d.primary_action);
		}
		function run(tag, to) {
			frappe.call({
				method: API + 'manage_tag', freeze: true, args: to ? { tag: tag, to: to } : { tag: tag },
				callback: function (r) {
					var m = r.message;
					frappe.show_alert({ message: m.to ? __('{0} is now {1} on {2}', [esc(m.tag), esc(m.to), contacts(m.contacts)])
						: __('{0} deleted from {1}', [esc(m.tag), contacts(m.contacts)]), indicator: 'green' });
					d.hide();
					if (listview.mkt_tag === m.tag || listview.mkt_tag === m.to) {
						listview.mkt_tag = null;
						listview.mkt_members = null;
					}
					done(listview);
				},
			});
		}
		d.show();
	}

	// ── unsubscribe ────────────────────────────────────────────────────────────────────────────────────

	function unsubscribe(listview) {
		var rows = checked(listview);
		if (!rows.length) return;
		var live = rows.filter(function (r) { return SUPPRESSED.indexOf(r.status) === -1; });
		if (!live.length) {
			frappe.show_alert({ message: __('They already get no marketing email.'), indicator: 'orange' });
			return;
		}
		var who = live.length <= NAMED
			? joinNames(live.map(function (r) { return esc(personName(r)); }))
			: contacts(live.length);
		frappe.confirm(__('Unsubscribe {0}? Only a manager can resubscribe them.', [who]), function () {
			frappe.call({
				method: API + 'unsubscribe_contacts', freeze: true,
				args: { contacts: live.map(function (r) { return r.name; }) },
				callback: function (r) {
					frappe.show_alert({ message: __('{0} unsubscribed', [r.message.unsubscribed]), indicator: 'green' });
					done(listview);
				},
			});
		}, null, __('Unsubscribe {0}', [live.length]), __('Cancel'));
	}

	// ── the tag column ─────────────────────────────────────────────────────────────────────────────────

	function panel(listview) {
		var $side = listview.page.wrapper.find('.layout-side-section');
		var $panel = $side.find('.mkt-tags');
		if (!$panel.length) {
			$panel = $('<nav class="mkt-tags" aria-label="' + esc(__('Tags')) + '"></nav>').appendTo($side);
			$side.removeClass('hide hidden').css('display', 'block');
			$panel.on('click', '.mkt-tag', function (e) {
				e.preventDefault();
				pickTag(listview, $(this).attr('data-tag'));
			});
			$panel.on('click', '.mkt-all-tags', function (e) {
				e.preventDefault();
				allTags(listview);
			});
		}
		return $panel;
	}

	function tagRow(t, on) {
		return '<a href="#" class="mkt-tag' + (on ? ' mkt-on' : '') + '" data-tag="' + esc(t.tag) + '" title="' + esc(t.tag) + '"'
			+ (on ? ' aria-current="true"' : '') + '><span class="ellipsis">' + esc(t.tag) + '</span><span class="mkt-n">'
			+ esc(format_number(t.contacts, null, 0)) + '</span></a>';
	}

	function drawTags(listview) {
		var all = listview.mkt_tags || [];
		var top = all.slice(0, TOP_TAGS);
		var current = listview.mkt_tag;
		if (current && !top.some(function (t) { return t.tag === current; })) {
			var picked = all.filter(function (t) { return t.tag === current; })[0];
			if (picked) top.push(picked);
		}
		var html = '<div class="mkt-head">' + esc(__('Tags')) + '</div>'
			+ top.map(function (t) { return tagRow(t, t.tag === current); }).join('');
		if (all.length > TOP_TAGS) {
			html += '<a href="#" class="mkt-all-tags">' + esc(__('All {0} tags', [all.length])) + '</a>';
		}
		panel(listview).html(html);
	}

	function loadTags(listview) {
		frappe.call({ method: API + 'tag_counts', type: 'GET' }).then(function (r) {
			listview.mkt_tags = r.message || [];
			drawTags(listview);
		});
	}

	function allTags(listview) {
		var d = new frappe.ui.Dialog({ title: __('Tags'), fields: [{ fieldname: 'list', fieldtype: 'HTML' }] });
		var $list = d.fields_dict.list.$wrapper.addClass('mkt-tags mkt-tags-all');
		$list.html((listview.mkt_tags || []).map(function (t) { return tagRow(t, t.tag === listview.mkt_tag); }).join(''));
		$list.on('click', '.mkt-tag', function (e) {
			e.preventDefault();
			d.hide();
			pickTag(listview, $(this).attr('data-tag'));
		});
		d.show();
	}

	// Picking the tag that is on clears it. The list and its count are filtered on the exact members
	// (ffl_core.api.marketing.tagged); the filter is not one of the filter bar's.
	function pickTag(listview, tag) {
		if (!tag || tag === listview.mkt_tag) {
			listview.mkt_tag = null;
			listview.mkt_members = null;
			drawTags(listview);
			listview.refresh();
			return;
		}
		frappe.call({ method: API + 'tagged', type: 'GET', args: { tag: tag } }).then(function (r) {
			listview.mkt_tag = tag;
			listview.mkt_members = (r.message && r.message.contacts) || [];
			drawTags(listview);
			listview.refresh();
		});
	}

	function filterByTag(listview) {
		var own = listview.get_filters_for_args;
		listview.get_filters_for_args = function () {
			var filters = own.apply(listview, arguments);
			if (listview.mkt_tag) {
				// An empty list would read as "no filter": nobody has an empty name.
				filters.push([listview.doctype, 'name', 'in', listview.mkt_members.length ? listview.mkt_members : ['']]);
			}
			return filters;
		};
		// Desk writes the list's filters into the address: the members stay out of it (a tag of thousands
		// is an address no server takes, and a reload would bring them back as a filter-bar filter).
		var params = listview.get_search_params;
		listview.get_search_params = function () {
			var tag = listview.mkt_tag;
			listview.mkt_tag = null;
			try { return params.apply(listview, arguments); } finally { listview.mkt_tag = tag; }
		};
		// Desk counts with a GET when it counts up to a bound, the filters in its address: with a tag on, an
		// exact count, which Desk asks for by POST.
		var count = listview.get_count_str;
		listview.get_count_str = function () {
			if (!listview.mkt_tag) return count.apply(listview, arguments);
			var bound = listview.count_upper_bound;
			listview.count_upper_bound = 0;
			return count.apply(listview, arguments).finally(function () { listview.count_upper_bound = bound; });
		};
	}

	// Frappe's own Add Tags needs write on every contact and cannot take a tag off: Add tag / Remove tag
	// replace it here.
	function hideStandardAddTags(listview) {
		var label = __('Add Tags', null, 'Button in list view actions menu');
		listview.page.wrapper.find('.actions-btn-group .dropdown-item').filter(function () {
			return $(this).text().trim() === label;
		}).parent('li').addBack().hide();
	}

	// Desk's own selector for a column's 400px cap, so that a cap set here is the one that counts.
	var COL = '.mkt-contact-list .layout-main-section-wrapper:not(.disable-scrolling) .frappe-list .result-container .result .level-left .list-row-col';

	function style() {
		if (document.getElementById('mkt-contact-list-style')) return;
		$('<style id="mkt-contact-list-style">'
			+ '.mkt-tags{padding:4px 12px 12px 8px;max-width:240px}'
			+ '.mkt-tags .mkt-head{color:var(--text-muted);font-size:var(--text-sm);padding:6px 8px}'
			+ '.mkt-tags .mkt-tag{display:flex;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:var(--border-radius);color:var(--text-color)}'
			+ '.mkt-tags .mkt-tag:hover{background:var(--subtle-fg);text-decoration:none}'
			+ '.mkt-tags .mkt-tag.mkt-on{background:var(--subtle-accent);font-weight:500}'
			+ '.mkt-tags .mkt-n{color:var(--text-muted);font-variant-numeric:tabular-nums}'
			+ '.mkt-tags .mkt-all-tags{display:block;padding:7px 8px;color:var(--text-muted);text-decoration:underline}'
			+ '.mkt-tags-all{max-height:60vh;overflow:auto;max-width:none}'
			+ '.mkt-contact-list .layout-side-section{flex:0 0 220px!important;width:220px!important;min-width:0!important;max-width:220px!important;padding-right:0}'
			// Beside the tags the list takes the room that is left: Desk's own minimum pushed it past the window's edge.
			+ '.mkt-contact-list .layout-main-section-wrapper{min-width:0}'
			+ '.mkt-contact-list .list-row-col.list-subject{flex:2.2}'
			// Desk sizes the other columns in pixels and lets the list grow to its widest row, so the tags get a width of
			// their own: one long tag would otherwise widen every row and push the last columns out of view.
			+ '.mkt-contact-list .list-row-col.tag-col{flex:0 0 180px;width:180px;display:flex;flex-wrap:wrap;gap:2px 4px;white-space:normal}'
			+ '.mkt-contact-list .tag-col .tag-pill{display:inline-block;width:auto;max-width:100%;margin:0}'
			+ '.mkt-contact-list .tag-col .tag-pill{background:var(--subtle-fg)!important;color:var(--text-color)!important}'
			// A Desk list is as wide as its widest text and scrolls sideways when that is more than the window has: a
			// long address or name is enough. So each column is capped at its share of the room beside the tags and the
			// right side (the numbers are the app sidebar, the tag panel, the paddings, the right side, the tag column
			// and the gaps), and a window with too little room shows fewer columns: under 1440px no last name and
			// source, under 1240px no tag panel, under 992px the address and the status alone.
			+ COL + ':not(.tag-col){max-width:calc((100vw - 1043px) / 5.2)}'
			+ COL + '[data-fieldname="email"]{max-width:calc((100vw - 1043px) * 2.2 / 5.2)}'
			+ '@media (max-width:1439px){' + COL + '[data-fieldname="last_name"],' + COL + '[data-fieldname="source"]{display:none!important}'
			+ COL + ':not(.tag-col){max-width:calc((100vw - 1013px) / 3.2)}'
			+ COL + '[data-fieldname="email"]{max-width:calc((100vw - 1013px) * 2.2 / 3.2)}}'
			+ '@media (max-width:1239px){.mkt-contact-list .layout-side-section{display:none!important}'
			+ COL + ':not(.tag-col){max-width:calc((100vw - 793px) / 3.2)}'
			+ COL + '[data-fieldname="email"]{max-width:calc((100vw - 793px) * 2.2 / 3.2)}}'
			+ '@media (max-width:991px){' + COL + '.tag-col,' + COL + '[data-fieldname="first_name"]{display:none!important}'
			+ COL + '[data-fieldname="email"]{max-width:calc(100vw - 583px)}'
			// (Desk keeps the left at 80% of the row, which is more than is left beside the right side here)
			+ '.mkt-contact-list .frappe-list .list-row-head .level-left,.mkt-contact-list .frappe-list .list-row .level-left{min-width:0}}'
			+ COL + '[data-fieldname^="status"]{max-width:110px}'
			+ '</style>').appendTo(document.head);
	}

	frappe.listview_settings['Marketing Contact'] = {
		add_fields: ['status', 'first_name', 'last_name', '_user_tags'],
		filters: [['status', '=', 'Subscribed']],
		hide_name_column: true,
		get_indicator: function (doc) {
			var colours = {
				'Subscribed': 'green',
				'Not Subscribed': 'gray',
				'Unsubscribed': 'orange',
				'Bounced': 'red',
				'Complained': 'red',
			};
			return [__(doc.status), colours[doc.status] || 'gray', 'status,=,' + doc.status];
		},
		onload: function (listview) {
			style();
			listview.page.wrapper.addClass('mkt-contact-list');
			listview.page.set_title(__('Marketing contacts'));
			listview.setup_tag_visibility = function () { listview.tags_shown = true; };
			listview.tags_shown = true;
			filterByTag(listview);
			if (hasAny(MANAGER_ROLES)) {
				listview.page.add_inner_button(__('Import'), function () { frappe.set_route('Form', 'Marketing Import'); });
				listview.page.add_inner_button(__('Manage tags'), function () { manageTags(listview); });
			}
			if (hasAny(MARKETING_ROLES)) {
				listview.page.add_actions_menu_item(__('Add tag'), function () { addTag(listview); }, false);
				listview.page.add_actions_menu_item(__('Remove tag'), function () { removeTag(listview); }, false);
				listview.page.add_actions_menu_item(__('Unsubscribe'), function () { unsubscribe(listview); }, false);
			}
			hideStandardAddTags(listview);
			loadTags(listview);
		},
		refresh: function (listview) {
			listview.page.wrapper.find('.tag-col').removeClass('hide');
			hideStandardAddTags(listview);
		},
	};
})();
