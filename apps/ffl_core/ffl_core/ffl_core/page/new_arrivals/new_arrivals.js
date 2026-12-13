// Featured products — the website's products a campaign can feature. Staff search or browse them
// (newest first, a page at a time), tick up to eight, name a coupon if there is one, and Create
// campaign makes a draft Marketing Campaign from them; previewing and sending happen on the campaign.
//
// What the website can show, and how, is its answer (ffl_core.api.marketing_arrivals.overview asks
// it on every load). The picks are kept as staff made them while they search and page.
//
// The functions below are a PURE KERNEL (no DOM, no frappe, no __()), unit-tested under Node in
// tests/js/new_arrivals.test.js. The `narr` prefix keeps them clear of the other desk pages.

const NARR_TEXTS = { title: 'Name', subject: 'Subject', headline: 'Headline' };

function narrEsc(text) {
	return String(text == null ? '' : text).replace(/[&<>"']/g, (c) => (
		{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// The picks after a click on `product`: out when it was in; in when there is room.
function narrToggle(picked, product, max) {
	if (picked.some((p) => p.id === product.id)) return picked.filter((p) => p.id !== product.id);
	if (picked.length >= max) return picked;
	return picked.concat([product]);
}

// The products shown after a page loads: the first page as it came, a later one added to what is
// shown, each product once.
function narrMerge(shown, page, products) {
	if (page <= 1) return products.slice();
	const seen = new Set(shown.map((p) => p.id));
	return shown.concat(products.filter((p) => !seen.has(p.id)));
}

// Whether Create campaign can be pressed.
function narrCanCreate(view, picked) {
	return Boolean(view.can_create && view.answered && !view.coupon_error && picked.length >= 1 && picked.length <= view.max);
}

// "2026-12-05 14:03:11" -> "Dec 5"
function narrDay(text) {
	const m = /(\d{4})-(\d{2})-(\d{2})/.exec(String(text || ''));
	if (!m) return '';
	return `${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][Number(m[2]) - 1]} ${Number(m[3])}`;
}

// The chip on a card: when it was last featured, else that the coupon does not apply ('' for neither).
function narrChip(product) {
	if (product.featured_at) return `Featured ${narrDay(product.featured_at)}`;
	return product.no_coupon ? 'No coupon' : '';
}

if (typeof frappe !== 'undefined') {
	frappe.pages['new-arrivals'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Featured products'), single_column: true });
		$('<style>').text(`
			.narr { padding: 0 15px 32px 17px; container-type: inline-size; }
			.narr.narr-head { padding-bottom: 0; margin: 4px 0 14px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
			.narr-dropship { margin: 0; font-weight: normal; white-space: nowrap; }
			.narr-search { max-width: 420px; }
			.narr-bar { border-radius: 8px; padding: 9px 12px; margin-bottom: 12px; background: var(--bg-orange); color: var(--text-on-orange); }
			.narr-cols { display: flex; flex-wrap: wrap; gap: 24px; align-items: flex-start; }
			.narr-main { flex: 999 1 380px; min-width: 0; }
			.narr-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 12px; }
			.narr-card { position: relative; margin: 0; padding: 10px; border: 1px solid var(--border-color); border-radius: 10px; font-weight: normal; cursor: pointer; background: var(--card-bg); }
			.narr-card.is-picked { border-color: var(--text-color); }
			.narr-card input { position: absolute; top: 18px; left: 18px; margin: 0; z-index: 1; }
			.narr-card:focus-within { outline: 2px solid var(--primary); outline-offset: 2px; }
			.narr-photo { aspect-ratio: 4 / 3; border-radius: 6px; background: var(--subtle-fg) center / cover no-repeat; }
			.narr-name { font-weight: 500; margin-top: 8px; overflow-wrap: anywhere; }
			.narr-line { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 8px; color: var(--text-muted); }
			.narr-line span + span { white-space: nowrap; margin-left: auto; }
			.narr-more { display: block; margin: 16px auto 0; }
			.narr-side { flex: 1 1 260px; max-width: 320px; min-width: 0; overflow-wrap: break-word; display: flex; flex-direction: column; gap: 16px; padding: 14px 16px; border: 1px solid var(--border-color); border-radius: 10px; }
			.narr-picked b { font-size: 22px; font-weight: 600; }
			.narr-chosen { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
			.narr-chosen li { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
			.narr-chosen button { border: 0; background: none; padding: 0 2px; color: var(--text-muted); line-height: 1; }
			.narr-row { display: flex; justify-content: space-between; gap: 12px; }
			.narr-side label { font-size: 12px; color: var(--text-muted); margin-bottom: 4px; }
			.narr-side table { width: 100%; }
			.narr-side th { font-weight: normal; color: var(--text-muted); font-size: 12px; padding-bottom: 4px; }
			.narr-side td:last-child, .narr-side th:last-child { text-align: right; white-space: nowrap; padding-left: 8px; }
			.narr-error { color: var(--text-on-red); margin-top: 4px; }
			.narr-empty { padding: 64px 0; text-align: center; color: var(--text-muted); }
			/* too narrow for the cards and the panel side by side (380 + 24 + 260): the panel goes first, not under every card */
			@container (max-width: 663px) { .narr-side { order: -1; flex-basis: 100%; max-width: none; } }
		`).appendTo(page.body);
		const $head = $(`<div class="narr narr-head"><input class="form-control narr-search" type="search" autocomplete="off"
			aria-label="${narrEsc(__('Search'))}" placeholder="${narrEsc(__('Search'))}">
			<label class="narr-dropship"><input type="checkbox" class="narr-dropship-box"> ${narrEsc(__('Include drop-ship'))}</label></div>`).appendTo(page.body);
		const $body = $('<div class="narr"></div>').appendTo(page.body);
		// products: what the website showed for query, pages 1..page. picked: the products ticked, kept
		// across searches. title, subject, headline: as staff typed them (empty: the defaults).
		const state = { view: null, products: [], query: '', dropship: false, page: 1, picked: [], coupon: '',
			title: '', subject: '', headline: '', people: null, loads: 0, counts: 0 };
		page.set_secondary_action(__('Refresh'), () => load(1));

		function load(at) {
			const mine = ++state.loads;
			return frappe.call({
				method: 'ffl_core.api.marketing_arrivals.overview', type: 'GET',
				args: { query: state.query, page: at, coupon: state.coupon, dropship: state.dropship ? 1 : 0 },
				freeze: state.view !== null,
			}).then((r) => {
				if (mine !== state.loads) return;
				state.view = r.message;
				state.products = narrMerge(state.products, at, r.message.products);
				state.page = at;
				render();
			});
		}

		function count() {
			const mine = ++state.counts;
			frappe.call({
				method: 'ffl_core.api.marketing_arrivals.recipients', type: 'GET',
				args: { product_ids: JSON.stringify(state.picked.map((p) => p.id)) },
			}).then((r) => {
				if (mine !== state.counts) return;
				state.people = r.message;
				render_side();
			});
		}

		function card(p) {
			const checked = state.picked.some((q) => q.id === p.id);
			const full = !checked && state.picked.length >= state.view.max;
			const chip = narrChip(p);
			return `<label class="narr-card${checked ? ' is-picked' : ''}">
				<input type="checkbox" data-id="${p.id}" aria-label="${narrEsc(__('Include {0}', [p.name]))}"
					${checked ? 'checked' : ''} ${full ? 'disabled' : ''}>
				<div class="narr-photo"${p.image ? ` style="background-image:url('${encodeURI(p.image)}')"` : ''}></div>
				<div class="narr-name">${narrEsc(p.name)}</div>
				<div class="narr-line"><span>${narrEsc(p.price_label)}</span>${chip ? `<span>${narrEsc(chip)}</span>` : ''}</div>
			</label>`;
		}

		// What scrolls the page: the desk's own pane, not the window.
		function scroller() {
			for (let el = $body[0].parentElement; el && el !== document.body; el = el.parentElement) {
				if (/(auto|scroll)/.test(getComputedStyle(el).overflowY)) return el;
			}
			return document.scrollingElement;
		}

		function render() {
			const v = state.view;
			const bars = [];
			if (!v.answered) bars.push(v.website_error);
			if (v.cannot_send && v.mode !== 'Off') bars.push(v.cannot_send);
			let main;
			if (v.mode === 'Off') {
				main = `<div class="narr-empty">${narrEsc(v.cannot_send || '')}
					<div><a href="/app/marketing-settings">${narrEsc(__('Marketing Settings'))}</a></div></div>`;
			} else {
				const grid = state.products.length
					? `<div class="narr-grid">${state.products.map(card).join('')}</div>
						${v.more ? `<button class="btn btn-default narr-more">${narrEsc(__('Load more'))}</button>` : ''}`
					: (v.answered ? `<div class="narr-empty">${narrEsc(state.query ? __('No products found') : __('Nothing for sale on the website'))}</div>` : '');
				main = `<div class="narr-cols"><div class="narr-main">${grid}</div><div class="narr-side"></div></div>`;
			}
			$head.toggle(v.mode !== 'Off');
			const box = scroller();
			const scrolled = box.scrollTop;
			$body.html(`
				${bars.map((text) => `<div class="narr-bar" role="status">${narrEsc(text)}</div>`).join('')}
				${main}`);
			box.scrollTop = scrolled;   // a re-render (another page, a pick) keeps the place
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
				${state.picked.length ? `<ul class="narr-chosen">${state.picked.map((p) => `<li><span>${narrEsc(p.name)}</span>
					<button type="button" class="narr-drop" data-id="${p.id}" aria-label="${narrEsc(__('Remove {0}', [p.name]))}">&times;</button></li>`).join('')}</ul>` : ''}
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
				<button class="btn btn-primary narr-create" ${narrCanCreate(v, state.picked) ? '' : 'disabled'}>${narrEsc(__('Create campaign'))}</button>`);
			if (typing) {
				const el = $side.find('#' + typing.id)[0];
				if (el) { el.focus(); if (typing.at != null) el.setSelectionRange(typing.at, typing.at); }
			}
		}

		function pick(product) {
			// a pick remembers whether drop-ship listings were shown, so the draft is asked for the same
			state.picked = narrToggle(state.picked, { ...product, dropship: state.dropship }, state.view.max);
			render();
			count();
		}

		let searching = null;
		$head.on('input', '.narr-search', function () {
			clearTimeout(searching);
			const query = this.value.trim();
			searching = setTimeout(() => {
				if (query === state.query) return;
				state.query = query;
				load(1);
			}, 350);
		});
		$head.on('change', '.narr-dropship-box', function () {
			state.dropship = this.checked;
			load(1);
		});
		$body.on('click', '.narr-more', () => load(state.page + 1));
		$body.on('change', '.narr-card input', function () {
			const id = Number(this.dataset.id);
			pick(state.products.find((p) => p.id === id));
			$body.find(`.narr-card input[data-id="${id}"]`).trigger('focus');
		});
		$body.on('click', '.narr-drop', function () {
			const id = Number(this.dataset.id);
			pick(state.picked.find((p) => p.id === id));
		});
		$body.on('change', '.narr-coupon', function () {
			state.coupon = this.value.trim();
			load(1);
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
				args: { product_ids: JSON.stringify(state.picked.map((p) => p.id)), coupon: state.coupon,
					title: state.title.trim(), subject: state.subject.trim(), headline: state.headline.trim(),
					dropship: state.picked.some((p) => p.dropship) ? 1 : 0 },
				freeze: true,
			}).then((r) => {
				state.picked = [];
				state.title = state.subject = state.headline = '';
				frappe.set_route('Form', 'Marketing Campaign', r.message.campaign);
			});
		});

		wrapper.narr_load = () => { state.people = null; return load(1).then(count); };
		wrapper.narr_load();
	};
	frappe.pages['new-arrivals'].on_page_show = function (wrapper) {
		if (wrapper.narr_shown && wrapper.narr_load) wrapper.narr_load();
		wrapper.narr_shown = true;
	};
}

if (typeof module !== 'undefined' && module.exports) {
	module.exports = { narrEsc, narrToggle, narrMerge, narrCanCreate, narrDay, narrChip };
}
