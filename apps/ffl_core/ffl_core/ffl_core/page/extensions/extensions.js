// Extensions — /app/extensions (System Manager). The store's view of the
// POS Extension registry: one card per extension on this bench, the on/off
// switch, install-on-this-site / uninstall (background jobs, polled), Release
// notes, History. Upload: a zip or a public Git repository is linted
// on the server, reviewed here, and installed — or, for an id already on the
// server, upgraded in place — by the store's agent.

// The two anchors of the self-hosting guide the page's messages point at (the server's own messages use
// ffl_core.extensions.EXTENSIONS_DOC / ROLLBACK_DOC; test_extension_upgrade checks both anchors exist).
const XT_EXTENSIONS_DOC = 'docs/self-hosting.md#extensions';
const XT_ROLLBACK_DOC = 'docs/self-hosting.md#roll-back-an-upgrade';

// Pure kernel (no DOM / frappe / __()): the decisions a card and the review card
// make, unit-tested under Node in tests/js/extensions_panel.test.js (the desk
// runs a page script inside `new Function`, so none of this is global).

// busy_states comes with the payload (jobs.BUSY_STATES) — the server owns that
// list. The switch shows `effective` (on ∧ installed here ∧ compatible), not
// `enabled`, the manager's intent that a paused extension keeps.
function xtCardState(row, busyStates) {
	if ((busyStates || []).includes(row.job_state)) return 'busy';
	if (!row.installed_on_site) return 'available';
	if (!row.compatible) return 'incompatible';
	return row.effective ? 'on' : 'off';
}

// Which progress copy a busy card shows. Staged is an upgrade when the pending
// restart request says so (sideload.request_restart(action, app)).
function xtBusyKind(row, pending) {
	if (row.job_state === 'Staged') {
		return pending && pending.app === row.name && pending.action === 'upgrade' ? 'staged-upgrade' : 'staged';
	}
	return { Installing: 'installing', Upgrading: 'upgrading', Uninstalling: 'uninstalling' }[row.job_state] || 'other';
}

// The status-bar line for a pending restart request: 'install' / 'upgrade' while
// the restart is still to come (row Staged, or no row yet), 'upgrading' once the
// agent has restarted and the database is being updated, null otherwise (an
// Installing card shows its own progress).
function xtRestartBanner(pending, rows) {
	if (!pending) return null;
	const row = (rows || []).find((r) => r.name === pending.app);
	if (row && row.job_state === 'Upgrading') return 'upgrading';
	if (row && row.job_state !== 'Staged') return null;
	return pending.action === 'upgrade' ? 'upgrade' : 'install';
}

// Not compatible, yet the manager left it on: it resumes by itself once compatible.
// Off and not compatible is a locked Off, not Paused.
function xtPaused(row) {
	return !!(row.installed_on_site && !row.compatible && row.enabled);
}

// "<reason> Backup: <absolute path> — docs/self-hosting.md#roll-back-an-upgrade …" → { reason, backup }. Every
// message that names a backup carries that token, followed only by a space or the
// end; one without a backup says "No database backup was recorded".
function xtSplitBackup(message) {
	const text = String(message || '');
	const m = /\bBackup:\s*(\/\S+)/.exec(text);
	if (!m) return { reason: text, backup: '' };
	return { reason: text.slice(0, m.index).replace(/[\s.,;:—-]+$/, ''), backup: m[1] };
}

// The version an upgrade is putting in place, as its job message names it ("Putting <id> <v> in
// place", "<id> <v> is on the server", "Updating the database for <id> <v>."): the row's own
// version stays the installed one until finish_upgrade syncs it. '' when the message names none.
function xtTargetVersion(row) {
	const words = String(row.job_message || '').split(/\s+/);
	const i = words.indexOf(row.name);
	return i >= 0 && words[i + 1] ? words[i + 1].replace(/[.,;:]+$/, '') : '';
}

// A Failed card's note. `unchanged` is only for a job that may say "nothing on this
// POS was changed": never for a failed upgrade ("Upgrade failed…", or a message that
// points at the rollback recipe) or a job that took a backup. Rows that failed before
// the guide moved still carry the old pointer ("RUNBOOK §14" / "Roll back an upgrade"),
// so both forms count.
function xtFailedNote(message) {
	const { reason, backup } = xtSplitBackup(message);
	const text = String(message || '');
	return { reason, backup, unchanged: !backup && !/^Upgrade failed\b|Roll back an upgrade|RUNBOOK §14/.test(text) && !text.includes(XT_ROLLBACK_DOC) };
}

// The agent consumed this row's restart request, but the row is still busy (a
// restart failed, the replay wait ran out, a finish step could not run): the done
// file says why. Only a done written for the request this page saw pending
// (`seen`), or for an Upgrading row (begin_upgrade runs while its request is
// pending), is about this job — an older one belongs to an earlier attempt, and
// the row may be busy with a new job that has not asked for a restart yet.
function xtAgentFailure(row, restart, busyStates, seen) {
	const done = restart && restart.done;
	if (!(busyStates || []).includes(row.job_state) || (restart && restart.pending) || !done || done.app !== row.name || done.ok) return null;
	const upgrading = row.job_state === 'Upgrading';
	if (!upgrading && !(seen && Date.parse(done.finished_at) >= Date.parse(seen.requested_at))) return null;
	const { reason, backup } = xtSplitBackup(done.message);
	return { reason, backup: backup || xtSplitBackup(row.job_message).backup, upgrade: upgrading || seen.action === 'upgrade' };
}

// While a restart is pending or a job runs the store is unreachable for a while on
// purpose (nginx or backend restarting: no answer, 502/504; a migrate: 503): such a
// poll stays quiet and the next one tries again.
function xtQuietPoll(data) {
	return !!(data && (data.busy || (data.restart && data.restart.pending)));
}
function xtOutage(status) {
	return [502, 503, 504].includes(status);
}

// What the review card of an inspected package offers. `upgrade` is null unless
// the id is already on this server; the server decides `allowed` (and
// install_upload refuses again) — this only mirrors it.
function xtReviewMode(report) {
	const up = report.upgrade;
	if (up) return { mode: 'upgrade', blocked: !report.ok || !up.allowed };
	return { mode: 'install', blocked: !report.ok || !!report.on_bench };
}

