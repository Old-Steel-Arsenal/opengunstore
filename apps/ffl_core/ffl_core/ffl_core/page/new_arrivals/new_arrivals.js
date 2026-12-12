// New arrivals — the products the website listed that no new-arrivals campaign has announced yet.
// Staff tick up to eight, name a coupon if there is one, and Create campaign makes a draft Marketing
// Campaign from them; previewing and sending happen on the campaign. Clear all takes everything off.
//
// What each product looks like, and whether it can still be announced, is the website's answer
// (ffl_core.api.marketing_arrivals.overview asks it on every load). When it does not answer, the cards
// keep what it last said and no campaign can be made.
//
// The functions below are a PURE KERNEL (no DOM, no frappe, no __()), unit-tested under Node in
// tests/js/new_arrivals.test.js. The `narr` prefix keeps them clear of the other desk pages.

const NARR_TEXTS = { title: 'Name', subject: 'Subject', headline: 'Headline' };
const NARR_CHIPS = { out_of_stock: 'Sold', unpublished: 'Unpublished', dropship: 'Drop-ship', missing: 'Deleted' };

function narrEsc(text) {
	return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => (
		{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// Only a product the website says can be announced can be ticked.
function narrSelectable(product) {
	return product.state === 'listable';
}

// The chip on a card that cannot be ticked ('' when it can, or when the website was never asked).
function narrChip(product) {
	return NARR_CHIPS[product.state] || '';
}

// The picks after a click on `id`: unticked when it was ticked; ticked when it can be and there is room.
function narrToggle(picked, id, products, max) {
	if (picked.includes(id)) return picked.filter((p) => p !== id);
	const product = products.find((p) => p.id === id);
	if (!product || !narrSelectable(product) || picked.length >= max) return picked;
	return picked.concat([id]);
}

// The picks after a reload: the ones the server offers until staff change them (`picked` is null),
// then theirs, without what is gone or can no longer be announced.
function narrKeep(picked, view) {
	if (picked === null) return view.picked.slice();
	const ok = new Set(view.products.filter(narrSelectable).map((p) => p.id));
	return picked.filter((id) => ok.has(id)).slice(0, view.max);
}

// Whether Create campaign can be pressed.
function narrCanCreate(view, picked) {
	return Boolean(view.can_create && view.answered && !view.coupon_error
		&& picked.length >= 1 && picked.length <= view.max);
}

// "2026-12-05 14:03:11" -> "Dec 5"
function narrDay(text) {
	const m = /(\d{4})-(\d{2})-(\d{2})/.exec(String(text || ''));
	if (!m) return '';
	return `${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][Number(m[2]) - 1]} ${Number(m[3])}`;
}

// "2026-12-09 14:40:11" -> "2:40 PM"
function narrTime(text) {
	const m = /[ T](\d{2}):(\d{2})/.exec(String(text || ''));
	if (!m) return '';
	const h = Number(m[1]);
	return `${h % 12 || 12}:${m[2]} ${h < 12 ? 'AM' : 'PM'}`;
}

if (typeof frappe !== 'undefined') {
	frappe.pages['new-arrivals'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Featured products'), single_column: true });
		$('<style>').text(`
			.narr { padding: 0 15px 32px 17px; container-type: inline-size; }
			.narr-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px 16px; margin: 4px 0 14px; }
			.narr-count { font-weight: 600; }
			.narr-checked { color: var(--text-muted); }
			.narr-bar { border-radius: 8px; padding: 9px 12px; margin-bottom: 12px; background: var(--bg-orange); color: var(--text-on-orange); }
			.narr-cols { display: flex; flex-wrap: wrap; gap: 24px; align-items: flex-start; }
			.narr-grid { flex: 999 1 380px; min-width: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 12px; }
			.narr-card { position: relative; margin: 0; padding: 10px; border: 1px solid var(--text-color); border-radius: 10px; font-weight: normal; cursor: pointer; background: var(--card-bg); }
			.narr-card.is-out { border: 1px dashed var(--border-color); color: var(--text-muted); cursor: default; }
			.narr-card input { position: absolute; top: 18px; left: 18px; margin: 0; z-index: 1; }
			.narr-card:focus-within { outline: 2px solid var(--primary); outline-offset: 2px; }
			.narr-photo { aspect-ratio: 4 / 3; border-radius: 6px; background: var(--subtle-fg) center / cover no-repeat; }
			.narr-card.is-out .narr-photo { opacity: .45; }
			.narr-name { font-weight: 500; margin-top: 8px; overflow-wrap: anywhere; }
			.narr-line { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 8px; color: var(--text-muted); }
			.narr-line span + span { white-space: nowrap; margin-left: auto; }
			.narr-side { flex: 1 1 260px; max-width: 320px; min-width: 0; overflow-wrap: break-word; display: flex; flex-direction: column; gap: 16px; padding: 14px 16px; border: 1px solid var(--border-color); border-radius: 10px; }
			.narr-picked b { font-size: 22px; font-weight: 600; }
			.narr-row { display: flex; justify-content: space-between; gap: 12px; }
			.narr-side label { font-size: 12px; color: var(--text-muted); margin-bottom: 4px; }
			.narr-side table { width: 100%; }
			.narr-side th { font-weight: normal; color: var(--text-muted); font-size: 12px; padding-bottom: 4px; }
			.narr-side td:last-child, .narr-side th:last-child { text-align: right; white-space: nowrap; padding-left: 8px; }
			.narr-error { color: var(--text-on-red); margin-top: 4px; }
			.narr-empty { flex: 999 1 520px; padding: 64px 0; text-align: center; color: var(--text-muted); }
			/* too narrow for the cards and the panel side by side (380 + 24 + 260): the panel goes first, not under every card */
			@container (max-width: 663px) { .narr-side { order: -1; flex-basis: 100%; max-width: none; } }
		`).appendTo(page.body);
		const $body = $('<div class="narr"></div>').appendTo(page.body);
		// mine: the picks once staff changed them (null: whatever the server offers); picked: what is ticked now.
		// title, subject, headline: as staff typed them (empty: the defaults the recipients call names).
		const state = { view: null, mine: null, picked: [], coupon: '', title: '', subject: '', headline: '', people: null, loads: 0 };
		page.set_secondary_action(__('Refresh'), () => load());

		function load() {
			const mine = ++state.loads;
			return frappe.call({
				method: 'ffl_core.api.marketing_arrivals.overview', type: 'GET', args: { coupon: state.coupon },
				freeze: state.view !== null,
			}).then((r) => {
				if (mine !== state.loads) return;
				state.view = r.message;
				state.picked = narrKeep(state.mine, state.view);
				render();
				count();
			});
		}

		function count() {
			const mine = state.loads;
			if (!state.view.products.length) return;
			frappe.call({
				method: 'ffl_core.api.marketing_arrivals.recipients', type: 'GET',
				args: { product_ids: JSON.stringify(state.picked) },
			}).then((r) => {
				if (mine !== state.loads) return;
				state.people = r.message;
				render_side();
			});
		}

		function card(p) {
			const out = !narrSelectable(p);
			const chip = narrChip(p) || (p.no_coupon ? 'No coupon' : '');
			const checked = state.picked.includes(p.id);
			const full = !checked && state.picked.length >= state.view.max;
			return `<label class="narr-card${out ? ' is-out' : ''}">
				<input type="checkbox" data-id="${p.id}" aria-label="${narrEsc(__('Include {0}', [p.name || '#' + p.id]))}"
					${checked ? 'checked' : ''} ${out || full ? 'disabled' : ''}>
				<div class="narr-photo"${p.image ? ` style="background-image:url('${encodeURI(p.image)}')"` : ''}></div>
				<div class="narr-name">${narrEsc(p.name || '#' + p.id)}</div>
				<div class="narr-line"><span>${narrEsc(p.price_label)}</span>${chip ? `<span>${narrEsc(__(chip))}</span>` : ''}</div>
			</label>`;
		}

		function render() {
			const v = state.view;
			const n = v.products.length;
			const bars = [];
			if (!v.answered) {
				bars.push(__('The website did not answer') + (v.checked_at ? ' · ' + __('last checked {0}', [narrTime(v.checked_at)]) : ''));
			}
			if (v.cannot_send && v.mode !== 'Off') bars.push(v.cannot_send);
			let main;
			if (v.mode === 'Off') {
				main = `<div class="narr-empty">${narrEsc(v.cannot_send || '')}
					<div><a href="/app/marketing-settings">${narrEsc(__('Marketing Settings'))}</a></div></div>`;
			} else if (!n) {
				main = `<div class="narr-empty">${narrEsc(__('Nothing listed since the last campaign'))}</div>`;
			} else {
				main = `<div class="narr-cols"><div class="narr-grid">${v.products.map(card).join('')}</div>
					<div class="narr-side"></div></div>`;
			}
			$body.html(`
				<div class="narr-head">
					<span class="narr-count">${n ? narrEsc(__('{0} listed since {1}', [n, narrDay(v.products[0].listed_at)])) : ''}</span>
					<span class="narr-checked">${v.answered && v.checked_at ? narrEsc(__('Checked with the website {0}', [narrTime(v.checked_at)])) : ''}</span>
				</div>
				${bars.map((text) => `<div class="narr-bar" role="status">${narrEsc(text)}</div>`).join('')}
				${main}`);
			render_side();
		}

		function render_side() {
			const v = state.view;
			const $side = $body.find('.narr-side');
			if (!$side.length) return;
			const focused = $side.find('input:focus')[0];
			const typing = focused && { id: focused.id, at: focused.selectionStart };
			const people = state.people;
			const models = people && people.models.length ? `
				<div><label>${narrEsc(__('Model alert version'))}</label>
				<table><thead><tr><th>${narrEsc(__('Watching'))}</th><th>${narrEsc(__('People'))}</th></tr></thead><tbody>
				${people.models.map((m) => `<tr><td>${narrEsc(m.label)}</td><td>${m.people}</td></tr>`).join('')}
				</tbody></table></div>` : '';
			$side.html(`
				<div class="narr-picked"><b>${state.picked.length}</b> ${narrEsc(__('selected · {0} at most', [v.max]))}</div>
				<div class="narr-row"><span>${narrEsc(__('Recipients'))}</span>
					<a class="narr-people" href="#">${people ? people.recipients : ''}</a></div>
				<div><label for="narr-coupon">${narrEsc(__('Coupon'))}</label>
					<input id="narr-coupon" class="form-control narr-coupon" type="text" autocomplete="off" value="${narrEsc(state.coupon)}"
						${v.coupon_error ? 'aria-invalid="true" aria-describedby="narr-coupon-error"' : ''}>
					${v.coupon_error ? `<div class="narr-error" id="narr-coupon-error">${narrEsc(v.coupon_error)}</div>` : ''}
					${v.coupon ? `<div class="text-muted">${narrEsc([v.coupon.label, v.coupon.expires && __('Expires {0}', [v.coupon.expires])].filter(Boolean).join(' · '))}</div>` : ''}</div>
				${['title', 'subject', 'headline'].map((field) => `<div><label for="narr-${field}">${narrEsc(__(NARR_TEXTS[field]))}</label>
					<input id="narr-${field}" class="form-control narr-text" data-field="${field}" type="text" autocomplete="off"
						value="${narrEsc(state[field])}" placeholder="${narrEsc(people && people.defaults ? people.defaults[field] : '')}"></div>`).join('')}
				${models}
				<button class="btn btn-primary narr-create" ${narrCanCreate(v, state.picked) ? '' : 'disabled'}>${narrEsc(__('Create campaign'))}</button>
				${v.can_clear ? `<button class="btn btn-default narr-clear">${narrEsc(__('Clear all {0}', [v.products.length]))}</button>` : ''}`);
			if (typing) {
				const el = $side.find('#' + typing.id)[0];
				if (el) { el.focus(); if (typing.at != null) el.setSelectionRange(typing.at, typing.at); }
			}
		}

		$body.on('change', '.narr-card input', function () {
			state.picked = state.mine = narrToggle(state.picked, Number(this.dataset.id), state.view.products, state.view.max);
			const focus = this.dataset.id;
			render();
			$body.find(`.narr-card input[data-id="${focus}"]`).trigger('focus');
			count();
		});
		$body.on('change', '.narr-coupon', function () {
			state.coupon = this.value.trim();
			load();
		});
		$body.on('input', '.narr-text', function () {
			state[this.dataset.field] = this.value;
		});
		$body.on('click', '.narr-people', (e) => {
			e.preventDefault();
			frappe.set_route('List', 'Marketing Contact', { status: 'Subscribed', _user_tags: ['like', '%new-arrivals%'] });
		});
		$body.on('click', '.narr-create', () => {
			frappe.call({
				method: 'ffl_core.api.marketing_arrivals.create_campaign',
				args: { product_ids: JSON.stringify(state.picked), coupon: state.coupon,
					title: state.title.trim(), subject: state.subject.trim(), headline: state.headline.trim() },
				freeze: true,
			}).then((r) => {
				state.mine = null;
				state.title = state.subject = state.headline = '';
				frappe.set_route('Form', 'Marketing Campaign', r.message.campaign);
			});
		});
		$body.on('click', '.narr-clear', () => {
			const n = state.view.products.length;
			frappe.confirm(__('Clear all {0} from Featured products? They stay on the website.', [n]), () => {
				frappe.call({ method: 'ffl_core.api.marketing_arrivals.clear', freeze: true }).then(() => {
					state.mine = null;
					load();
				});
			}, null, __('Clear {0}', [n]), __('Keep'));
		});

		wrapper.narr_load = () => { state.mine = null; state.people = null; return load(); };
		load();
	};
	frappe.pages['new-arrivals'].on_page_show = function (wrapper) {
		if (wrapper.narr_shown && wrapper.narr_load) wrapper.narr_load();
		wrapper.narr_shown = true;
	};
}

if (typeof module !== 'undefined' && module.exports) {
	module.exports = { narrEsc, narrSelectable, narrChip, narrToggle, narrKeep, narrCanCreate, narrDay, narrTime };
}