// An upgrade's permissions: new (hi = high-risk, painted red; the rest yellow),
// kept, and no longer asked for.
function xtPermissionDiff(report) {
	const up = report.upgrade || {};
	const hi = new Set(report.high_risk || []);
	const added = new Set(up.permissions_added || []);
	return {
		added: [...added].map((perm) => ({ perm, hi: hi.has(perm) })),
		kept: (report.permissions || []).filter((perm) => !added.has(perm)).map((perm) => ({ perm, hi: hi.has(perm) })),
		removed: (up.permissions_removed || []).slice(),
	};
}

// The update service's offer on an installed card (row.update from the server):
// a badge, and an Update button only when this POS can run it and nothing is busy.
function xtUpdateOffer(row, state) {
	const up = row && row.update;
	if (!up || state === 'available') return null;
	return { version: up.version, compatible: !!up.compatible, button: !!up.compatible && state !== 'busy' };
}

// The footer line: the payload says no update source is set up here. A payload
// without the key (an older server) is not "missing".
function xtUpdateServiceMissing(data) {
	return !!data && data.update_service === false;
}

// The store's Auto-update switch (payload auto_update): only where an update service is set up —
// elsewhere it could never do anything. An older payload without the key shows none.
function xtAutoUpdateSwitch(data) {
	if (!data || typeof data.auto_update !== 'boolean' || data.update_service === false) return null;
	return { on: data.auto_update };
}

// After Install / Upgrade on an upload, poll until the registry row shows the job
// took it: an install's row appears; an upgrade's row (already there) moves off
// the snapshot taken at the click.
function xtStagingSettled(row, before) {
	if (!row) return false;
	if (!before) return true;
	return row.job_state !== before.job_state || row.job_message !== before.job_message || row.version !== before.version;
}

if (typeof frappe !== 'undefined') {
	frappe.pages['extensions'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({ parent: wrapper, title: __('Extensions'), single_column: true });
		wrapper.extensions = new gunstore.ExtensionsPage(page, wrapper);
	};
	frappe.pages['extensions'].on_page_show = function (wrapper) {
		if (wrapper.extensions) wrapper.extensions.load();
	};
	frappe.pages['extensions'].on_page_hide = function (wrapper) {
		if (wrapper.extensions) wrapper.extensions.stopPolling();
	};
}

globalThis.gunstore = globalThis.gunstore || {};     // window.gunstore in the desk; lets Node load the kernel

gunstore.ExtensionsPage = class ExtensionsPage {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.data = null;
		this.pollTimer = null;
		this.tab = 'installed';
		this.upload = null;              // the last inspected zip (server report), while on the Upload tab
		this.seenRequests = {};          // id → its restart request, while this page saw it pending (xtAgentFailure)
		this.page.set_secondary_action(__('Refresh'), () => this.refresh(), 'refresh');
		this.page.add_menu_item(__('Registry (list view)'), () => frappe.set_route('List', 'POS Extension'));
		this.page.add_menu_item(__("What's New in POS"), () => window.gunstore.showWhatsNew && window.gunstore.showWhatsNew());
		this.$root = $(`
			<div class="xt-wrap">
				<style>${gunstore.ExtensionsPage.css()}</style>
				<div class="xt-bar"><span class="xt-tabs"></span><span class="xt-status"></span><span class="xt-auto"></span></div>
				<div class="xt-list"></div>
				<div class="xt-upload" hidden></div>
				<div class="xt-foot"></div>
			</div>`).appendTo(this.page.main);
		this.tabs = new frappe.ui.TabButtons({
			label: __('Extensions'), value: this.tab,
			options: [{ label: __('Installed'), value: 'installed' }, { label: __('Upload'), value: 'upload' }],
			on_change: (tab) => this.showTab(tab),
		});
		this.tabs.$el.appendTo(this.$root.find('.xt-tabs'));
	}

	// --- data (read endpoints are GET-only on the server; xcall's third arg) --
	load() {
		return frappe.xcall('ffl_core.api.extensions.list_extensions', {}, 'GET').then((data) => this.render(data));
	}
	refresh() {
		this.page.btn_secondary.prop('disabled', true);
		return frappe.xcall('ffl_core.api.extensions.refresh')
			.then((data) => {
				this.render(data);
				const s = data.sync || {};
				const n = (s.created || []).length + (s.updated || []).length + (s.removed || []).length + (s.reset || []).length;
				frappe.show_alert({ message: n ? __('Extensions updated: {0}', [ffl.count(n, 'change', 'changes')]) : __('No changes'), indicator: 'green' });
				if (data.updates && data.updates.error) {
					frappe.show_alert({ message: __('Could not check for updates. Try again later.'), indicator: 'orange' }, 8);
				}
			})
			.finally(() => this.page.btn_secondary.prop('disabled', false));
	}
	render(data) {
		this.data = data;
		const pending = data.restart && data.restart.pending;
		if (pending && pending.app) this.seenRequests[pending.app] = pending;
		for (const r of data.extensions || []) if (!(data.busy_states || []).includes(r.job_state)) delete this.seenRequests[r.name];
		this.renderStatus();
		this.renderTabs();
		this.renderList();
		this.renderFoot();
		this.$root.find('.xt-list').prop('hidden', this.tab !== 'installed');
		this.$root.find('.xt-upload').prop('hidden', this.tab !== 'upload');
		if (this.tab === 'upload' && !this.$root.find('.xt-upload').children().length) this.renderUpload();
		if (this.stagingWatch) this.checkStaging(data);
		if (data.busy || (data.restart && data.restart.pending) || this.stagingWatch) this.startPolling(); else this.stopPolling();
	}
	// After "Install" on an upload there is no registry row until the staging job
	// has copied the code (after "Upgrade", the row does not move until the job
	// starts); if it fails before that point the reason lives next to the upload —
	// fetch it instead of polling forever.
	checkStaging(data) {
		const w = this.stagingWatch;
		if (xtStagingSettled((data.extensions || []).find((r) => r.name === w.app_id), w.before)) { this.stagingWatch = null; return; }
		if (Date.now() - w.since < 3000) return;
		frappe.xcall('ffl_core.api.extensions.upload_failure', { sha256: w.sha256 }, 'GET').then((f) => {
			if (!f) { if (Date.now() - w.since > 180000) this.stagingWatch = null; return; }
			this.stagingWatch = null;
			const title = frappe.utils.escape_html(w.title || w.app_id);
			frappe.msgprint({ title: w.mode === 'upgrade' ? __('{0} could not be upgraded', [title]) : __('{0} could not be installed', [title]),
				message: `${__('Nothing on this POS was changed.')} ${frappe.utils.escape_html(f.message || '')} ${__('Ask your developer to check the Error Log.')}`, indicator: 'red' });
		});
	}
	showTab(tab) {
		this.tab = tab;
		this.render(this.data);
	}
	startPolling() {
		if (this.pollTimer) return;
		this.pollTimer = setInterval(() => this.poll(), 3000);
	}
	// One request at a time (a restarting store can hold one for long). While the store
	// is expected to be unreachable the poll goes through fetch — frappe.call opens an
	// error dialog for every 502/504 — and an outage stays quiet; any other answer is
	// a real error, so frappe's load shows it.
	poll() {
		if (this.polling) return this.polling;
		const quiet = xtQuietPoll(this.data)
			? fetch('/api/method/ffl_core.api.extensions.list_extensions', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
				.then((res) => (xtOutage(res.status) ? null : res.ok ? res.json().then((r) => this.render(r.message)) : this.load()),
					() => null)                        // no answer at all: nginx is restarting
			: this.load();
		this.polling = quiet.finally(() => { this.polling = null; });
		return this.polling;
	}
	stopPolling() {
		if (this.pollTimer) { clearInterval(this.pollTimer); this.pollTimer = null; }
	}

	// --- pieces -----------------------------------------------------------
	installedRows() { return this.data.extensions.filter((r) => r.installed_on_site); }
	renderStatus() {
		const d = this.data;
		const app = frappe.utils.escape_html((d.restart && d.restart.pending && d.restart.pending.app) || '');
		const parts = [__('POS version {0}', [frappe.utils.escape_html(d.core_version)])];
		const paused = d.extensions.filter(xtPaused).length;
		if (paused) parts.push(`<span class="xt-warn">${__('{0} paused: not compatible with this POS version', [paused])}</span>`);
		const banner = xtRestartBanner(d.restart && d.restart.pending, d.extensions);
		if (banner) parts.push(banner === 'upgrading' ? __('Updating the database for {0}. The POS keeps working.', [app]) : __('Loading {0}. The POS keeps working.', [app]));
		this.$root.find('.xt-status').html(parts.map((text) => `<div>${text}</div>`).join(''));
	}
	// No update source here: no update cards and no error, just this line (the shared
	// "not set up" notice, ffl.capabilities). An older payload without the key says nothing.
	renderFoot() {
		const $foot = this.$root.find('.xt-foot').empty();
		if (!xtUpdateServiceMissing(this.data)) return;
		$foot.html(window.ffl && ffl.capabilities ? ffl.capabilities.notice('extension_updates')
			: `<div class="ffl-cap-notice">${__('Update service not configured')}</div>`);
	}
	renderTabs() {
		this.tabs.set_value(this.tab, { silent: true });
		const sw = xtAutoUpdateSwitch(this.data);
		this.$root.find('.xt-auto').html(sw ? this.switchHtml(__('Auto-update'), sw.on) : '')
			.find('input').on('change', (ev) => this.setAutoUpdate(ev.target.checked));
	}
	switchHtml(text, on, attrs = '') {
		return `<label class="xt-switch"><input type="checkbox" ${on ? 'checked' : ''} ${attrs}> ${text}</label>`;
	}
	renderList() {
		const $list = this.$root.find('.xt-list').empty();
		if (!this.data.extensions.length) {
			$list.html(`<div class="text-muted">${__('No extensions.')}</div>`);
			return;
		}
		for (const row of this.data.extensions) $list.append(this.card(row));
	}
	stateOf(row) {
		return xtCardState(row, this.data.busy_states);
	}
	paused(row) {
		return xtPaused(row);
	}
	// A busy card's badge label and progress line (HTML-safe text).
	busyCopy(row) {
		const e = frappe.utils.escape_html;
		const version = e(xtTargetVersion(row));      // not row.version: that is the installed one until the upgrade finishes
		switch (xtBusyKind(row, this.data.restart && this.data.restart.pending)) {
			case 'installing': return { pill: __('Installing…'), text: __('This takes about a minute. You can leave this page.') };
			// the Backup row under the line shows the message's path
			case 'staged': return { pill: __('Loading…'), text: row.job_message ? this.sentence(xtSplitBackup(row.job_message).reason) : __('Waiting for the POS to load it.') };
			case 'staged-upgrade': return { pill: __('Loading upgrade…'), text: version
				? __('Version {0} is on the server. The POS loads it shortly and keeps working meanwhile.', [version])
				: __('The new version is on the server. The POS loads it shortly and keeps working meanwhile.') };
			case 'upgrading': return { pill: __('Upgrading…'), text: version
				? __('Updating the database for version {0}. You can leave this page.', [version])
				: __('Updating the database. You can leave this page.') };
			case 'uninstalling': return { pill: __('Uninstalling…'), text: __('A backup is taken first. You can leave this page.') };
			default: return { pill: `${e(row.job_state)}…`, text: e(row.job_message || '') };
		}
	}
	pills(row, state, stuck) {
		const e = frappe.utils.escape_html;
		const p = [];
		const add = (label, theme, title) => p.push(frappe.ui.badge.html({ label, theme, title }));
		if (stuck) add(__('Did not finish'), 'red');
		else if (state === 'busy') add(this.busyCopy(row).pill, 'blue');
		else if (state === 'available') add(__('Not installed'));
		else if (this.paused(row)) add(__('Paused'), 'red');
		if (row.job_state === 'Failed') add(__('Last job failed'), 'red');
		const offer = xtUpdateOffer(row, state);
		if (offer && offer.compatible && !offer.button) p.push(`<span>${__('{0} available', [e(offer.version)])}</span>`);
		if (offer && !offer.compatible) add(__('{0} needs a newer POS', [offer.version]), undefined, row.update.reason || '');
		return p.join(' ');
	}
	// What a permission token means, in the store's words.
	permLabel(perm) {
		const [kind, rest] = perm.includes(':') ? perm.split(/:(.+)/) : [perm, ''];
		const map = {
			first_party: __('Changes the bound book, gun custody and settlements'),
			doc_events: __('Reacts when a {0} is saved', [rest]),
			custom_fields: __('Adds its own fields to {0}', [rest]),
			pos_ui: __('Adds buttons to the sale screen'),
			desk_ui: __('Adds pages and form buttons'),
			scheduler: __('Runs scheduled tasks'),
			network: __('Sends data to {0}', [rest]),
			portal: __('Provides a website portal'),
			files: __('Reads and writes files'),
			compliance_read: __('Reads bound-book and 4473 records'),
			public_endpoint: __('Can be reached without signing in'),
			woo_product_meta: __('Adds its fields to website listings'),
			customer_mail: __('Gets the text of customer mail'),
			card_payments: __('Runs card payments and refunds'),
		};
		return map[kind] || perm;
	}
	// A list of permissions in words; the high-risk ones are marked. The raw name is the tooltip.
	permList(perms) {
		const e = frappe.utils.escape_html;
		return `<ul class="xt-perms">${perms.map(({ perm, hi }) => `<li title="${e(perm)}">${e(this.permLabel(perm))}${
			hi ? ` ${frappe.ui.badge.html({ label: __('High risk'), theme: 'amber' })}` : ''}</li>`).join('')}</ul>`;
	}
	permsOf(row) {
		const hi = new Set(row.high_risk || []);
		return (row.permissions || []).map((perm) => ({ perm, hi: hi.has(perm) }));
	}
	permissionDiff(r) {
		const d = xtPermissionDiff(r);
		const line = (label, perms) => `<span class="k">${label}</span><span>${perms.length ? this.permList(perms) : __('None')}</span>`;
		return `<div class="xt-kv">${line(__('New permissions'), d.added)}${d.kept.length ? line(__('Unchanged'), d.kept) : ''}${
			d.removed.length ? line(__('No longer asked for'), d.removed.map((perm) => ({ perm }))) : ''}</div>`;
	}
	settingsLinks(row) {
		const reg = window.gunstore.extensions;
		return (reg && reg.settingsLinks(row.name)) || [];
	}
	sourceLine(row) {
		const e = frappe.utils.escape_html;
		// Anything not proven to come from the image, the marketplace or our update service is sideloaded
		// (the server sends the source normalized: api.extensions._rows).
		const from = { baked: __('Comes with the POS'), marketplace: __('From the marketplace'), 'update-service': '' }[row.source];
		const when = !row.installed_at ? '' : row.installed_by
			? __('Installed {0} by {1}', [frappe.datetime.prettyDate(row.installed_at), e(row.installed_by)])
			: __('Installed {0}', [frappe.datetime.prettyDate(row.installed_at)]);
		return [when, from === undefined ? __('Sideloaded') : from, row.license_required ? __('Paid') : ''].filter(Boolean).join(', ');
	}
	card(row) {
		const e = frappe.utils.escape_html;
		const state = this.stateOf(row);
		const stuck = state === 'busy' ? xtAgentFailure(row, this.data.restart, this.data.busy_states, this.seenRequests[row.name]) : null;
		const reason = e(row.incompatible_reason || __('not compatible'));
		const compat = row.compatible ? '' : `<div class="xt-warn">${reason.charAt(0).toUpperCase()}${reason.slice(1)}.${
			this.paused(row) ? ` ${__('It turns back on by itself once it is compatible.')}` : ''}</div>`;
		const links = this.settingsLinks(row);
		const perms = this.permsOf(row);
		const progress = () => `<div role="status">${this.busyCopy(row).text}${this.backupRow(xtSplitBackup(row.job_message).backup)}</div>`;
		const $card = $(`
			<div class="xt-card ${state}" data-id="${e(row.name)}">
				<div class="xt-body">
					<div class="xt-head"><span class="xt-name">${e(row.title || row.name)}</span> <span>${e(row.version || '')}</span> ${this.pills(row, state, stuck)}</div>
					${row.description ? `<div class="xt-desc">${e(row.description)}</div>` : ''}
					<div class="xt-muted">${[e(row.publisher || __('Unknown publisher')), e(row.name), this.sourceLine(row)].filter(Boolean).join(', ')}</div>
					${compat}
					${stuck ? this.stuckNote(stuck) : state === 'busy' ? progress() : ''}
					${row.job_state === 'Failed' ? this.failedNote(row) : ''}
					<div class="xt-meta">
						${perms.length ? `<details class="xt-fold"><summary>${__('Permissions')}</summary>${this.permList(perms)}</details>` : ''}
						<button type="button" class="btn-link xt-link xt-notes">${__('Release notes')}</button>
						<button type="button" class="btn-link xt-link xt-history">${__('History')}</button>
					</div>
				</div>
				<div class="xt-actions"></div>
			</div>`);
		this.actions($card, row, state, links, stuck);
		$card.find('.xt-notes').on('click', () => this.releaseNotes(row));
		$card.find('.xt-history').on('click', () => frappe.set_route('Form', 'POS Extension', row.name));
		$card.find('.xt-copy').on('click', (ev) => frappe.utils.copy_to_clipboard(ev.currentTarget.dataset.path, __('Backup path copied')));
		return $card;
	}
	// The backup a job message names, with a Copy button ('' when it names none).
	backupRow(path) {
		if (!path) return '';
		const e = frappe.utils.escape_html;
		return `<div class="xt-backup"><span>${__('Backup')}</span><code>${e(path)}</code>`
			+ `<button type="button" class="btn btn-default btn-xs xt-copy" data-path="${e(path)}">${__('Copy')}</button></div>`;
	}
	failedNote(row) {
		const e = frappe.utils.escape_html;
		const { reason, backup, unchanged } = xtFailedNote(row.job_message);
		if (unchanged) {
			return `<div class="xt-bad" role="alert"><b>${__('The last job did not finish.')}</b> ${__('Nothing on this POS was changed.')} ${this.sentence(this.firstLine(reason))}${__('You can try again, or ask your developer to check the Error Log.')}</div>`;
		}
		// A failed upgrade may have changed this POS: the whole reason (a double failure's key
		// sentence comes last) and, with a backup, the way back — never "nothing was changed".
		// The sweep's "finish it" (its migrate got through) is the way on by itself:
		// a restore would lose what was written since the backup.
		const way = /\bAsk your developer to finish it\b/.test(reason) ? ''
			: backup ? __('A backup was taken before it started: give this path to your developer to roll back ({0}).', [XT_ROLLBACK_DOC])
				: __('You can try again, or ask your developer to check the Error Log.');
		return `<div class="xt-bad" role="alert"><b>${__('The last job did not finish.')}</b> ${this.sentence(reason)}${way}${this.backupRow(backup)}</div>`;
	}
	// The agent gave up on this row's restart (xtAgentFailure): what it said, and the way on.
	stuckNote(f) {
		// The agent gave up after its migrate got through (ext-agent.sh: "migrate succeeded — …"): finished by hand,
		// not restored — a restore would lose what was written since the backup.
		const migrated = f.upgrade && /\bmigrate succeeded\b/.test(f.reason || '');
		const way = !f.upgrade ? __('Ask your developer to check the ext-agent timer ({0}). After 30 minutes, Refresh lets you try again.', [XT_EXTENSIONS_DOC])
			: migrated ? __('The database was updated. Ask your developer to finish it ({0}).', [XT_ROLLBACK_DOC])
			: f.backup ? __('A backup was taken before it started: give this path to your developer to roll back ({0}).', [XT_ROLLBACK_DOC])
				: __('Ask your developer to roll it back ({0}).', [XT_ROLLBACK_DOC]);
		return `<div class="xt-bad" role="alert"><b>${__('The store could not finish this.')}</b> ${this.sentence(f.reason)}${way}${this.backupRow(f.upgrade ? f.backup : '')}</div>`;
	}
	sentence(text) {
		const t = String(text || '').replace(/[\s.]+$/, '');
		return t ? `${frappe.utils.escape_html(t)}. ` : '';
	}
	firstLine(text) {
		const line = String(text || '').split('\n')[0];
		return line.length > 160 ? `${line.slice(0, 157)}…` : line;
	}
	actions($card, row, state, links, stuck) {
		const e = frappe.utils.escape_html;
		const $a = $card.find('.xt-actions');
		if (state === 'available') {
			const $btn = $(`<button type="button" class="btn btn-default btn-sm">${__('Install')}</button>`).appendTo($a);
			if (!row.compatible) $btn.prop('disabled', true).attr('title', row.incompatible_reason || '');
			$btn.on('click', () => this.install(row));
			return;
		}
		if (state === 'busy') {
			// a row the store could not finish says so once, in its pill and note: nothing is working on it
			if (!stuck) $a.append(`<button type="button" class="btn btn-default btn-sm" disabled>${__('Working…')}</button>`);
			return;
		}
		const locked = state === 'incompatible';
		const on = !!row.effective;                   // what runs — a paused extension keeps enabled = 1
		const offer = xtUpdateOffer(row, state);
		if (offer && offer.button) {
			$(`<button type="button" class="btn btn-default btn-sm xt-update">${__('Update to {0}', [e(offer.version)])}</button>`)
				.appendTo($a).on('click', () => this.update(row));
		}
		if (links.length) {
			$(`<button type="button" class="btn btn-default btn-sm" ${on ? '' : 'disabled'}>${__('Settings')}</button>`)
				.appendTo($a).on('click', () => this.openSettings(links));
		}
		$(this.switchHtml(__('On'), on, `aria-label="${e(__('{0} on', [row.title || row.name]))}" ${locked ? 'disabled' : ''}`)).appendTo($a)
			.find('input').on('change', (ev) => this.toggle(row, ev.target.checked));
		const $menu = $(`
			<div class="dropdown xt-more">
				<button type="button" class="btn btn-default btn-sm" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false" title="${__('More')}" aria-label="${__('More actions for {0}', [e(row.title || row.name)])}">${frappe.utils.icon('ellipsis', 'sm')}</button>
				<div class="dropdown-menu dropdown-menu-right">
					<button type="button" class="dropdown-item xt-bad xt-m-uninstall">${__('Uninstall from this site…')}</button>
				</div>
			</div>`).appendTo($a);
		$menu.find('.xt-m-uninstall').on('click', () => this.uninstall(row));
	}

	// --- actions ----------------------------------------------------------
	// On means new versions go in unreviewed, new permissions included: say so once before it is on.
	setAutoUpdate(on) {
		const apply = () => frappe.xcall('ffl_core.api.extensions.set_auto_update', { enabled: on ? 1 : 0 })
			.then(() => {
				frappe.show_alert({ message: on ? __('Auto-update is on') : __('Auto-update is off'), indicator: 'green' });
				return this.load();
			})
			.catch(() => this.load());
		if (!on) return apply();
		frappe.confirm(__('Turn on auto-update? New versions install by themselves, with any new permissions they ask for.'),
			apply, () => this.load(), __('Turn on'), __('Cancel'));
	}
	toggle(row, on) {
		const title = frappe.utils.escape_html(row.title || row.name);
		const apply = () => frappe.xcall('ffl_core.api.extensions.set_enabled', { extension: row.name, enabled: on ? 1 : 0 })
			.then(() => {
				frappe.show_alert({ message: on ? __('{0} is on', [title]) : __('{0} is off. Its data is kept.', [title]), indicator: 'green' });
				return this.load();
			})
			.catch(() => this.load());
		if (on) return apply();
		return frappe.xcall('ffl_core.api.extensions.disable_notice', { extension: row.name }, 'GET').then((notice) => {
			if (!notice) return apply();
			const d = new frappe.ui.Dialog({
				title: __('Turn off {0}?', [title]),
				fields: [{ fieldtype: 'HTML', options: `
					<p>${frappe.utils.escape_html(notice)}</p>
					<p>${__('Its buttons disappear from the POS. Its data is kept.')}</p>` }],
				primary_action_label: __('Turn off'),
				primary_action: () => { d.hide(); apply(); },
				secondary_action_label: __('Cancel'),
				secondary_action: () => { d.hide(); this.load(); },
			});
			d.$wrapper.addClass('xt-dialog').on('hidden.bs.modal', () => this.load());
			d.show();
		});
	}
	install(row) {
		const title = frappe.utils.escape_html(row.title || row.name);
		return frappe.xcall('ffl_core.api.extensions.install_on_site', { extension: row.name })
			.then(() => { frappe.show_alert({ message: __('Installing {0}…', [title]), indicator: 'blue' }); return this.load(); })
			.catch(() => this.load());
	}
	uninstall(row) {
		const title = frappe.utils.escape_html(row.title || row.name);
		frappe.xcall('ffl_core.api.extensions.uninstall_preview', { extension: row.name }, 'GET').then((p) => {
			const e = frappe.utils.escape_html;
			const tables = (p.doctypes || []).map((t) => `<b>${e(t.name)}</b> (${t.rows} ${__('rows')})`).join(', ');
			if (p.blocked) {
				// Records = history a backup file does not bring back by itself: the
				// server refuses too (uninstall_from_site), this just says so first.
				const d = new frappe.ui.Dialog({
					title: __('{0} has records', [title]),
					fields: [{ fieldtype: 'HTML', options: `
						<p>${__('Uninstalling would delete them: {0}.', [tables])}</p>
						<p>${__('Turn {0} off instead. It stops, and its records are kept.', [title])}</p>` }],
					secondary_action_label: __('Close'),
					secondary_action: () => d.hide(),
				});
				d.$wrapper.addClass('xt-dialog');
				d.show();
				return;
			}
			const removed = [
				tables ? __('Tables: {0}', [tables]) : '',
				p.custom_fields ? __('Fields it added to other records: {0}', [p.custom_fields]) : '',
				(p.roles || []).length ? __('Roles: {0}', [p.roles.map(e).join(', ')]) : '',
			].filter(Boolean).join('<br>');
			const d = new frappe.ui.Dialog({
				title: __('Uninstall {0}?', [title]),
				fields: [
					{ fieldtype: 'HTML', options: `
						<div class="xt-kv">
							<span class="k">${__('Removed')}</span><span>${removed || __('Its buttons and pages')}</span>
							<span class="k">${__('Kept')}</span><span>${__('Every sale, invoice and gun record')}</span>
						</div>
						<p>${__('A database backup is taken first. Your developer can restore it from Download Backups.')}</p>` },
					{ fieldtype: 'Data', fieldname: 'confirm_id', label: __('Type {0} to confirm', [e(row.name)]) },
				],
				primary_action_label: __('Back up and uninstall'),
				primary_action: (v) => {
					d.hide();
					frappe.xcall('ffl_core.api.extensions.uninstall_from_site', { extension: row.name, confirm_id: v.confirm_id || '' })
						.then(() => { frappe.show_alert({ message: __('Uninstalling {0}…', [title]), indicator: 'orange' }); return this.load(); })
						.catch(() => this.load());
				},
				secondary_action_label: __('Cancel'),
				secondary_action: () => d.hide(),
			});
			d.$wrapper.addClass('xt-dialog');
			d.show();
			// The typed-id gate. Frappe's Data control only fires change on blur/enter
			// and swallows synthetic input events, so read the control on a short
			// timer while the dialog is open — the button unlocks as the id is typed.
			const $btn = d.get_primary_btn().addClass('btn-danger').removeClass('btn-primary').prop('disabled', true);
			const gate = setInterval(() => $btn.prop('disabled', String(d.get_value('confirm_id') || '').trim() !== row.name), 150);
			d.$wrapper.on('hidden.bs.modal', () => clearInterval(gate));
		});
	}
	// --- Upload tab (sideload) ---------------------------------------------
	renderUpload() {
		const $u = this.$root.find('.xt-upload').empty();
		$u.html(`
			<div class="xt-up-intro">
				<input type="file" id="xt-file" accept=".zip,application/zip" hidden>
				<button type="button" class="btn btn-default btn-sm xt-choose">${__('Choose a .zip file')}</button>
				<form class="xt-git" novalidate>
					<div class="xt-name">${__('Or fetch it from a public Git repository')}</div>
					<div class="xt-git-row">
						<div class="xt-field"><label for="xt-git-url">${__('Repository address')}</label>
							<input type="url" id="xt-git-url" class="form-control" placeholder="https://github.com/owner/repo" autocomplete="off" spellcheck="false" maxlength="300"></div>
						<div class="xt-field"><label for="xt-git-ref">${__('Tag or branch')}</label>
							<input type="text" id="xt-git-ref" class="form-control" placeholder="v1.2.0" autocomplete="off" spellcheck="false" maxlength="100"></div>
						<button type="submit" class="btn btn-default btn-sm xt-git-fetch">${__('Fetch')}</button>
					</div>
					<div class="xt-bad xt-git-err" role="alert" hidden></div>
				</form>
				<div class="xt-up-busy" role="status" hidden><span></span></div>
			</div>
			<div class="xt-review"></div>`);
		$u.find('.xt-choose').on('click', () => $u.find('#xt-file').trigger('click'));
		$u.find('#xt-file').on('change', (ev) => { const f = ev.target.files && ev.target.files[0]; if (f) this.inspectFile(f); ev.target.value = ''; });
		$u.find('.xt-git').on('submit', (ev) => {
			ev.preventDefault();
			this.inspectGit(String($u.find('#xt-git-url').val() || '').trim(), String($u.find('#xt-git-ref').val() || '').trim());
		});
		if (this.upload) this.renderReview(this.upload);
	}
	// POST with fetch, not xcall, so the caller decides how a refusal is shown (a
	// dialog for a file, in place for a Git address). Resolves with the report;
	// rejects with the server's refusal as plain text (it can quote the package).
	postForReview(method, body, headers) {
		return fetch(`/api/method/${method}`, {
			method: 'POST', body, credentials: 'same-origin',
			headers: Object.assign({ 'X-Frappe-CSRF-Token': frappe.csrf_token }, headers),
		}).then(async (res) => {
			const data = await res.json().catch(() => ({}));
			if (res.ok && !data.exc) return data.message;
			let msg = __('The package could not be checked.');
			try { const m = JSON.parse(data._server_messages || '[]'); if (m.length) msg = JSON.parse(m[0]).message || msg; } catch (e) { /* keep default */ }
			throw String(msg);
		}, () => { throw __('The server could not be reached. Try again.'); });
	}
	checking($u, text) {
		$u.find('.xt-up-busy').prop('hidden', !text).find('span').text(text || '');
		$u.find('.xt-git-fetch').prop('disabled', !!text);
		if (text) $u.find('.xt-review').empty();
	}
	inspectFile(file) {
		const $u = this.$root.find('.xt-upload');
		if (file.size > 50 * 1024 * 1024) { frappe.msgprint({ title: __('Too large'), message: __('The file is larger than 50 MB.'), indicator: 'red' }); return; }
		this.checking($u, __('Checking the package…'));
		const form = new FormData();
		form.append('file', file, file.name);
		return this.postForReview('ffl_core.api.extensions.inspect_upload', form)
			.then((report) => { this.upload = report; this.renderReview(report); },
				(msg) => frappe.msgprint({ title: __('Cannot use this file'), message: frappe.utils.escape_html(msg), indicator: 'red' }))
			.finally(() => this.checking($u, ''));
	}
	inspectGit(url, ref) {
		const $u = this.$root.find('.xt-upload');
		const $err = $u.find('.xt-git-err').prop('hidden', true).text('');
		if (!url || !ref) { $err.text(__('Enter the repository address and a tag or branch.')).prop('hidden', false); return; }
		this.checking($u, __('Fetching and checking the package. This can take a minute…'));
		return this.postForReview('ffl_core.api.extensions.inspect_git', JSON.stringify({ url, ref }), { 'Content-Type': 'application/json' })
			.then((report) => { this.upload = report; this.renderReview(report); },
				(msg) => $err.text(msg).prop('hidden', false))
			.finally(() => this.checking($u, ''));
	}
	renderReview(r) {
		const e = frappe.utils.escape_html;
		const $r = this.$root.find('.xt-review').empty();
		const errors = (r.findings || []).filter((f) => f.level === 'error');
		const warns = (r.findings || []).filter((f) => f.level !== 'error');
		const { mode, blocked } = xtReviewMode(r);
		const up = r.upgrade;
		const perms = this.permsOf(r);
		const git = r.source && r.source.type === 'git' ? r.source : null;
		const origin = git
			? `${e(git.url)}@${e(git.ref)}, ${__('commit {0}', [e(String(git.commit || '').slice(0, 7))])}` : e(r.filename || '');
		const badge = (label, theme) => frappe.ui.badge.html({ label, theme });
		$r.html(`
			<div class="xt-card">
				<div class="xt-body">
					<div class="xt-head"><span class="xt-name">${e(r.title || r.app_id || __('Unknown package'))}</span> <span>${up ? __('{0} to {1}', [e(up.from), e(up.to)]) : e(r.version || '')}</span>
						${r.ok ? '' : badge(errors.length === 1 ? __('1 problem') : __('{0} problems', [errors.length]), 'red')} ${up && !up.allowed ? badge(__('Cannot upgrade'), 'red') : ''}</div>
					<div class="xt-muted">${e(r.publisher || __('Unknown publisher'))}${r.publisher_id ? ` (${e(r.publisher_id)})` : ''}, ${e(r.app_id || '')}, ${origin}</div>
					${up && !up.allowed ? `<div class="xt-bad" role="alert">${__('This package cannot replace the version on this server: {0}', [e(up.reason || '')])}</div>` : ''}
					${!up && r.on_bench ? `<div class="xt-bad" role="alert">${__('{0} is already on this server. Uninstall it first.', [e(r.app_id)])}</div>` : ''}
					${errors.length ? `<div class="xt-bad"><b>${__('Fix these before it can be installed')}</b>${this.findings(errors)}</div>` : ''}
					${warns.length ? `<div><b>${__('Notes for the developer')}</b>${this.findings(warns)}</div>` : ''}
					${up ? this.permissionDiff(r) : perms.length ? `<div class="xt-kv"><span class="k">${__('Permissions')}</span>${this.permList(perms)}</div>` : ''}
					${up ? this.notesFold(up) : ''}
					${blocked ? '' : `<p class="xt-warn">${__('This package has not been reviewed. Once installed it can read and change everything in this POS, so install it only if you trust the developer.')}</p>
					<div class="xt-kv">
						<span class="k">${__('What happens')}</span><span class="v">${mode === 'upgrade'
							? __('A database backup is taken, version {0} replaces {1} on the server and the database is updated. The POS keeps working, and the data stays.', [e(up.to), e(up.from)])
							: __('It is installed and turned on. The POS keeps working.')}</span>
					</div>`}
					<div class="xt-confirm">
						<label for="xt-confirm-id">${__('Type {0} to confirm', [e(r.app_id || '')])}</label>
						<input type="text" id="xt-confirm-id" class="form-control" autocomplete="off" ${blocked ? 'disabled' : ''}>
						<button type="button" class="btn btn-primary btn-sm xt-install-upload" disabled>${mode === 'upgrade' ? __('Upgrade to {0}', [e(up.to)]) : __('Install {0}', [e(r.title || r.app_id || '')])}</button>
					</div>
				</div>
			</div>`);
		const $btn = $r.find('.xt-install-upload');
		const $in = $r.find('#xt-confirm-id');
		$in.on('input', () => $btn.prop('disabled', blocked || $in.val().trim() !== r.app_id));
		$btn.on('click', () => (mode === 'upgrade' ? this.confirmUpgrade(r, $in.val().trim()) : this.installUpload(r, $in.val().trim())));
	}
	findings(list) {
		const e = frappe.utils.escape_html;
		return `<ul>${list.map((f) => `<li>${f.path ? `${e(f.path)}${f.line ? ':' + f.line : ''}: ` : ''}${e(f.message)} (${e(f.rule)})</li>`).join('')}</ul>`;
	}
	// The release notes between the two versions, folded. The package is not
	// installed yet: frappe.markdown's allow-list already drops script and event
	// attributes; images go too, so opening the card fetches nothing from hosts
	// the package names.
	notesFold(up, { open = false } = {}) {
		const e = frappe.utils.escape_html;
		if (!up.release_notes) return `<div class="xt-muted">${__('No release notes for this version.')}</div>`;
		const doc = new DOMParser().parseFromString(window.gunstore.renderReleaseNotes([[up.to, up.release_notes]]), 'text/html');
		doc.querySelectorAll('img').forEach((img) => img.remove());
		return `<details class="xt-fold"${open ? ' open' : ''}><summary>${__('Release notes, {0} to {1}', [e(up.from), e(up.to)])}</summary><div class="xt-fold-body">${doc.body.innerHTML}</div></details>`;
	}
	// Update: the server downloads the package from the update service and checks
	// it; one confirm (what changes, when) and it upgrades. Two clicks.
	update(row) {
		const e = frappe.utils.escape_html;
		frappe.call({
			method: 'ffl_core.api.extensions.fetch_update', args: { extension: row.name },
			freeze: true, freeze_message: __('Downloading {0} {1}…', [e(row.title || row.name), e(row.update.version)]),
		}).then((res) => {
			const r = res && res.message;
			if (!r) return;
			const { blocked } = xtReviewMode(r);
			if (blocked || !r.upgrade) {
				const errors = (r.findings || []).filter((f) => f.level === 'error');
				const message = !r.upgrade ? e(__('{0} is no longer on this server. Refresh the page.', [row.name]))
					: !r.ok ? `${e(__('The package does not pass the checks:'))}${this.findings(errors)}`
						: e(r.upgrade.reason || '');
				frappe.msgprint({ title: __('Cannot update'), message, indicator: 'red' });
				return this.load();
			}
			this.confirmUpgrade(r, r.app_id, { fromUpdate: true });
		});
	}
	confirmUpgrade(r, confirmId, opts = {}) {
		const e = frappe.utils.escape_html;
		const up = r.upgrade;
		// From the update service there was no review card: what changes goes in the dialog.
		const extra = opts.fromUpdate ? `${this.notesFold(up, { open: true })}${this.permissionDiff(r)}` : '';
		const d = new frappe.ui.Dialog({
			title: __('Upgrade {0} to {1}?', [e(r.title || r.app_id), e(up.to)]),
			fields: [{ fieldtype: 'HTML', options: `
				<p>${__('Do this when no sale is in progress, best outside business hours.')}</p>
				<div class="xt-kv">
					<span class="k">${__('First')}</span><span class="v">${__('A database backup is taken automatically.')}</span>
					<span class="k">${__('Then')}</span><span class="v">${__('Version {0} replaces {1} and the database is updated. Its data is kept.', [e(up.to), e(up.from)])}</span>
				</div>${extra}` }],
			primary_action_label: __('Back up and upgrade'),
			primary_action: () => { d.hide(); this.installUpload(r, confirmId, { keepUpload: !!opts.fromUpdate }); },
			secondary_action_label: __('Cancel'),
			secondary_action: () => d.hide(),
		});
		d.$wrapper.addClass('xt-dialog');
		d.show();
	}
	installUpload(r, confirmId, { keepUpload = false } = {}) {
		const title = frappe.utils.escape_html(r.title || r.app_id);
		const row = ((this.data && this.data.extensions) || []).find((x) => x.name === r.app_id);
		const before = row ? { job_state: row.job_state, job_message: row.job_message, version: row.version } : null;
		return frappe.xcall('ffl_core.api.extensions.install_upload', { sha256: r.sha256, confirm_id: confirmId })
			.then((res) => {
				frappe.show_alert({ message: res && res.mode === 'upgrade'
					? __('Upgrading {0}. The POS keeps working.', [title])
					: __('Installing {0}.', [title]), indicator: 'blue' });
				if (!keepUpload) {                             // an Update from a card leaves the Upload tab as it was
					this.upload = null;
					this.tab = 'installed';
					this.$root.find('.xt-upload').empty();     // the next visit starts from a clean form
				}
				this.stagingWatch = { app_id: r.app_id, sha256: r.sha256, title: r.title, mode: res && res.mode, since: Date.now(), before };
				return this.load();
			})
			.catch(() => this.load());
	}
	openSettings(links) {
		if (links.length === 1) return frappe.set_route('Form', links[0].doctype);
		const d = new frappe.ui.Dialog({ title: __('Settings'), fields: [{ fieldtype: 'HTML', options: links.map((l) =>
			`<a class="btn btn-default btn-sm" style="margin:0 6px 6px 0" href="/app/${frappe.router.slug(l.doctype)}">${frappe.utils.escape_html(l.label || l.doctype)}</a>`).join('') }] });
		d.show();
	}
	releaseNotes(row) {
		const title = frappe.utils.escape_html(row.title || row.name);
		return frappe.xcall('ffl_core.api.extensions.release_notes', { extension: row.name }, 'GET').then((entries) => {
			const html = window.gunstore.renderReleaseNotes(entries)
				|| `<p>${__('No release notes.')}</p>`;
			frappe.msgprint({ title: __('{0} release notes', [title]), message: html, wide: true });
		});
	}

	// --- styles -----------------------------------------------------------
	static css() {
		return `
			.xt-wrap{max-width:1100px;margin:0 auto;padding:4px 16px 40px}
			.xt-bar{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;margin-bottom:12px}
			.xt-auto{margin-left:auto}
			.xt-status,.xt-muted,.xt-kv .k{color:var(--text-muted)}
			.xt-warn{color:var(--text-on-orange)} .xt-bad{color:var(--text-on-red)}
			.xt-list{display:flex;flex-direction:column;gap:12px}
			.xt-foot{margin-top:16px}
			.xt-card{display:flex;gap:16px;padding:12px 16px;border:1px solid var(--border-color);border-radius:var(--border-radius-md)}
			.xt-body{flex:1;min-width:0;display:flex;flex-direction:column;gap:4px;overflow-wrap:anywhere}
			.xt-head{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center}
			.xt-name{font-weight:600;font-size:14px;color:var(--heading-color)}
			.xt-desc{max-width:80ch}
			.xt-meta{display:flex;flex-wrap:wrap;gap:4px 16px}
			.xt-link,.xt-fold summary{padding:0;border:0;background:none;color:var(--text-muted);text-decoration:underline;cursor:pointer}
			.xt-link:focus-visible,.xt-fold summary:focus-visible{outline:2px solid var(--blue-500);outline-offset:2px}
			.xt-fold[open]{flex-basis:100%}
			.xt-fold-body{max-height:320px;overflow:auto}
			.xt-fold-body :is(h1,h2,h3,h4,h5,h6){font-size:13px;font-weight:600;margin:10px 0 4px}
			.xt-perms{margin:4px 0;padding-left:18px}
			.xt-kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;margin:8px 0}
			.xt-kv .xt-perms{margin-top:0}
			.xt-backup{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;margin-top:4px}
			.xt-backup code{padding:0;background:none;color:inherit}
			.xt-actions{display:flex;align-items:center;align-self:flex-start;gap:8px}
			.xt-switch{display:inline-flex;align-items:center;gap:6px;margin:0 8px;cursor:pointer}
			.xt-git{margin:20px 0}
			.xt-git-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,200px) auto;gap:8px;align-items:end;margin:8px 0}
			.xt-confirm{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 8px;max-width:520px;margin-top:8px}
			.xt-confirm label{grid-column:1 / -1;margin:0}
			@media (max-width:768px){
				.xt-card{flex-direction:column}
				.xt-kv,.xt-git-row,.xt-confirm{grid-template-columns:minmax(0,1fr)}
				.xt-wrap .btn,.xt-link,.xt-switch{min-height:44px;min-width:44px}
				.xt-fold summary{padding-block:12px}
				.xt-dialog .modal-footer .btn{min-height:44px}
				.xt-dialog .modal-header .btn-modal-close{min-height:44px;min-width:44px}
			}`;
	}
};

// Node unit tests import the pure kernel. Harmless in the browser, where `module` is undefined.
if (typeof module !== 'undefined' && module.exports) {
	module.exports = {
		xtCardState, xtBusyKind, xtRestartBanner, xtPaused, xtSplitBackup, xtFailedNote, xtAgentFailure, xtQuietPoll, xtOutage,
		xtReviewMode, xtPermissionDiff, xtStagingSettled, xtTargetVersion, xtUpdateOffer, xtUpdateServiceMissing, xtAutoUpdateSwitch,
	};
}
