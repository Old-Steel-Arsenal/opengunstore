// Receive Goods — single-page scanner-driven workflow.
//
// Flow:
//   1. Pick supplier (Link to Supplier; FFL gate enforced server-side).
//   2. Date is prefilled to now.
//   3. Scan or type barcode → backend resolves to Item.
//      - If item is a firearm, a per-serial textarea appears.
//      - Else, just qty + rate.
//   4. Click "Add to Receipt" → line appended; scanner re-focused.
//   5. Click "Submit & Receive" → backend creates + submits PR.
//      Existing PR hooks fire: FFL gate, Acquisition creation, FastBound enqueue.
//      Bought from a private seller: one confirmation first, how the seller was
//      paid (Cash already picked), booked with the receipt.

// The zero-cost tiers below are a PURE KERNEL (no DOM, no frappe, no __()),
// unit-tested under Node in tests/js/receive_zero_cost.test.js — same split as
// the Sales Report column picker. The `rg`/`RG_` prefix keeps these out of the
// way of the other page scripts, which share one global scope.
//
// The SERVER is the authority (ffl_core.api.receive_goods._resolve_line_cost
// re-runs every one of these checks and refuses what this cannot see). This copy
// exists so the receiver learns about a bad cost while the card is still open,
// instead of after Submit — never so the page can decide the server would agree.

// Mirrors ffl_core.setup.zero_cost.ZERO_COST_REASONS / OTHER_REASON. Mirrored
// rather than fetched, the same way this page already mirrors the Suffix and
// firearm-Type vocabularies: the server owns the list (it refuses anything
// outside it), and a dropdown that can fail to load is a dropdown that can make
// the only legal path for a genuinely-free gun unreachable. Drift is pinned by
// tests/test_receive_goods_front_end.py, which reads both sides.
const RG_ZERO_COST_REASONS = [
	'Supplier gift',
	'Promotional item',
	'Warranty replacement',
	'Sample',
	'Other',
];
// The one reason that cannot stand alone (server: zero_cost.OTHER_REASON).
const RG_ZERO_COST_OTHER = 'Other';

// Mirrors ffl_core.firearm.CONSIGNMENT_ACQUISITION_TYPES. NOT `=== 'Consignment'`:
// the Acquisition Type dropdown is filled at runtime from FastBound's SmartList
// (_loadAcquireTypes), so an equality here stops matching the day the spelling
// gains a capital or a space — and on this page that would ask a consignor's
// legitimately-$0 gun to be "confirmed free", which it is not. Fixed set rather
// than a substring test, for the same reason the server's frozenset is one:
// "Consignment Out" is a disposition of OUR stock and must never read as "a
// consignor owns this".
const RG_CONSIGNMENT_ACQUISITION_TYPES = ['consignment'];

function rgIsConsignmentAcquisitionType(value) {
	return RG_CONSIGNMENT_ACQUISITION_TYPES.includes(
		String(value === null || value === undefined ? '' : value).trim().toLowerCase());
}

// What (if anything) is wrong with this line's cost — '' when the server will
// take it, otherwise a code the page turns into wording (_costGapMessage).
//
// `ctx` is {is_transfer, acquisition_type}. The arms mirror the server's, minus
// the one this page cannot produce: the server also has an "absent rate" arm for
// payload callers (the MCP tool, the distributor bridge), while the Cost box
// here always yields a number — an empty box arrives as 0 and lands on the
// confirm-or-enter arm below. Unreadable input is coerced the way the server's
// flt() coerces it: to 0, which is the arm that asks rather than the one that
// waves through.
function rgLineCostGap(line, ctx) {
	// A customer's gun is received into custody at $0 by the server whatever the
	// card says, so there is nothing to confirm and nothing to ask for.
	if (ctx && ctx.is_transfer) return '';
	const rate = parseFloat(line.rate) || 0;
	const confirmed = line.zero_cost_confirmed ? 1 : 0;
	const reason = (line.zero_cost_reason || '').trim();
	const note = (line.zero_cost_note || '').trim();
	if (rate < 0) return 'negative';
	if (rate > 0 && rgIsConsignmentAcquisitionType(ctx && ctx.acquisition_type)) return 'cost_on_consignment';
	// A price and an "it was free" tick contradict each other; trust neither.
	if (rate > 0) return confirmed ? 'cost_with_free_tick' : '';
	// rate == 0 — the fork this whole guard exists for. The store never bought a
	// consignor's gun, so $0 there is the fact, not an omission: that line
	// stays submittable untouched, which is the constraint the original code
	// declined to add a blanket "cost > 0" rule for.
	if (rgIsConsignmentAcquisitionType(ctx && ctx.acquisition_type)) return '';
	if (!confirmed) return 'unconfirmed_zero';
	if (!reason) return 'no_reason';
	// Membership is not re-checked here: the dropdown can only offer the list
	// above. The server checks it, for the callers that are not this page.
	if (reason === RG_ZERO_COST_OTHER && !note) return 'other_needs_note';
	return '';
}

// The cost a new card opens with. A consignor's gun opens at $0: the store is not buying it.
function rgOpeningCost(item, cand, acquisitionType) {
	if (rgIsConsignmentAcquisitionType(acquisitionType)) return 0;
	return (cand && cand.unit_cost) || item.last_rate || 0;
}

// What the distributor catalog asks for an item picked from the list that the store never bought: the list
// carries only the item's own last cost, so the lookup a scan uses is asked once. 0 without an answer.
async function rgCatalogCost(item, xcall) {
	if (item._source !== 'local' || item.last_rate) return 0;
	const found = await xcall('ffl_core.api.receive_goods.lookup_item', { scan: item.item_code }).catch(() => null);
	// An item code can also be another item's barcode.
	return (found && found.item_code === item.item_code && found.last_rate) || 0;
}

// The date to show: one someone picked stays, the one the page filled in itself moves on to today.
function rgFreshDate(value, filled, today) {
	return !value || value === filled ? today : value;
}

// Parcels an extension receives itself (gunstore.extensions `incomingShipments`), listed in
// the Incoming panel beside the distributor ones. One group per switched-on extension; one that
// cannot answer keeps its last known rows and says so (`failed`).
async function rgLoadShipments(reg, boot, last) {
	const sources = !reg || !reg.enabledIds ? [] : reg.enabledIds(boot)
		.map((id) => ({ id, spec: (reg.get(id) || {}).incomingShipments }))
		.filter(({ spec }) => spec && typeof spec.load === 'function');
	return Promise.all(sources.map(async ({ id, spec }) => {
		try {
			return { id, label: spec.label || id, shipments: (await spec.load()) || [], failed: false };
		} catch (e) {
			const known = (last || []).find((g) => g.id === id);
			return { id, label: spec.label || id, shipments: known ? known.shipments : [], failed: true };
		}
	}));
}

// Scan-first receiving: every line belongs to a bucket —
// an open Distributor Order ({kind: 'do', name}: the goods are held for that order),
// an outside-POS Distributor Invoice ({kind: 'invoice', name}) or plain 'stock'.
// Pure, so the per-bucket submit can be unit-tested.
function rgBucketKey(bucket) {
	return bucket && bucket !== 'stock' ? `${bucket.kind}:${bucket.name}` : 'stock';
}

function rgBucketOf(line) {
	return line && line.bucket ? rgBucketKey(line.bucket) : 'stock';
}

// A candidate (match_incoming's, or the one a staged row carries as do_meta) is an
// order's unless it says it is an invoice's.
function rgCandKind(cand) {
	return cand && cand.kind === 'invoice' ? 'invoice' : 'do';
}

function rgCandBucket(cand) {
	return rgCandKind(cand) === 'invoice'
		? { kind: 'invoice', name: cand.invoice_name } : { kind: 'do', name: cand.do_name };
}

function rgCandLabel(cand) {
	return (cand && (cand.label || cand.do_name)) || '';
}

// Units the session already holds for an order/invoice line: confirmed rows (a staged
// row nobody has scanned yet does not count) plus the card being filled in.
function rgSessionQtyFor(lines, pending, lineName) {
	const inLines = (lines || [])
		.filter((l) => l.do_line === lineName && !(l.staged && !l.ticked))
		.reduce((s, l) => s + (l.qty || 0), 0);
	const inPending = (pending && pending.do_line === lineName) ? (pending.qty || 0) : 0;
	return inLines + inPending;
}

// The staged outside-POS invoice line a scan of this item belongs to: the next
// unconfirmed staged row (guns are one row per unit), else — once those are ticked —
// the same line again while it still has units outstanding beyond what the session
// already holds for it, so later scans keep counting up on the invoice instead of
// falling to plain stock or another order. null when there is none (or it is full).
function rgInvoiceCandidate(lines, pending, itemCode) {
	const rows = (lines || []).filter((l) => l.item_code === itemCode
		&& l.do_meta && rgCandKind(l.do_meta) === 'invoice');
	const open = rows.find((l) => l.staged && !l.ticked);
	if (open) return open.do_meta;
	// Every staged invoice line of the item (one invoice may list it twice, two
	// invoices may carry it), the first that still has room.
	const seen = new Set();
	for (const l of rows) {
		const cand = l.do_meta;
		if (seen.has(cand.line_name)) continue;
		seen.add(cand.line_name);
		if (rgHasRoom(cand, lines, pending)) return cand;
	}
	return null;
}

// Does this order/invoice line still have units beyond what the session holds for it?
function rgHasRoom(cand, lines, pending) {
	return !!cand && cand.outstanding - rgSessionQtyFor(lines, pending, cand.line_name) > 0;
}

// Does this Item / line take a serial per unit? A firearm always does, and so does any
// serial-tracked Item (create_receive counts serials for has_serial_no).
function rgNeedsSerials(x) {
	return !!(x && (x.is_firearm || x.has_serial_no));
}

// What is wrong with these serials for this Item / line at this qty, as a code the page
// turns into words: 'need_count' (serial-tracked: one per unit), 'used_qty' / 'used_serial'
// (a firearm that is not serial-tracked is one unit, one serial); '' when fine.
function rgSerialGap(x, qty, serials, noSerialQty) {
	if (!rgNeedsSerials(x)) return '';
	if (noSerialQty) return serials.length + noSerialQty !== Math.round(qty) ? 'need_count' : '';
	if (x.has_serial_no) return serials.length !== Math.round(qty) ? 'need_count' : '';
	if (qty !== 1) return 'used_qty';
	return serials.length !== 1 ? 'used_serial' : '';
}

// "No serial number": offered on a firearm going to store stock (a distributor's gun always has one).
function rgCanLackSerial(x) {
	return !!(x && x.is_firearm && x.has_serial_no && !x.do_line);
}

// How many of the line's guns have no serial: ticked, every gun no serial was typed for.
function rgNoSerialQty(ticked, qty, serials) {
	return ticked ? Math.max(Math.round(qty) - (serials || []).length, 0) : 0;
}

// The line's guns as the receipt list shows them.
function rgSerialsText(l) {
	const n = l.no_serial_qty || 0;
	return [...(l.serials || []), ...(n ? [n > 1 ? `NSN × ${n}` : 'NSN'] : [])].join(', ');
}

// Apply a saved line-editor form to a session line. Saving IS an answer: the row is
// marked `edited`, so a staged row the clerk has opened is no longer "never asked"
// (rgBucketItem then sends its antique answer). `edit.serials` undefined = the form has
// no serial box for this line: what the line holds is kept, never dropped.
function rgApplyLineEdit(line, edit) {
	line.qty = edit.qty;
	line.rate = edit.rate;
	if (edit.zero) {
		line.zero_cost_confirmed = edit.zero.zero_cost_confirmed || 0;
		line.zero_cost_reason = edit.zero.zero_cost_reason || '';
		line.zero_cost_note = edit.zero.zero_cost_note || '';
	}
	if (edit.sell_price !== undefined) line.sell_price = edit.sell_price;
	if (edit.consignment_commission_pct !== undefined) {
		line.consignment_commission_pct = edit.consignment_commission_pct;
	}
	if (edit.serials !== undefined) {
		line.serials = edit.serials;
		line.confirmed_serials = edit.confirmed_serials || [];
		line.no_serial_qty = edit.no_serial_qty || 0;
	}
	if (edit.service_need !== undefined) line.service_need = edit.service_need;
	if (edit.fa) Object.assign(line, edit.fa);
	line.edited = true;
	return line;
}

// One item of an order/invoice bucket's receive call. The antique flag is the
// receiver's answer, not a default: a row that was only staged (never scanned or
// edited) has not been asked, and sending its blank 0 would clear an antique Item's
// flag. A row the clerk opened and saved in the line editor (`edited`) has answered.
// Everything else is what the stock bucket sends.
function rgBucketItem(l) {
	return {
		line_name: l.do_line, qty: l.qty, serials: l.serials, rate: l.rate,
		confirmed_serials: l.confirmed_serials || [],
		manufacturer: l.manufacturer || '', model_name: l.model_name || '',
		firearm_type: l.firearm_type || '', caliber: l.caliber || '', importer: l.importer || '',
		service_need: l.service_need ? 1 : 0,
		zero_cost_confirmed: l.zero_cost_confirmed ? 1 : 0,
		zero_cost_reason: l.zero_cost_reason || '', zero_cost_note: l.zero_cost_note || '',
		sell_price: l.sell_price || 0,
		storage_location: l.storage_location || '',
		...(l.staged && !l.ticked && !l.edited ? {} : { is_antique: l.is_antique ? 1 : 0, year_made: l.year_made || 0 }),
	};
}

// The slot-filling rows of a receipt, in order, for one plan_slots call: a gun line with a
// start location fills it and the next free slots, one per serial.
function rgSlotRows(lines) {
	const rows = [];
	(lines || []).forEach((l, i) => {
		if (!l.storage_location) return;
		const guns = ((l.serials || []).length || 0) + (l.no_serial_qty || 0);
		if (guns) rows.push({ key: `line${i}`, start: l.storage_location, count: guns });
	});
	return rows;
}

function rgGroupByBucket(lines) {
	const out = {};
	(lines || []).forEach((l) => {
		const b = rgBucketOf(l);
		(out[b] = out[b] || []).push(l);
	});
	return out;
}

// Guarded so Node can require the kernel above. Harmless in the browser, where
// frappe is always defined (same device as sales_report.js).
if (typeof frappe !== 'undefined') {
	frappe.pages['receive-goods'].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({
			parent: wrapper,
			title: __('Receive Goods'),
			single_column: true,
		});

		wrapper.receive_goods_app = new ReceiveGoodsApp(page);
	};
	// The Distributor Order form hands a firearm order over with
	// route_options.distributor_order; the page stays loaded between visits, so
	// the hand-over is read on every show, not only on load.
	frappe.pages['receive-goods'].on_page_show = function (wrapper) {
		wrapper.receive_goods_app?._freshenDate();
		wrapper.receive_goods_app?._stageFromRoute();
		// Back from an extension's own receive page: what was received there is off the list.
		if (wrapper.receive_goods_app?.shipmentGroups) wrapper.receive_goods_app._loadShipments();
	};
}


class ReceiveGoodsApp {
	constructor(page) {
		this.page = page;
		this.lines = [];
		this.pending = null;
		// choices[item_code] = the order candidate picked for that item this
		// session, or 'stock' — ten magazines ask once.
		this.session = { choices: {} };
		this.$body = $(`
			<div class="ffl-receive">
				<style>
					.ffl-receive { max-width: 900px; margin: 0 auto; padding: 4px 0 80px; }
					.ffl-receive .section { border: 1px solid var(--border-color); border-radius: var(--border-radius-md);
						padding: 16px 20px 4px; margin-bottom: 16px; }
					.ffl-receive h3 { margin: 0 0 12px; font-size: 14px; font-weight: 600; }
					/* margin 0 cancels Bootstrap's -15px .row gutter so fields line up with the heading. */
					.ffl-receive .row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 12px; align-items: start; margin: 0; }
					.ffl-receive .row.three { grid-template-columns: repeat(3, minmax(0, 1fr)); }
					.ffl-receive .row.names { grid-template-columns: 2fr 1fr 2fr 1fr; }
					.ffl-receive .row.address { grid-template-columns: 2fr 1.5fr 1fr 1fr; }
					/* An individual seller hides Supplier: Source and Type take the row. */
					.ffl-receive .row:has(> #row-ffl-supplier[style*="none"]) { grid-template-columns: repeat(2, minmax(0, 1fr)); }
					.ffl-receive .helper { color: var(--text-muted); }
					.ffl-receive .warn { color: var(--orange-600); }
					.ffl-receive #p-serial-note { margin-bottom: 12px; }
					/* What is still empty is said beside Submit, not in red on a form nobody has filled in yet. */
					.ffl-receive .has-error-mandatory input { border-color: transparent !important; }
					.ffl-receive .scan-wrap { position: relative; }
					.ffl-receive .pending { border-top: 1px solid var(--border-color); padding: 16px 0 12px; }
					.ffl-receive .item-head { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; margin-bottom: 12px; }
					.ffl-receive .actions { display: flex; gap: 8px; justify-content: flex-end; }
					.ffl-receive .lines { margin-bottom: 20px; }
					.ffl-receive .lines table { width: 100%; }
					.ffl-receive .lines th, .ffl-receive .lines td { padding: 8px; border-bottom: 1px solid var(--border-color); vertical-align: top; }
					.ffl-receive .lines th { font-weight: 400; color: var(--text-muted); }
					.ffl-receive .lines th:first-child { width: 100%; }
					.ffl-receive .lines tfoot td { border-bottom: 0; font-weight: 600; }
					.ffl-receive .lines .right { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
					.ffl-receive .line-summary { cursor: pointer; }
					.ffl-receive .line-summary:hover td { background: var(--fg-hover-color); }
					.ffl-receive .line-summary.editing td { border-bottom: 0; }
					.ffl-receive .submit-bar { position: sticky; bottom: 0; background: var(--bg-color); border-top: 1px solid var(--border-color);
						padding: 12px 0; display: flex; justify-content: flex-end; align-items: center; gap: 12px; }
					@media (max-width: 600px) {
						.ffl-receive .section { padding: 12px 12px 4px; }
						.ffl-receive .row.names, .ffl-receive .row.address { grid-template-columns: repeat(2, minmax(0, 1fr)); }
						.ffl-receive .row.three, .ffl-receive #row-ffl-transfer { grid-template-columns: minmax(0, 1fr); }
						.ffl-receive .row.amounts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
						.ffl-receive .unit-cost { display: none; }
						.ffl-receive .submit-bar { padding: 12px; }
					}
					/* The incoming panel is in a Dialog, outside .ffl-receive. */
					.ffl-incoming .incoming-group { margin-bottom: 16px; }
					.ffl-incoming .incoming-group > .head, .ffl-incoming .incoming-order { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; padding: 6px 0; }
					.ffl-incoming .incoming-order { border-top: 1px solid var(--border-color); }
					.ffl-incoming .grow { flex: 1 1 240px; }
				</style>

				<div class="section">
					<h3>${__('Received from')}</h3>
					<div class="row">
						<div id="f-acquisition_source"></div>
						<div id="f-posting_date"></div>
					</div>
					<div class="row three">
						<div id="row-ffl-supplier"><div id="f-supplier"></div></div>
						<div id="f-source"></div>
						<div id="f-acquisition_type"></div>
					</div>
					<div class="row" id="row-ffl-transfer">
						<div id="f-is_ffl_transfer"></div>
						<div id="f-transfer_for_customer"></div>
					</div>
					<div id="row-individual" style="display:none">
						<div class="row three">
							<div id="f-seller_customer"></div>
							<div id="f-seller_id_type"></div>
							<div id="f-seller_id_number"></div>
						</div>
						<div class="row names">
							<div id="f-seller_first_name"></div>
							<div id="f-seller_middle_name"></div>
							<div id="f-seller_last_name"></div>
							<div id="f-seller_suffix"></div>
						</div>
						<div class="row address">
							<div id="f-seller_address_line1"></div>
							<div id="f-seller_city"></div>
							<div id="f-seller_state"></div>
							<div id="f-seller_zip"></div>
						</div>
						<div id="f-seller_id_document"></div>
					</div>
					<div class="row" id="row-consignment-commission" style="display:none">
						<div id="f-consignment_commission_pct"></div>
					</div>
				</div>

				<div class="section">
					<h3>${__('Items')}</h3>
					<div class="scan-wrap">
						<div id="f-scan"></div>
						<div class="typeahead" id="typeahead"></div>
					</div>
					<div id="pending-area"></div>
					<div class="lines" id="lines-area" style="display:none">
						<table>
							<thead>
								<tr>
									<th>${__('Item')}</th>
									<th class="right">${__('Qty')}</th>
									<th class="right unit-cost">${__('Cost')}</th>
									<th class="right">${__('Subtotal')}</th>
									<th></th>
								</tr>
							</thead>
							<tbody id="lines-tbody"></tbody>
							<tfoot><tr><td id="line-count"></td><td></td><td class="unit-cost"></td><td class="right" id="total"></td><td></td></tr></tfoot>
						</table>
					</div>
					<div id="f-notes"></div>
				</div>

				<div class="submit-bar">
					<div id="readiness" class="helper"></div>
					<button class="btn btn-primary" id="btn-submit" disabled>${__('Submit & Receive')}</button>
				</div>
			</div>
		`).appendTo(this.page.body);

		this._buildFields();
		// Start with the pickup-customer link hidden — it is revealed only by
		// the FFL Transfer checkbox, so it can never be filled in by accident.
		this._onTransferChange();
		this._loadAcquireTypes();
		this._loadReceiveSources();
		this._loadConsignmentDefault();
		this._wireKeyboard();
		this._reflectReadiness();
		this._incomingButton(0);
		this._loadIncoming();
		this.fields.scan.set_focus?.();
	}

	// A bare control in $parent. A quantity shows the decimals it has: 1, not 1.000.
	_control($parent, df) {
		const ctrl = frappe.ui.form.make_control({ parent: $parent.empty()[0], df, render_input: true });
		if (df.fieldtype === 'Float') ctrl.format_for_input = (v) => (v == null ? '' : String(v));
		ctrl.refresh();
		return ctrl;
	}

	_buildFields() {
		const f = (parent, opts) => this._control(this.$body.find(parent), opts);
		this.fields = {
			acquisition_source: f('#f-acquisition_source', {
				label: __('Acquisition Source'), fieldtype: 'Select', fieldname: 'acquisition_source',
				options: 'FFL Dealer\nIndividual', default: 'FFL Dealer', reqd: 1,
				change: () => this._onAcquisitionSourceChange(),
			}),
			supplier: f('#f-supplier', {
				label: __('Supplier'), fieldtype: 'Link', options: 'Supplier', fieldname: 'supplier',
				reqd: 1, change: () => {
					this._reflectReadiness();
					this._warnOpenOrdersFor(this.fields.supplier.get_value());
				},
			}),
			is_ffl_transfer: f('#f-is_ffl_transfer', {
				label: __('FFL Transfer (customer\'s gun)'), fieldtype: 'Check',
				fieldname: 'is_ffl_transfer',
				description: __('Received at zero cost, never put up for sale.'),
				change: () => this._onTransferChange(),
			}),
			transfer_for_customer: f('#f-transfer_for_customer', {
				label: __('Transfer for Customer'), fieldtype: 'Link', options: 'Customer',
				fieldname: 'transfer_for_customer',
				// A transfer gun arrives either way: warn about a Banned owner, never clear.
				change: () => {
					const cf = window.ffl && ffl.customerFlags;
					if (cf && cf.warn) cf.warn(this.fields.transfer_for_customer.get_value());
				},
			}),
			seller_first_name: f('#f-seller_first_name', {
				label: __('Seller First Name'), fieldtype: 'Data', fieldname: 'seller_first_name', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_middle_name: f('#f-seller_middle_name', {
				label: __('Seller Middle Name'), fieldtype: 'Data', fieldname: 'seller_middle_name',
			}),
			seller_last_name: f('#f-seller_last_name', {
				label: __('Seller Last Name'), fieldtype: 'Data', fieldname: 'seller_last_name', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_suffix: f('#f-seller_suffix', {
				label: __('Suffix'), fieldtype: 'Select', fieldname: 'seller_suffix',
				options: '\nJr\nSr\nII\nIII\nIV\nV\nVI',
			}),
			seller_customer: f('#f-seller_customer', {
				label: __('Seller (Customer)'), fieldtype: 'Link', options: 'Customer', fieldname: 'seller_customer', reqd: 1,
				change: () => this._onSellerChange(),
			}),
			seller_id_type: f('#f-seller_id_type', {
				label: __('Seller ID Type'), fieldtype: 'Select', fieldname: 'seller_id_type', reqd: 1,
				options: '\nDriver License\nState ID\nPassport\nMilitary ID\nOther',
				change: () => this._reflectReadiness(),
			}),
			seller_address_line1: f('#f-seller_address_line1', {
				label: __('Street Address'), fieldtype: 'Data', fieldname: 'seller_address_line1', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_city: f('#f-seller_city', {
				label: __('City'), fieldtype: 'Data', fieldname: 'seller_city', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_state: f('#f-seller_state', {
				label: __('State'), fieldtype: 'Select', fieldname: 'seller_state', reqd: 1,
				options: [''].concat(frappe.boot.ffl_us_states || []).join('\n'),
				change: () => this._reflectReadiness(),
			}),
			seller_zip: f('#f-seller_zip', {
				label: __('ZIP'), fieldtype: 'Data', fieldname: 'seller_zip', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_id_number: f('#f-seller_id_number', {
				label: __('Seller ID Number'), fieldtype: 'Data', fieldname: 'seller_id_number', reqd: 1,
				change: () => this._reflectReadiness(),
			}),
			seller_id_document: f('#f-seller_id_document', {
				label: __('Seller ID Document'), fieldtype: 'Attach', fieldname: 'seller_id_document',
			}),
			source: f('#f-source', {
				label: __('Source'), fieldtype: 'Select', fieldname: 'source',
				options: '',
				reqd: 1, change: () => this._reflectReadiness(),
			}),
			acquisition_type: f('#f-acquisition_type', {
				label: __('Acquisition Type'), fieldtype: 'Select', fieldname: 'acquisition_type',
				options: '',
				change: () => this._onAcquisitionTypeChange(),
			}),
			consignment_commission_pct: f('#f-consignment_commission_pct', {
				label: __('Consignment Commission %'), fieldtype: 'Percent', fieldname: 'consignment_commission_pct',
				description: __('For the guns you add after this.'),
			}),
			posting_date: f('#f-posting_date', {
				label: __('Date'), fieldtype: 'Date', fieldname: 'posting_date',
				default: frappe.datetime.now_date(), reqd: 1,
			}),
			scan: f('#f-scan', {
				label: __('Barcode / Item Code'), fieldtype: 'Data', fieldname: 'scan',
				change: () => {},  // we handle Enter explicitly
			}),
			notes: f('#f-notes', {
				label: __('Notes'), fieldtype: 'Small Text', fieldname: 'notes',
			}),
		};
		this._sizeTextarea(this.fields.notes, 2);
		this._freshenDate();
		this.fields.acquisition_source.set_value('FFL Dealer');
	}

	// A tab left open overnight must not date today's goods yesterday.
	_freshenDate() {
		const field = this.fields.posting_date;
		const today = frappe.datetime.now_date();
		const date = rgFreshDate(field.get_value(), this._filledDate || today, today);
		if (date !== field.get_value()) field.set_value(date);
		this._filledDate = today;
	}

	// The date to book: a date set on the box is only there a moment later, so it is worked out here.
	_postingDate() {
		return rgFreshDate(this.fields.posting_date.get_value(), this._filledDate, frappe.datetime.now_date());
	}

	_onAcquisitionSourceChange() {
		// FFL Dealer → show the FFL supplier picker (required). Individual →
		// hide it, show the seller Customer + ID fields (required instead). The
		// server uses a generic "Individual Seller" placeholder supplier.
		const individual = this.fields.acquisition_source.get_value() === 'Individual';
		this.$body.find('#row-ffl-supplier').toggle(!individual);
		this.$body.find('#row-individual').toggle(individual);
		// The transfer row is hidden for a private-party purchase, as the
		// pickup-customer field was before it moved out of the supplier row: a
		// customer transfer arrives FROM ANOTHER FFL, never from an individual
		// seller. Untick on the way out rather than merely hiding it — a hidden
		// but still-ticked box would keep sending is_ffl_transfer=1 and receive
		// a bought gun into custody at zero cost.
		this.$body.find('#row-ffl-transfer').toggle(!individual);
		if (individual && this._isTransfer()) {
			this.fields.is_ffl_transfer.set_value(0);
			this._onTransferChange();
		}
		this.fields.supplier.df.reqd = individual ? 0 : 1;
		this.fields.supplier.refresh();
		this._reflectReadiness();
	}

	_isTransfer() {
		return !!(this.fields.is_ffl_transfer && this.fields.is_ffl_transfer.get_value());
	}

	_onTransferChange() {
		// The pickup-customer link only makes sense on a transfer, and a value
		// sitting there WITHOUT the box ticked is refused by the server rather
		// than guessed at — so hide it, and clear it on the way out so an
		// un-ticked form can never carry a stale customer into the payload.
		const transfer = this._isTransfer();
		this.$body.find('#f-transfer_for_customer').toggle(transfer);
		if (!transfer) this.fields.transfer_for_customer.set_value('');
		// Cost is a REQUIRED box on every line card, which is the whole reason a
		// transfer ever carried a made-up number: staff had to type something to
		// submit. On a transfer the server forces 0 regardless, so stop asking.
		// An already-open pending card is updated in place (the same df-mutate +
		// refresh idiom _onAcquisitionSourceChange uses on the supplier field)
		// rather than rebuilt, so ticking the box mid-entry doesn't discard the
		// serials and firearm details already typed into it.
		if (this.pending && this.pending.rateCtrl) {
			this.pending.rateCtrl.df.reqd = transfer ? 0 : 1;
			this.pending.rateCtrl.df.read_only = transfer ? 1 : 0;
			if (transfer) {
				this.pending.rate = 0;
				this.pending.rateCtrl.set_value(0);
			}
			this.pending.rateCtrl.refresh();
		}
		if (this.pending && this.pending.sellPriceCtrl) {
			this.pending.sellPriceCtrl.df.read_only = transfer ? 1 : 0;
			if (transfer) {
				this.pending.sell_price = 0;
				this.pending.sellPriceCtrl.set_value(0);
			}
			this.pending.sellPriceCtrl.refresh();
		}
		// The zero-cost trio follows the Cost box for the same reason: on a
		// transfer the store did not buy the gun, so "was it free?" has no
		// meaning and gets neither asked nor kept. sync() hides it AND wipes what
		// is ticked, so un-ticking the transfer box mid-entry cannot leave a
		// stale confirmation behind on the card.
		if (this.pending && this.pending.zeroCost) this.pending.zeroCost.sync();
		// Un-ticking does NOT silently convert already-added transfer lines into
		// $0 purchases: each one is marked as needing a real cost, and the submit
		// button stays disabled until it either has one or says why it is free
		// (open the line — the row editor carries the same escape hatch the card
		// does). Deliberately per-line rather than a blanket "cost must be > 0"
		// rule — a consignment line is legitimately $0 and must stay
		// submittable.
		if (!transfer) {
			this.lines.forEach((l) => {
				if (l.custody_zeroed) {
					l.custody_zeroed = 0;
					l.needs_cost = 1;
				}
			});
		}
		this._renderLines();
		this._reflectReadiness();
	}

	// Is this receipt a consignor's stock coming in? Through the shared
	// vocabulary predicate, NOT `=== 'Consignment'` — see RG_CONSIGNMENT_*
	// above. Every consignment-gated behaviour on this page (the commission %
	// fields AND the zero-cost question) now reads the same answer, because a
	// spelling one of them recognised and the other did not would collect a
	// commission on a gun it then refused at $0, or the reverse.
	_isConsignmentIntake() {
		return rgIsConsignmentAcquisitionType(
			this.fields.acquisition_type && this.fields.acquisition_type.get_value());
	}

	_onAcquisitionTypeChange() {
		// Consignment intake collects a commission %: reveal the receipt-level
		// default field only for a Consignment acquisition (hidden otherwise).
		// The per-line overrides in the pending / edit cards gate on the same value.
		const isConsignment = this._isConsignmentIntake();
		this.$body.find('#row-consignment-commission').toggle(isConsignment);
		// Whether a $0 line needs confirming is decided by this dropdown, so an
		// open card must re-ask (or stop asking) the moment it changes — an error
		// naming a box that is not on screen is the failure this feature exists
		// to remove — and already-added $0 lines can become invalid, which the
		// readiness gate is what surfaces.
		if (this.pending && this.pending.zeroCost) this.pending.zeroCost.sync();
		this._reflectReadiness();
	}

	_loadConsignmentDefault() {
		// Pre-fill the receipt-level commission % from the store default in FFL
		// Settings (fallback 20). This seeds every consignment firearm line; the
		// operator can override per gun. Toggle once here so the initial show/hide
		// matches the (async-restored) acquisition type.
		frappe.db.get_single_value('FFL Settings', 'consignment_default_commission_pct').then((val) => {
			const pct = parseFloat(val);
			this.fields.consignment_commission_pct.set_value(pct > 0 ? pct : 20);
			this._onAcquisitionTypeChange();
		});
	}

	// Banned box / alerts (customer_flags.js) for a customer picked here; a Banned
	// one is cleared from the field. Promise<boolean>: may the page go on with them.
	_guardCustomer(field) {
		const cf = window.ffl && ffl.customerFlags;
		if (!(cf && cf.guardControl)) return Promise.resolve(true);
		return cf.guardControl(this.fields[field]).then((ok) => { this._reflectReadiness(); return ok; });
	}

	async _onSellerChange() {
		const before = this._seller;
		const seller = this._seller = this.fields.seller_customer.get_value() || '';
		this._reflectReadiness();
		// Name, address and ID on the form are the seller's before: none of it goes
		// into the bound book under another one.
		if (before && before !== seller) {
			await Promise.all(Object.keys(this.fields)
				.filter((f) => f.startsWith('seller_') && f !== 'seller_customer')
				.map((f) => this.fields[f].set_value('')));
		}
		if (await this._guardCustomer('seller_customer')) this._prefillSellerName();
	}

	_prefillSellerName() {
		// Best-effort head start via the shared server-side splitter
		// (ffl_core.api.trade_in.seller_defaults) — one home for the
		// suffix-aware name split, shared with the POS Trade-in dialog, so
		// "pat lee IV Sampleton" prefils as first/middle/last + suffix
		// instead of dumping "lee IV Sampleton" into the last name.
		const cust = this.fields.seller_customer.get_value();
		if (!cust) return;
		if (this.fields.seller_first_name.get_value() || this.fields.seller_last_name.get_value()) return;
		frappe.call({
			method: 'ffl_core.api.trade_in.seller_defaults',
			args: { customer: cust },
			callback: (r) => {
				const d = r.message || {};
				if (this.fields.seller_customer.get_value() !== cust) return;
				if (!d.source_first_name && !d.source_last_name) return;
				this.fields.seller_first_name.set_value(d.source_first_name || '');
				this.fields.seller_middle_name.set_value(d.source_middle_name || '');
				this.fields.seller_last_name.set_value(d.source_last_name || '');
				this.fields.seller_suffix.set_value(d.source_suffix || '');
				// Address parts: fill only what's empty; the state dropdown is
				// overwritten so its TX default can't mask an out-of-state seller.
				[['seller_address_line1', 'source_address_line1'],
					['seller_city', 'source_city'],
					['seller_zip', 'source_zip']].forEach(([field, key]) => {
					if (d[key] && !this.fields[field].get_value()) {
						this.fields[field].set_value(d[key]);
					}
				});
				if (d.source_state) this.fields.seller_state.set_value(d.source_state);
				this._reflectReadiness();
			},
		});
	}

	_loadAcquireTypes() {
		// Populate the Acquisition Type dropdown from FastBound's synced
		// AcquireType list. Soft-coupled to ffl_integrations: silent on failure.
		// Preserves a value the cashier picked before this async sync resolved
		// — Frappe's Select.refresh() clears the value when it's not in the
		// new options list; unshift it back in (ffl.loadSelectOptions).
		this._loadControlOptions('acquisition_type', 'ffl_integrations.fastbound.client_api.get_acquire_types', true);
	}

	_loadReceiveSources() {
		// Populate the Source dropdown from FFL Settings → Receive Sources.
		// Admin-managed list (one per line); edits take effect on next page load.
		// Same unshift-current pattern as _loadAcquireTypes above.
		this._loadControlOptions('source', 'ffl_core.api.receive_goods.get_receive_sources', false);
	}

	// A bare page control: set df.options and refresh, then put the value back.
	_loadControlOptions(field, method, quiet) {
		ffl.loadSelectOptions({
			method, quiet,
			get: () => { const c = this.fields[field]; return c && c.get_value && c.get_value(); },
			set: (options, cur) => {
				const c = this.fields[field];
				if (!c) return;
				c.df.options = options;
				c.refresh();
				if (cur) c.set_value(cur);
			},
		});
	}

	_wireKeyboard() {
		// Item search is the shared ffl.FirearmItemPicker (local + RSR catalog +
		// promote / create). onSelect funnels the picked/created item into the same
		// pending-card flow used before the extraction.
		this._itemPicker = new ffl.FirearmItemPicker({
			$input: this.fields.scan.$input,
			$dropdown: this.$body.find('#typeahead'),
			onSelect: (item) => this._matchThenShow(item),
		});

		this.$body.find('#btn-submit').on('click', () => this._submitBuckets());
		// Typed in since the card / the line editor opened (values the page fills in fire no event).
		this.$body.find('#pending-area').on('input change', () => { this._cardTouched = true; });
		this.$body.find('#lines-tbody').on('input change', () => { this._lineTouched = true; });
	}

	// Would another item's card take the place of one somebody has filled in?
	_cardInUse() {
		if (!this.pending || !this._cardTouched) return false;
		frappe.msgprint(__('{0} is not on the receipt yet. Add it or cancel it first.',
			[frappe.utils.escape_html(this.pending.item_name)]));
		return true;
	}

	_lineOpen() { return Object.keys(this._editing || {}).length > 0; }

	// Would the lines be drawn again over an editor with changes in it?
	_lineInUse() {
		if (!this._lineTouched || !this._lineOpen()) return false;
		frappe.msgprint(__('The changes to the open line are not saved. Save or cancel them first.'));
		return true;
	}

	// ------------------------------------------------ scan-first

	// Before the card opens, ask which open Distributor Order this unit belongs
	// to. One candidate → "hold it for this order?" (Enter = yes); several → pick;
	// none → plain stock. The answer for an item is remembered for the session.
	_matchThenShow(item, opts = {}) {
		if (this._cardInUse()) return;
		if (this._isTransfer() || this.fields.acquisition_source.get_value() === 'Individual') {
			// A customer's gun / a private seller is never a distributor parcel.
			this._showPending(item);
			return;
		}
		let remembered = this.session.choices[item.item_code];
		// A remembered order line that this session has since filled is asked about again
		// (match_incoming only offers lines with room), not silently over-received.
		if (remembered && remembered !== 'stock' && !rgHasRoom(remembered, this.lines, this.pending)) {
			delete this.session.choices[item.item_code];
			remembered = null;
		}
		if (remembered) {
			this._showPending(item, remembered === 'stock' ? null : remembered);
			return;
		}
		// An item of a staged outside-POS invoice goes to that invoice line (no order
		// lookup) until the line is full; "change" skips this for the one scan.
		const invoiceCand = opts.skipInvoice ? null : this._invoiceCandidate(item);
		if (invoiceCand) { this._showPending(item, invoiceCand); return; }
		frappe.call({
			method: 'ffl_integrations.distributor.receive_bridge.match_incoming',
			args: { item_code: item.item_code },
			callback: (r) => {
				const cands = ((r.message || {}).candidates || [])
					.filter((c) => c.outstanding - this._sessionQtyFor(c.line_name) > 0);
				if (!cands.length) {
					// "Change" away from an invoice to plain stock is remembered, or the
					// next scan would offer the invoice line again.
					if (opts.skipInvoice) this.session.choices[item.item_code] = 'stock';
					this._showPending(item);
					return;
				}
				this._askBucket(item, cands);
			},
			error: () => this._showPending(item),
		});
	}

	_invoiceCandidate(item) {
		return rgInvoiceCandidate(this.lines, this.pending, item.item_code);
	}

	// Units already in this session against an order line, so the next scan of
	// the same item rolls to the next order once a line is full.
	_sessionQtyFor(lineName) {
		return rgSessionQtyFor(this.lines, this.pending, lineName);
	}

	// Where a distributor's unit goes, as plain text: "Held for Pat, order DO-1, parcel 2".
	_bucketText(cand) {
		const label = rgCandLabel(cand);
		const text = rgCandKind(cand) === 'invoice' ? __('Invoice {0}', [label])
			: cand.customer_name ? __('Held for {0}, order {1}', [cand.customer_name, label])
			: __('Restock order {0}', [label]);
		return cand.package_index ? `${text}, ${__('parcel {0}', [cand.package_index])}` : text;
	}

	_askBucket(item, cands) {
		const esc = frappe.utils.escape_html;
		const first = cands[0];
		const line = (c) => esc([c.customer_name || __('Restock'), `${c.distributor} ${c.do_name}`,
			c.package_index && __('parcel {0}', [c.package_index]),
			__('{0} to receive', [c.outstanding])].filter(Boolean).join(', '));
		const fields = [{
			fieldtype: 'HTML', fieldname: 'who',
			options: `<p><b>${esc(item.item_name)}</b></p>${cands.length > 1 ? '' : `<p>${line(first)}</p>`}`,
		}];
		if (cands.length > 1) {
			fields.push({
				fieldtype: 'Select', fieldname: 'pick', label: __('Order'),
				options: cands.map((c) => ({ value: c.do_name, label: line(c) })), default: first.do_name,
			});
		}
		const d = new frappe.ui.Dialog({
			title: __('Hold it for this order?'),
			fields,
			primary_action_label: __('Yes, hold for this order'),
			primary_action: () => {
				const name = cands.length > 1 ? d.get_value('pick') : first.do_name;
				const chosen = cands.find((c) => c.do_name === name) || first;
				d.hide();
				this.session.choices[item.item_code] = chosen;
				this._showPending(item, chosen);
			},
			secondary_action_label: __('No, store stock'),
			secondary_action: () => {
				d.hide();
				this.session.choices[item.item_code] = 'stock';
				this._showPending(item);
			},
		});
		d.show();
		// Enter = yes. The dialog has no input to carry Frappe's own Enter →
		// primary binding, and Bootstrap parks focus on the `.modal` element itself
		// (live-verified: document.activeElement is "modal fade show"), so the key
		// is caught there.
		d.$wrapper.on('keydown', (e) => {
			if (e.key === 'Enter') { e.preventDefault(); d.get_primary_btn().click(); }
		});
	}

	// The typed serial is checked against what the house said it sent. On the
	// chosen order → silent; on ANOTHER open order of the same item → move the
	// unit there (the invoice knows better than FIFO); on none → warn, allow.
	_checkSerialsAgainstOrder() {
		const p = this.pending;
		if (!p || !rgNeedsSerials(p) || !p.do_meta) return;
		const typed = p.serials.map((s) => s.trim()).filter(Boolean);
		if (!typed.length) return;
		const mine = new Set(p.do_meta.serials || []);
		const unknown = typed.filter((s) => !mine.has(s));
		if (!unknown.length) { this._serialNote(''); return; }
		const say = (text) => (p.line
			? frappe.show_alert({ message: frappe.utils.escape_html(text), indicator: 'orange' }, 7) : this._serialNote(text));
		frappe.call({
			method: 'ffl_integrations.distributor.receive_bridge.match_incoming',
			args: { item_code: p.item_code },
			callback: (r) => {
				const other = ((r.message || {}).candidates || [])
					.find((c) => !(rgCandKind(p.do_meta) === 'do' && c.do_name === p.do_meta.do_name)
						&& (c.serials || []).some((s) => unknown.includes(s)));
				if (other) {
					const at = p.line || p;   // the answer can come after Add to Receipt
					if (p.line && !this.lines.includes(p.line)) return;
					say(__('Serial {0} is on order {1}. This gun was moved to that order.', [unknown[0], other.do_name]));
					at.bucket = rgCandBucket(other); at.do_line = other.line_name; at.do_meta = other;
					this.session.choices[p.item_code] = other;
					if (p.line) this._renderLines();
				} else if (mine.size) {
					say(__('This serial is not on the distributor\'s invoice for this order. Check the box label.'));
				}
			},
		});
	}

	_serialNote(text) {
		let $n = this.$body.find('#p-serial-note');
		if (!$n.length) $n = $('<div id="p-serial-note" class="warn"></div>').appendTo(this.$body.find('#p-serials-wrapper'));
		$n.text(text);
	}

	// ------------------------------------------------ incoming panel

	// A button with its count, not a page section: that pushed the scan box below the fold.
	_incomingButton(count) {
		this.page.set_secondary_action(
			count ? __('Incoming shipments ({0})', [count]) : __('Incoming shipments'),
			() => this._openIncoming());
	}

	_openIncoming() {
		const d = new frappe.ui.Dialog({
			title: __('Incoming shipments'),
			size: 'large',
			fields: [{ fieldtype: 'HTML', fieldname: 'incoming' }],
			secondary_action_label: __('Refresh'),
			secondary_action: () => this._loadIncoming(),
			on_hide: () => { this.$incoming = null; this.incomingDialog = null; },
		});
		this.incomingDialog = d;
		this.$incoming = d.fields_dict.incoming.$wrapper.addClass('ffl-incoming');
		this._renderIncoming(this.incoming);
		d.show();
		// Draw what was cached, then ask again — a parcel may have shipped since
		// the page opened.
		this._loadIncoming();
	}

	_loadIncoming() {
		const stage = this._stageOrderName;   // this answer stages the order, no later one does
		this._stageOrderName = null;
		frappe.call({
			method: 'ffl_integrations.distributor.receive_bridge.list_incoming',
			callback: (r) => {
				this.incoming = (r.message || {}).groups || [];
				this.incomingError = false;
				this._incomingButton(this._incomingCount());
				this._renderIncoming(this.incoming);
				if (stage) this._stageOrder(stage);
			},
			// Never let a failed load read as "Nothing on the way." — that is the
			// answer that strands a customer's parcel as plain restock.
			error: () => {
				this.incomingError = true;
				this._renderIncoming(this.incoming);
				if (stage) {
					frappe.msgprint({ title: __('Incoming orders did not load'), indicator: 'orange',
						message: __('{0} is not on the receipt. Open Incoming shipments and receive it from there.', [frappe.utils.escape_html(stage)]) });
				}
			},
		});
		this._loadShipments();
	}

	async _loadShipments() {
		const reg = window.gunstore && window.gunstore.extensions;
		this.shipmentGroups = await rgLoadShipments(reg, frappe.boot, this.shipmentGroups);
		this._incomingButton(this._incomingCount());
		this._renderIncoming(this.incoming);
	}

	_incomingCount() {
		return (this.incoming || []).reduce((n, g) => n + (g.orders || []).length, 0)
			+ (this.shipmentGroups || []).reduce((n, g) => n + g.shipments.length, 0);
	}

	// Renders into the open dialog; nothing to draw while it is closed.
	_renderIncoming(groups) {
		const $list = this.$incoming;
		if (!$list) return;
		$list.empty();
		// A failed refresh says so FIRST, whatever was cached: a cached empty
		// list would otherwise read "Nothing on the way." — the one answer that
		// strands a customer's parcel as plain restock — and a cached stale
		// list would read as current. The cached rows, if any, stay visible
		// under the notice so a clerk can still act on what was known.
		const failed = this.incomingError || (this.shipmentGroups || []).some((g) => g.failed);
		if (failed) {
			$(`<p style="color:var(--red-600)">${__('Could not load incoming orders. This list may be out of date.')}</p>`)
				.appendTo($list);
		} else if (!groups) {
			$list.text(__('Loading…'));
			return;
		}
		const shipmentGroups = (this.shipmentGroups || []).filter((g) => g.shipments.length);
		if (!(groups || []).length && !shipmentGroups.length) {
			if (!failed) $list.text(this.shipmentGroups ? __('Nothing on the way.') : __('Loading…'));
			return;
		}
		const esc = frappe.utils.escape_html;
		shipmentGroups.forEach((g) => this._renderShipments(g, $list));
		(groups || []).forEach((g) => {
			const $g = $(`<div class="incoming-group">
				<div class="head">
					<strong class="grow">${g.customer_name ? esc(g.customer_name) + ', ' : ''}${esc(g.label)}</strong>
					${g.orders.length > 1 && g.source_name
						? `<button class="btn btn-xs btn-default btn-load-order">${__('Receive whole order')}</button>` : ''}
				</div></div>`).appendTo($list);
			g.orders.forEach((o) => {
				const tracking = o.tracking_numbers || [];
				const state = o.hold_status ? __('Hold: {0}', [esc(o.hold_status)]) : esc(o.status);
				// An outside-POS invoice (a parcel ordered off-system) has no order to
				// poll: it stages through its own call and books against the invoice.
				const isInvoice = !!o.invoice_name;
				const $o = $(`<div class="incoming-order">
					<div class="grow">${esc(o.distributor)} ${isInvoice
						? `<a href="/app/distributor-invoice/${encodeURIComponent(o.invoice_name)}" target="_blank">${__('Invoice')} ${esc(o.invoice_number)}</a>`
						: `<a href="/app/distributor-order/${encodeURIComponent(o.do_name)}" target="_blank">${esc(o.do_name)}</a>`}
						<div class="text-muted">${[isInvoice ? __('Ordered outside the POS') : state,
							tracking.length ? __('tracking {0}', [esc(tracking.join(', '))]) : __('not shipped yet'),
							__('{0} of {1} to receive', [o.outstanding, o.expected])].join(', ')}</div></div>
					${isInvoice ? '' : `<button class="btn btn-xs btn-default btn-poll-now">${__('Check status now')}</button>`}
					<button class="btn btn-xs btn-default btn-load-do">${__('Receive this parcel')}</button>
				</div>`).appendTo($g);
				$o.find('.btn-load-do').on('click', () => (isInvoice
					? this._stageInvoice(o) : this._loadOrderLines(o, o.lines)));
				$o.find('.btn-poll-now').on('click', () => frappe.call({
					method: 'ffl_integrations.distributor.tasks.poll_order_now',
					args: { do_name: o.do_name }, freeze: true,
					freeze_message: __('Asking {0}…', [o.distributor]),
					callback: () => this._loadIncoming(),
				}));
			});
			$g.find('.btn-load-order').on('click', () => g.orders.forEach((o) => this._loadOrderLines(o, o.lines)));
		});
	}

	// An extension's parcels: received by the extension's own flow, never staged here (its
	// records and its report to the sender hang on that flow).
	_renderShipments(group, $list) {
		const esc = frappe.utils.escape_html;
		const $g = $(`<div class="incoming-group"><div class="head"><strong>${esc(group.label)}</strong></div></div>`)
			.appendTo($list);
		group.shipments.forEach((s) => {
			const tracking = (s.tracking_numbers || []).join(', ');
			const sent = tracking ? __('tracking {0}', [esc(tracking)])
				: s.shipped_on ? __('shipped {0}', [frappe.datetime.str_to_user(String(s.shipped_on).slice(0, 10))])
				: __('not shipped yet');
			$(`<div class="incoming-order">
				<div class="grow">${esc(s.sender)} ${esc(s.ref)}
					<div class="text-muted">${[esc(s.status), sent,
						__('{0} of {1} to receive', [cint(s.outstanding), cint(s.expected)])].filter(Boolean).join(', ')}</div></div>
				<button class="btn btn-xs btn-default btn-receive-shipment">${__('Receive this parcel')}</button>
			</div>`).appendTo($g).find('.btn-receive-shipment').on('click', () => {
				if (this.incomingDialog) this.incomingDialog.hide();
				s.onReceive();
			});
		});
	}

	// A Distributor Order handed over by its form's Receive button: stage its lines so the clerk
	// confirms each gun. Always from a fresh list: this page stays loaded, the order may be newer.
	_stageFromRoute() {
		const name = (frappe.route_options || {}).distributor_order;
		if (!name) return;
		delete frappe.route_options.distributor_order;
		this._stageOrderName = name;
		this._loadIncoming();
	}

	_stageOrder(name) {
		const order = (this.incoming || []).flatMap((g) => g.orders || []).find((o) => o.do_name === name);
		if (!order) {
			frappe.msgprint({ title: __('Nothing to receive'), indicator: 'orange',
				message: __('{0} has no outstanding lines on the way.', [frappe.utils.escape_html(name)]) });
			return;
		}
		this._loadOrderLines(order, order.lines);
		frappe.show_alert({ indicator: 'blue',
			message: __('{0} is on the receipt. Scan each gun and check its details.', [name]) }, 8);
	}

	// An outside-POS invoice: the server matches (or creates) each line's Item and
	// hands back the lines, then they stage exactly like an order's.
	_stageInvoice(inv) {
		frappe.call({
			method: 'ffl_integrations.distributor.receive_bridge.stage_invoice',
			args: { invoice_name: inv.invoice_name }, freeze: true,
			freeze_message: __('Matching {0} to items…', [inv.invoice_number]),
			callback: (r) => {
				const m = r.message || {};
				if ((m.unmatched || []).length && !m.received) {
					const esc = frappe.utils.escape_html;
					frappe.msgprint({ title: __('Some lines could not be matched'), indicator: 'orange',
						message: `<p>${__('Scan these as store stock:')}</p>`
							+ `<ul>${m.unmatched.map((u) => `<li>${esc(u.sku)}: ${esc(u.reason)}</li>`).join('')}</ul>` });
				}
				if (m.received) {
					frappe.show_alert({ indicator: 'green', message: __('Invoice {0} is closed. Only $0 lines were left on it.', [inv.invoice_number]) }, 8);
					this._loadIncoming();
				}
				if (!(m.lines || []).length) return;
				this._loadOrderLines({ ...inv, invoice_name: m.invoice_name }, m.lines);
			},
		});
	}

	// Stage an order's outstanding lines into the session: accessories at the
	// outstanding qty, guns one row per unit with the echoed serial pre-filled.
	// A staged row is "unconfirmed" until scanned or edited — scanning the same
	// item ticks it instead of adding a new row.
	_loadOrderLines(order, lines) {
		// An outside-POS invoice is its own kind of bucket (submitted to
		// receive_invoice_lines); its label is the invoice number.
		const kind = order.invoice_name ? 'invoice' : 'do';
		const cand = (ln) => ({
			kind, label: kind === 'invoice' ? order.invoice_number : order.do_name,
			do_name: order.do_name || '', invoice_name: order.invoice_name || '',
			line_name: ln.line_name, distributor: order.distributor,
			customer_name: order.customer_name || '', source_name: order.source_name || '',
			package_index: '', outstanding: ln.outstanding, unit_cost: ln.unit_cost,
			serials: ln.serials || [],
		});
		lines.forEach((ln) => {
			if (this.lines.some((l) => l.do_line === ln.line_name)) return;
			// One row per unit when each unit carries a serial: a firearm (whatever its
			// tracking flag) or a serial-tracked Item — the server tells which.
			const perUnit = !!(ln.has_serial_no || ln.is_firearm);
			const units = perUnit ? ln.outstanding : 1;
			for (let i = 0; i < units; i++) {
				this.lines.push({
					item_code: ln.item_code, item_name: ln.item_name, is_firearm: ln.is_firearm,
					has_serial_no: perUnit, qty: perUnit ? 1 : ln.outstanding,
					rate: ln.unit_cost || 0, sell_price: 0, consignment_commission_pct: 0,
					serials: perUnit && ln.serials[i] ? [ln.serials[i]] : [],
					service_need: 0, manufacturer: ln.manufacturer || '', model_name: ln.model_name || '',
					firearm_type: ln.firearm_type || '', caliber: ln.caliber || '',
					importer: '', is_antique: 0, year_made: 0, item_year_made: 0, antique_locked: 0,
					zero_cost_confirmed: 0, zero_cost_reason: '', zero_cost_note: '', custody_zeroed: 0,
					bucket: rgCandBucket(cand(ln)), do_line: ln.line_name, do_meta: cand(ln),
					staged: true, ticked: false,
				});
			}
		});
		this.session.choices = {};
		if (this.incomingDialog) this.incomingDialog.hide();
		this._renderLines();
		this._reflectReadiness();
		this.fields.scan.set_focus?.();
	}

	// A distributor's parcel booked as a plain supplier receive silently strands
	// its order (DO never received, customer never held), and an extension's parcel
	// strands its shipment. If the supplier picked has one on the way, say so.
	// The two sources answer on their own: neither a slow nor a failed one holds back
	// the other's warning.
	_warnOpenOrdersFor(supplier) {
		if (!supplier) return;
		frappe.call({
			method: 'ffl_integrations.distributor.receive_bridge.list_incoming',
			callback: (r) => this._warnOnTheWay(supplier,
				((r.message || {}).groups || []).flatMap((g) => g.orders)),
		});
		this._loadShipments().then(() => this._warnOnTheWay(supplier,
			this.shipmentGroups.flatMap((g) => g.shipments.map((s) => ({
				supplier: s.supplier, do_name: s.ref, customer_name: g.label })))));
	}

	_warnOnTheWay(supplier, onTheWay) {
		const orders = onTheWay.filter((o) => o.supplier === supplier);
		// The clerk may have picked another supplier while the list loaded.
		if (!orders.length || this.fields.supplier.get_value() !== supplier) return;
		const esc = frappe.utils.escape_html;
		frappe.msgprint({
			title: __('{0} has {1} on the way', [esc(supplier), ffl.count(orders.length, 'order', 'orders')]),
			indicator: 'orange',
			message: `<p>${__('If this parcel is one of them, receive it from Incoming shipments.')}</p>`
				+ `<ul>${orders.map((o) => `<li>${esc(o.do_name || o.invoice_number)}, ${esc(o.customer_name || __('Restock'))}</li>`).join('')}</ul>`,
			primary_action: { label: __('Incoming shipments'), action: () => { frappe.hide_msgprint(); this._openIncoming(); } },
		});
	}

	_serialsLabel(x) {
		return x.has_serial_no ? __('Serial numbers, one per line') : __('Serial number');
	}

	_sizeTextarea(ctrl, qty) {
		// Frappe opens a text box 150px high: one to eight rows here, one per serial number.
		if (!ctrl || !ctrl.$input || !ctrl.$input.length) return;
		const n = Math.max(1, Math.min(8, Math.round(parseFloat(qty) || 1)));
		ctrl.$input
			.attr('rows', n)
			.css({
				'min-height': '0',
				height: `${n * 21 + 7}px`,
				resize: 'vertical',
			});
	}

	// One df for both Year Made entry points (pending card + row editor) so the
	// two can't drift into two descriptions of the same box.
	//
	// The year belongs to THIS gun — it lands on the Serial No, so two guns of
	// one model can each carry their own. Deliberately blank on every receive
	// rather than pre-filled from the Item: the Item's year is one model-level
	// default, and a pre-filled number is a number nobody read off the gun.
	// It's offered as a hint instead.
	_yearMadeDf(itemYear) {
		return {
			label: __('Year Made'), fieldtype: 'Int', fieldname: 'year_made',
			description: itemYear ? __('The item record says {0}.', [itemYear]) : '',
		};
	}

	// What is wrong with this line's cost, in this receipt's context. One home
	// for the question, asked by the pending card, the row editor and the
	// readiness gate — the same reason _yearMadeDf is one df.
	_lineCostGap(line) {
		return rgLineCostGap(line, {
			is_transfer: this._isTransfer(),
			acquisition_type: this.fields.acquisition_type
				&& this.fields.acquisition_type.get_value(),
		});
	}

	// rgLineCostGap's code -> what the receiver should do about it.
	_costGapMessage(code) {
		return {
			negative: __('Cost cannot be negative.'),
			cost_on_consignment: __('A gun on consignment costs the store $0. If the store bought it, set Acquisition Type to Purchase.'),
			cost_with_free_tick: __('This line has a cost. Clear it, or untick <b>Cost really was $0</b>.'),
			unconfirmed_zero: __('Enter what the store paid. If it paid nothing, tick <b>Cost really was $0</b> and pick a reason.'),
			no_reason: __('Pick a reason for the $0 cost.'),
			other_needs_note: __('Write what happened. The reason "{0}" needs a note.', [RG_ZERO_COST_OTHER]),
		}[code] || __('Enter a cost for this line.');
	}

	// What stops these serials, in words; '' when nothing does.
	_serialGapMessage(gap, qty, serials) {
		if (!gap) return '';
		if (gap !== 'need_count') return __('A used firearm is one unit with one serial number.');
		return __('{0} needed, {1} entered.', [ffl.count(Math.round(qty), 'serial number', 'serial numbers'), serials.length]);
	}

	// The zero-cost trio — tick → reason → note — built identically on the
	// pending card and in the row editor so the two cannot drift into two ideas
	// of when an explanation is required.
	//
	// Visibility IS the feature here: the tick only appears where it is
	// answerable, and it is cleared as it hides. A stale tick behind a hidden box
	// would build a payload the server refuses (cost + "it was free"), and an
	// error naming a box that is not on screen is exactly the dead end this page
	// had before. `rateOf` is passed in because the two call sites keep the Cost
	// box in different places; `sel` maps the slots to that call site's selectors.
	_buildZeroCostTrio(fp, $scope, sel, rateOf) {
		// Assembled by assignment, not as one literal: the change handlers close
		// over `trio`, and a literal would leave it in the temporal dead zone
		// while make_control runs. `trio.sync &&` covers the same window.
		const trio = {};
		const resync = () => trio.sync && trio.sync();
		trio.confirmed = fp(sel.confirmed, {
			label: __('Cost really was $0'), fieldtype: 'Check',
			fieldname: 'zero_cost_confirmed',
			description: __('Only for a gift, promotion or warranty replacement. Look up a cost you do not know.'),
			change: resync,
		});
		trio.reason = fp(sel.reason, {
			label: __('Zero Cost Reason'), fieldtype: 'Select', reqd: 1,
			fieldname: 'zero_cost_reason',
			options: ['', ...RG_ZERO_COST_REASONS].join('\n'),
			change: resync,
		});
		trio.note = fp(sel.note, {
			label: __('What happened'), fieldtype: 'Small Text', reqd: 1,
			fieldname: 'zero_cost_note',
		});
		this._sizeTextarea(trio.note, 2);
		// Asked only where a confirmation can change the answer: not on a
		// transfer (the server forces $0), not on a consignment intake (a
		// consignor's $0 needs no confirming), and not once a real cost is typed.
		trio.isAsked = () => !this._isTransfer()
			&& !this._isConsignmentIntake()
			&& !((parseFloat(rateOf()) || 0) > 0);
		trio.sync = () => {
			const asked = trio.isAsked();
			$scope.find(sel.wrapper).toggle(asked);
			if (!asked) trio.wipe();
			const on = asked && !!trio.confirmed.get_value();
			$scope.find(sel.detail).toggle(on);
			// Hidden means "not part of the answer any more", so clear it rather
			// than keep a value the operator can no longer see: trio.read() sends
			// every field whatever is showing, so an untick after choosing a
			// reason would otherwise submit a reason with no confirmation behind
			// it, and switching away from "Other" would keep an explanation that
			// now explains nothing. Same one-bounce guard as wipe(): only assign
			// when there is something to clear (reason's change handler re-enters
			// here, and finds nothing left to do).
			if (!on && trio.reason.get_value()) trio.reason.set_value('');
			const noteAsked =
				on && (trio.reason.get_value() || '').trim() === RG_ZERO_COST_OTHER;
			if (!noteAsked && trio.note.get_value()) trio.note.set_value('');
			$scope.find(sel.note).toggle(noteAsked);
		};
		trio.wipe = () => {
			// Only touch what is set — set_value on a Check re-enters sync, and
			// this is what stops that at one bounce.
			if (trio.confirmed.get_value()) trio.confirmed.set_value(0);
			if (trio.reason.get_value()) trio.reason.set_value('');
			if (trio.note.get_value()) trio.note.set_value('');
		};
		trio.read = () => ({
			zero_cost_confirmed: trio.confirmed.get_value() ? 1 : 0,
			zero_cost_reason: (trio.reason.get_value() || '').trim(),
			zero_cost_note: (trio.note.get_value() || '').trim(),
		});
		trio.set = (vals) => {
			const v = vals || {};
			trio.confirmed.set_value(v.zero_cost_confirmed ? 1 : 0);
			trio.reason.set_value(v.zero_cost_reason || '');
			trio.note.set_value(v.zero_cost_note || '');
			trio.sync();
		};
		trio.sync();
		return trio;
	}

	// The staged row of this order line that a scan confirms next: one saved in the line editor goes last.
	_stagedLine(lineName) {
		const rows = this.lines.filter((l) => l.staged && !l.ticked && l.do_line === lineName);
		return rows.find((l) => !l.edited) || rows[0];
	}

	// `cand` = the open-order candidate this unit is held for (match_incoming
	// shape), or null for plain stock.
	_showPending(item, cand = null) {
		if (this._cardInUse()) return;
		const staged = cand && this._stagedLine(cand.line_name);
		this._cardTouched = false;
		this._freshenDate();
		this.pending = {
			item_code: item.item_code,
			item_name: item.item_name,
			is_firearm: item.is_firearm,
			has_serial_no: item.has_serial_no,
			qty: staged ? staged.qty : 1,   // adding the card replaces the row's quantity
			rate: rgOpeningCost(item, cand, this.fields.acquisition_type.get_value()),
			bucket: cand ? rgCandBucket(cand) : 'stock',
			do_line: cand ? cand.line_name : null,
			do_meta: cand,
			sell_price: (item.is_firearm && !item.uniform_sell_price) ? 0 : (parseFloat(item.standard_rate) || 0),
			consignment_commission_pct: 0,
			serials: [],
			service_need: 0,
			manufacturer: item.manufacturer || '',
			model_name: item.model_name || '',
			firearm_type: item.firearm_type || '',
			caliber: item.caliber || '',
			// Blank per gun (the server stopped sending an Item-level importer,
			// 2026-08-20): an import marking belongs to THIS gun — the operator
			// states it, or it stays blank. Never defaulted from the Item.
			importer: '',
			is_antique: item.is_antique ? 1 : 0,
			// Blank per gun; the Item's year rides along only as the hint text.
			year_made: 0,
			item_year_made: parseInt(item.year_made, 10) || 0,
			antique_locked: !!item.antique_locked,
			storage_location: '',
			storage_kind: '',
		};

		// Show the per-line commission % only for a firearm on a Consignment intake.
		const showConsignment = item.is_firearm && this._isConsignmentIntake();

		const $area = this.$body.find('#pending-area');
		$area.html(`
			<div class="pending" id="pending-card">
				<div class="item-head">
					<a href="/app/item/${encodeURIComponent(item.item_code)}" target="_blank"><strong>${frappe.utils.escape_html(item.item_name)}</strong></a>
					<span class="helper">${frappe.utils.escape_html(item.item_code)}</span>
					${cand ? `<span>${frappe.utils.escape_html(this._bucketText(cand))}</span>
						<button type="button" class="btn btn-xs btn-default" id="p-rechoose">${__('Change')}</button>` : ''}
				</div>
				<div class="row three amounts">
					<div id="p-qty"></div>
					<div id="p-rate"></div>
					<div id="p-sell_price"></div>
				</div>
				<div id="p-zero-cost-wrapper" style="display:none">
					<div id="p-zero_cost_confirmed"></div>
					<div class="row" id="p-zero-cost-detail" style="display:none">
						<div id="p-zero_cost_reason"></div>
						<div id="p-zero_cost_note"></div>
					</div>
				</div>
				<div id="p-consignment-wrapper" style="display:${showConsignment ? 'block' : 'none'}">
					<div id="p-consignment_commission_pct"></div>
				</div>
				<div class="row">
					<div id="p-serials-wrapper" style="display:${rgNeedsSerials(item) ? 'block' : 'none'}">
						<div id="p-serials"></div>
						<div id="p-no_serial"></div>
					</div>
					<div id="p-storage-wrapper" style="display:${this._isTransfer() ? 'none' : 'block'}">
						<div id="p-storage"></div>
					</div>
				</div>
				<div id="p-firearm-wrapper" style="display:${item.is_firearm ? 'block' : 'none'}">
					<p>${__('Check these against the gun. They go in the bound book.')}</p>
					<div class="row three"><div id="p-manufacturer"></div><div id="p-model_name"></div><div id="p-firearm_type"></div>
						<div id="p-caliber"></div><div id="p-importer"></div></div>
					<div class="row"><div id="p-is_antique"></div><div id="p-year_made"></div></div>
				</div>
				<div id="p-service"></div>
				<div class="actions">
					<button class="btn btn-default" id="btn-cancel-pending">${__('Cancel')}</button>
					<button class="btn btn-primary" id="btn-add-pending">${__('Add to Receipt')}</button>
				</div>
			</div>
			`);

		const fp = (parent, opts) => this._control($area.find(parent), opts);
		this.pending.qtyCtrl = fp('#p-qty', {
			label: __('Qty'), fieldtype: 'Float', fieldname: 'qty', reqd: 1,
			change: () => {
				this.pending.qty = parseFloat(this.pending.qtyCtrl.get_value()) || 0;
				if (this.pending.has_serial_no === false && this.pending.is_firearm) {
					// Used firearm — keep qty at 1
					if (this.pending.qty !== 1) {
						this.pending.qtyCtrl.set_value(1);
						this.pending.qty = 1;
					}
				}
				// Shrink/grow the serial number textarea to match qty so it's
				// not a 6-line box for a single firearm.
				this._sizeTextarea(this.pending.serialsCtrl, this.pending.qty);
				if (this.pending.storageCtrl && rgNeedsSerials(item)) {
					this.pending.storageCtrl.set_description(this.pending.qty > 1 ? __('The other guns fill the next free slots.') : '');
				}
			},
		});
		this.pending.qtyCtrl.set_value(this.pending.qty);

		const transferMode = this._isTransfer();
		this.pending.rateCtrl = fp('#p-rate', {
			label: __('Cost'), fieldtype: 'Currency', fieldname: 'rate',
			reqd: transferMode ? 0 : 1,
			read_only: transferMode ? 1 : 0,
			change: () => {
				this.pending.rate = parseFloat(this.pending.rateCtrl.get_value()) || 0;
				// Typing a real cost retires the "was it free?" question (and
				// drops anything already ticked, so the two can never disagree
				// in the payload); clearing the box asks it again.
				if (this.pending.zeroCost) this.pending.zeroCost.sync();
			},
		});
		if (transferMode) this.pending.rate = 0;
		this.pending.rateCtrl.set_value(this.pending.rate);

		// The escape hatch for a purchase that really was free — the only path
		// on this page for a genuinely $0 acquisition (the Trailblazer Lifecards),
		// and the reason the server's guard is not a dead end. Built here, next
		// to the Cost box it qualifies.
		this.pending.zeroCost = this._buildZeroCostTrio(fp, $area, {
			wrapper: '#p-zero-cost-wrapper',
			detail: '#p-zero-cost-detail',
			confirmed: '#p-zero_cost_confirmed',
			reason: '#p-zero_cost_reason',
			note: '#p-zero_cost_note',
		}, () => this.pending.rate);

		// Sell Price shows for every item; the destination differs (see _submit /
		// the backend): per-gun firearms stamp it per-serial, everything else
		// (non-firearm, uniform firearm) writes it to Item.standard_rate.
		const perGunPrice = item.is_firearm && !item.uniform_sell_price;
		this.pending.sellPriceCtrl = fp('#p-sell_price', {
			label: __('Sell Price'), fieldtype: 'Currency', fieldname: 'sell_price',
			read_only: transferMode ? 1 : 0,
			description: transferMode || perGunPrice ? '' : __('Becomes the item\'s selling price.'),
			change: () => { this.pending.sell_price = parseFloat(this.pending.sellPriceCtrl.get_value()) || 0; },
		});
		// A transfer records no price at all (no price can be entered). The server
		// forces 0 regardless, but leaving the box editable is how the original
		// $35 placeholder came to exist — an operator asked for a number will
		// invent one.
		if (transferMode) this.pending.sell_price = 0;
		// Per-gun: blank by default (0 renders as "0.00"). Per-SKU: the seed is the
		// Item's current price so staff see + edit what POS will charge.
		if (this.pending.sell_price > 0) {
			this.pending.sellPriceCtrl.set_value(this.pending.sell_price);
		}

		// Consignment commission %: only on a Consignment intake, and only for a
		// firearm (it's stamped per-serial on submit). Seed from the receipt-level default.
		if (showConsignment) {
			this.pending.consignmentCommissionCtrl = fp('#p-consignment_commission_pct', {
				label: __('Consignment Commission %'), fieldtype: 'Percent', fieldname: 'consignment_commission_pct',
				change: () => { this.pending.consignment_commission_pct = parseFloat(this.pending.consignmentCommissionCtrl.get_value()) || 0; },
			});
			const seed = parseFloat(this.fields.consignment_commission_pct.get_value()) || 0;
			this.pending.consignment_commission_pct = seed;
			if (seed > 0) this.pending.consignmentCommissionCtrl.set_value(seed);
		}

		if (rgNeedsSerials(item)) {
			this.pending.serialsCtrl = fp('#p-serials', {
				label: this._serialsLabel(item), fieldtype: 'Small Text', fieldname: 'serials', reqd: 1,
				change: () => {
					if (!this.pending) return;   // Add to Receipt was clicked first, and read them itself
					this._readSerials();
					this._checkSerialsAgainstOrder();
				},
			});
			// Default Small Text renders 4-6 rows; for Qty=1 (the common case)
			// that's a huge empty box. Size it to fit the current Qty.
			this._sizeTextarea(this.pending.serialsCtrl, this.pending.qty);
			if (rgCanLackSerial(this.pending)) this.pending.noSerialCtrl = this._noSerialCheck($area.find('#p-no_serial'), 0);
		}

		if (item.is_firearm) {
			this.pending.manufacturerCtrl = fp('#p-manufacturer', {
				label: __('Manufacturer'), fieldtype: 'Link', options: 'Brand', fieldname: 'manufacturer', reqd: 1,
				change: () => { this.pending.manufacturer = this.pending.manufacturerCtrl.get_value() || ''; },
			});
			this.pending.manufacturerCtrl.set_value(this.pending.manufacturer);
			this.pending.modelCtrl = fp('#p-model_name', {
				label: __('Model'), fieldtype: 'Data', fieldname: 'model_name', reqd: 1,
				change: () => { this.pending.model_name = this.pending.modelCtrl.get_value() || ''; },
			});
			this.pending.modelCtrl.set_value(this.pending.model_name);
			this.pending.typeCtrl = fp('#p-firearm_type', {
				label: __('Type'), fieldtype: 'Select', fieldname: 'firearm_type', reqd: 1,
				options: ffl.FIREARM_TYPE_OPTIONS,
				change: () => { this.pending.firearm_type = this.pending.typeCtrl.get_value() || ''; },
			});
			this.pending.typeCtrl.set_value(this.pending.firearm_type);
			this.pending.caliberCtrl = fp('#p-caliber', {
				label: __('Caliber'), fieldtype: 'Link', options: 'Caliber', fieldname: 'caliber', reqd: 1,
				change: () => { this.pending.caliber = this.pending.caliberCtrl.get_value() || ''; },
			});
			this.pending.caliberCtrl.set_value(this.pending.caliber);
			this.pending.importerCtrl = fp('#p-importer', {
				label: __('Importer'), fieldtype: 'Data', fieldname: 'importer',
				description: __('Imported guns only.'),
				change: () => { this.pending.importer = this.pending.importerCtrl.get_value() || ''; },
			});
			this.pending.importerCtrl.set_value(this.pending.importer);
			// Year Made: OPTIONAL provenance on an antique, never a gate — the
			// Antique box alone decides how the gun is handled. Shown only while
			// Antique is ticked so it stays out of the way on a modern receive.
			this.pending.yearMadeCtrl = fp('#p-year_made', {
				...this._yearMadeDf(this.pending.item_year_made),
				change: () => { this.pending.year_made = parseInt(this.pending.yearMadeCtrl.get_value(), 10) || 0; },
			});
			const toggleYearMade = () => {
				const on = !!this.pending.is_antique;
				$area.find('#p-year_made').toggle(on);
				// Un-ticking drops the year with the claim it belonged to, so a
				// number typed and then abandoned can't ride along on submit.
				if (on) return;
				this.pending.year_made = 0;
				this.pending.yearMadeCtrl.set_value('');
			};
			this.pending.antiqueCtrl = fp('#p-is_antique', {
				label: __('Antique (pre-1899 / GCA-exempt)'), fieldtype: 'Check', fieldname: 'is_antique',
				description: __('Not entered in the bound book and no 4473 at sale.'),
				change: () => {
					this.pending.is_antique = this.pending.antiqueCtrl.get_value() ? 1 : 0;
					toggleYearMade();
				},
			});
			this.pending.antiqueCtrl.set_value(this.pending.is_antique);
			toggleYearMade();
			if (this.pending.antique_locked) {
				// Item already has bound-book firearms — antique can't be set here.
				this.pending.antiqueCtrl.$input && this.pending.antiqueCtrl.$input.prop('disabled', true);
				$area.find('#p-is_antique').append(
					`<div class="helper">${__('This item has guns in the bound book, so it cannot be marked antique.')}</div>`);
			}
		}

		this.pending.serviceCtrl = fp('#p-service', {
			label: __('Service needed (gunsmith / repair)'), fieldtype: 'Check', fieldname: 'service_need',
			change: () => { this.pending.service_need = this.pending.serviceCtrl.get_value() ? 1 : 0; },
		});
		this.pending.serviceCtrl.set_value(this.pending.service_need);

		// Where it goes in the store. A firearm may take any free slot (or an open
		// location); loose stock only an open one. Blank is fine: it lands in "Not placed".
		const isGun = !!(item.is_firearm || item.has_serial_no);
		const pending = this.pending;
		pending.storageCtrl = fp('#p-storage', {
			label: __('Storage location'), fieldtype: 'Link', options: 'Storage Location',
			fieldname: 'storage_location',
			get_query: () => ({
				query: 'ffl_core.api.storage.location_query',
				filters: isGun ? { only_free: 1 } : { kind: 'Open' },
			}),
			change: () => {
				pending.storage_location = pending.storageCtrl.get_value() || '';
				pending.storage_kind = '';
				if (pending.storage_location) {
					frappe.db.get_value('Storage Location', pending.storage_location, 'kind')
						.then((r) => { pending.storage_kind = (r.message || {}).kind || ''; });
				}
			},
		});
		const lacksCost = () => this.pending === pending && pending.zeroCost.isAsked()
			&& !pending.zeroCost.read().zero_cost_confirmed;
		if (lacksCost()) {
			rgCatalogCost(item, frappe.xcall).then((cost) => {
				if (!cost) return;
				item.last_rate = cost;   // the next card of this pick ("change") opens with it
				if (lacksCost()) pending.rateCtrl.set_value(cost);
			});
		}
		this._suggestLocation(isGun).then((name) => {
			if (name && this.pending === pending && !pending.storage_location) pending.storageCtrl.set_value(name);
		});

		$area.find('#btn-cancel-pending').on('click', () => this._cancelPending());
		$area.find('#btn-add-pending').on('click', () => this._addPending());
		$area.find('#p-rechoose').on('click', (e) => {
			e.preventDefault();
			delete this.session.choices[item.item_code];
			this._cancelPending();
			this._matchThenShow(item, { skipInvoice: true });
		});
		this._reflectReadiness();
	}

	// The location offered for the next item: the one just used (open locations), or the
	// next free slot after the slots the lines already on this receipt will fill. One server
	// call plans every row at once (a row of several guns fills the slots after its start), so
	// no slot is offered twice. Blank when the last location cannot take this kind of thing.
	async _suggestLocation(isGun) {
		const last = this._lastStorage;
		if (!last || !last.name) return '';
		if (last.kind === 'Open') return last.name;
		if (!isGun) return '';
		const rows = rgSlotRows(this.lines);
		rows.push({ key: 'next', after: last.name, count: 1 });
		const plan = await frappe.xcall('ffl_core.api.storage.plan_slots', { rows: JSON.stringify(rows) });
		return ((plan || {}).next || [])[0] || '';
	}

	// The "No serial number" box under a gun's serials: every gun no serial is typed for has none.
	_noSerialCheck($parent, ticked) {
		const ctrl = this._control($parent, { label: __('No serial number'), fieldtype: 'Check', fieldname: 'no_serial' });
		ctrl.set_value(ticked ? 1 : 0);
		ctrl.$input.on('change', () => {
			if (!ctrl.$input.prop('checked')) return;
			ffl.confirmNoSerial().then((yes) => { if (!yes) ctrl.set_value(0); });
		});
		return ctrl;
	}

	_cancelPending() {
		this.pending = null;
		this.$body.find('#pending-area').empty();
		this._reflectReadiness();
		this.fields.scan.set_focus?.();
	}

	_readSerials() {
		const p = this.pending;
		p.serials = (p.serialsCtrl.get_value() || '').split('\n').map((s) => s.trim()).filter(Boolean);
		return p.serials;
	}

	async _addPending() {
		const p = this.pending;
		if (!p || this._lineInUse()) return;
		if (p.serialsCtrl && p.serials.join() !== this._readSerials().join()) this._checkSerialsAgainstOrder();   // a click straight from the box comes before its change
		if (!(p.qty > 0)) { frappe.msgprint(__('Enter a quantity.')); return; }
		// The server decides (_resolve_line_cost); asked here while the card is still open.
		const zc = p.zeroCost ? p.zeroCost.read() : {};
		const costGap = this._lineCostGap({ rate: p.rate, ...zc });
		if (costGap) { frappe.msgprint(this._costGapMessage(costGap)); return; }
		// Sell Price intentionally NOT required for firearms — staff may not
		// know the tag price until later; managers set it per-serial on the
		// Item form's Serial Numbers tab.
		const noSerialQty = rgNoSerialQty(rgCanLackSerial(p) && p.noSerialCtrl && p.noSerialCtrl.get_value(), p.qty, p.serials);
		const gap = this._serialGapMessage(rgSerialGap(p, p.qty, p.serials, noSerialQty), p.qty, p.serials);
		if (gap) { frappe.msgprint(gap); return; }
		if (p.is_firearm) {
			const missing = [];
			if (!p.manufacturer) missing.push(__('Manufacturer'));
			if (!p.model_name) missing.push(__('Model'));
			if (!p.firearm_type) missing.push(__('Type'));
			if (!p.caliber) missing.push(__('Caliber'));
			if (missing.length) {
				frappe.msgprint(__('Fill in {0}.', [missing.join(', ')]));
				return;
			}
		}
		const confirmed = await ffl.confirmTypedSerials(p.serials);
		if (!confirmed || this.pending !== p) return;
		// A row staged from the Incoming panel for this order line is what the
		// scan confirms — tick it with what the receiver saw, don't add a twin.
		const staged = this._stagedLine(p.do_line);
		if (staged) {
			Object.assign(staged, {
				qty: p.qty, rate: p.rate, serials: p.serials.slice(), confirmed_serials: confirmed, ticked: true,
				sell_price: p.sell_price || 0, service_need: p.service_need ? 1 : 0,
				manufacturer: p.manufacturer || '', model_name: p.model_name || '',
				firearm_type: p.firearm_type || '', caliber: p.caliber || '', importer: p.importer || '',
				is_antique: p.is_antique ? 1 : 0, year_made: p.year_made || 0,
				zero_cost_confirmed: zc.zero_cost_confirmed || 0,
				zero_cost_reason: zc.zero_cost_reason || '', zero_cost_note: zc.zero_cost_note || '',
				storage_location: p.storage_location || '',
			});
			p.line = staged;
			this._rememberLocation(p);
			this.pending = null;
			this.$body.find('#pending-area').empty();
			this._renderLines();
			this._reflectReadiness();
			this.fields.scan.set_focus?.();
			return;
		}
		this.lines.push({
			bucket: p.bucket || 'stock',
			do_line: p.do_line || null,
			do_meta: p.do_meta || null,
			item_code: p.item_code,
			item_name: p.item_name,
			is_firearm: p.is_firearm,
			has_serial_no: p.has_serial_no,
			qty: p.qty,
			rate: p.rate,
			sell_price: p.sell_price || 0,
			// Marks a line whose Cost was forced to 0 because the FFL Transfer box
			// was ticked when it was added. If the box is later un-ticked, the line
			// becomes an ordinary PURCHASE at $0 — no asset, no SRBNB, 100% margin
			// in every report — which is exactly the "cause-A zero-cost gun" mess
			// already on record. _onTransferChange turns this into a re-prompt.
			custody_zeroed: this._isTransfer() ? 1 : 0,
			// "This $0 is a fact, not an omission" — carried per line because
			// that is how it lands on the Serial No / PR Item, where a later
			// stock-cost audit can query it instead of asking the owner.
			zero_cost_confirmed: zc.zero_cost_confirmed || 0,
			zero_cost_reason: zc.zero_cost_reason || '',
			zero_cost_note: zc.zero_cost_note || '',
			consignment_commission_pct: p.consignment_commission_pct || 0,
			serials: p.serials.slice(),
			no_serial_qty: noSerialQty,
			confirmed_serials: confirmed,
			service_need: p.service_need ? 1 : 0,
			manufacturer: p.manufacturer || '',
			model_name: p.model_name || '',
			firearm_type: p.firearm_type || '',
			caliber: p.caliber || '',
			importer: p.importer || '',
			is_antique: p.is_antique ? 1 : 0,
			year_made: p.year_made || 0,
			item_year_made: p.item_year_made || 0,
			antique_locked: p.antique_locked ? 1 : 0,
			storage_location: p.storage_location || '',
		});
		p.line = this.lines[this.lines.length - 1];
		this._rememberLocation(p);
		this.pending = null;
		this.$body.find('#pending-area').empty();
		this._renderLines();
		this._reflectReadiness();
		this.fields.scan.set_focus?.();
	}

	_rememberLocation(p) {
		if (p.storage_location) this._lastStorage = { name: p.storage_location, kind: p.storage_kind };
	}

	_renderLines() {
		if (this._lineTouched && this._lineOpen()) {
			frappe.show_alert({ message: __('The open line was closed. Its changes were not saved.'), indicator: 'orange' }, 8);
		}
		this._editing = {};
		const $tbody = this.$body.find('#lines-tbody');
		const $area = this.$body.find('#lines-area');
		if (!this.lines.length) { $area.hide(); return; }
		$area.show();
		$tbody.empty();
		this.lines.forEach((l, i) => {
			const subtotal = (l.qty * l.rate).toFixed(2);
			const showEditConsignment = l.is_firearm && this._isConsignmentIntake();
			const esc = frappe.utils.escape_html;
			const facts = [
				esc(l.item_code),
				rgSerialsText(l) && `${__('Serial')} ${esc(rgSerialsText(l))}`,
				l.is_antique && (l.year_made ? __('Antique, {0}', [l.year_made]) : __('Antique')),
				l.storage_location && `${__('Location')} ${esc(l.storage_location)}`,
				l.do_meta && esc(this._bucketText(l.do_meta)),
			].filter(Boolean).map((t) => `<div class="helper">${t}</div>`).join('');
			const unconfirmed = l.staged && !l.ticked && !l.edited;
			$tbody.append(`
				<tr class="line-summary ${unconfirmed ? 'staged' : ''}" data-idx="${i}">
					<td>
						<a href="/app/item/${encodeURIComponent(l.item_code)}" target="_blank">${esc(l.item_name)}</a>
						${unconfirmed ? `<div class="warn">${__('Not checked yet')}</div>` : ''}
						${facts}
					</td>
					<td class="right">${l.qty}</td>
					<td class="right unit-cost">${format_currency(l.rate)}</td>
					<td class="right">${format_currency(subtotal)}</td>
					<td class="right"><button class="btn btn-xs btn-default btn-edit">${__('Edit')}</button>
						<button class="btn btn-xs btn-default btn-remove" data-idx="${i}">${__('Remove')}</button></td>
				</tr>
			`);
			$tbody.append(`
				<tr class="line-edit-row" data-idx="${i}" style="display:none">
					<td colspan="5">
						<div class="row three amounts">
							<div data-edit-qty></div>
							<div data-edit-rate></div>
							<div data-edit-sell_price></div>
						</div>
						<div data-edit-zero-cost-wrapper style="display:none">
							<div data-edit-zero_cost_confirmed></div>
							<div class="row" data-edit-zero-cost-detail style="display:none">
								<div data-edit-zero_cost_reason></div>
								<div data-edit-zero_cost_note></div>
							</div>
						</div>
						<div data-edit-consignment-wrapper style="display:${showEditConsignment ? 'block' : 'none'}">
							<div data-edit-consignment_commission_pct></div>
						</div>
						<div data-edit-serials-wrapper style="margin-top:10px; display:${rgNeedsSerials(l) ? 'block' : 'none'}">
							<div data-edit-serials></div>
							<div data-edit-no_serial></div>
						</div>
						<div data-edit-firearm-wrapper style="display:${l.is_firearm ? 'block' : 'none'}">
							<div class="row three"><div data-edit-manufacturer></div><div data-edit-model_name></div><div data-edit-firearm_type></div>
								<div data-edit-caliber></div><div data-edit-importer></div></div>
							<div class="row"><div data-edit-is_antique></div><div data-edit-year_made></div></div>
						</div>
						<div data-edit-service></div>
						<div class="actions">
							<button class="btn btn-default" data-cancel-edit="${i}">${__('Cancel')}</button>
							<button class="btn btn-primary" data-save-edit="${i}">${__('Save')}</button>
						</div>
					</td>
				</tr>
			`);
		});
		$tbody.find('.btn-remove').on('click', (e) => {
			if (this._lineInUse()) return;
			const idx = parseInt(e.currentTarget.dataset.idx, 10);
			this.lines.splice(idx, 1);
			this._renderLines();
			this._reflectReadiness();
		});
		// The row or its Edit button opens the editor; a link or Remove does not.
		$tbody.find('.line-summary').on('click', (e) => {
			if ($(e.target).closest('a, .btn-remove').length) return;
			const idx = parseInt($(e.currentTarget).data('idx'), 10);
			this._expandLineEdit(idx);
		});
		$tbody.find('[data-save-edit]').on('click', (e) => {
			e.stopPropagation();
			const idx = parseInt($(e.currentTarget).data('save-edit'), 10);
			this._saveLineEdit(idx);
		});
		$tbody.find('[data-cancel-edit]').on('click', (e) => {
			e.stopPropagation();
			const idx = parseInt($(e.currentTarget).data('cancel-edit'), 10);
			this._collapseLineEdit(idx);
		});
		this._updateTotals();
	}

	_expandLineEdit(idx) {
		const line = this.lines[idx];
		if (!line || this._lineInUse()) return;
		const showConsignment = line.is_firearm && this._isConsignmentIntake();
		const $tbody = this.$body.find('#lines-tbody');
		// Collapse any other open editor first.
		$tbody.find('.line-edit-row').hide();
		$tbody.find('.line-summary').removeClass('editing');

		const $editRow = $tbody.find(`.line-edit-row[data-idx="${idx}"]`);
		const $sumRow = $tbody.find(`.line-summary[data-idx="${idx}"]`);
		$sumRow.addClass('editing');
		$editRow.show();

		const fp = (parent, opts) => this._control($editRow.find(parent), opts);

		this._lineTouched = false;
		this._editing = {};
		this._editing[idx] = {
			qty: fp('[data-edit-qty]', {
				label: __('Qty'), fieldtype: 'Float', fieldname: 'qty', reqd: 1,
			}),
			rate: fp('[data-edit-rate]', {
				label: __('Cost'), fieldtype: 'Currency', fieldname: 'rate',
				reqd: this._isTransfer() ? 0 : 1,
				read_only: this._isTransfer() ? 1 : 0,
				// Same as the pending card: entering a real cost retires the
				// "was it free?" question, clearing the box asks it again.
				change: () => {
					const z = this._editing && this._editing[idx] && this._editing[idx].zeroCost;
					if (z) z.sync();
				},
			}),
			sell_price: fp('[data-edit-sell_price]', {
				label: __('Sell Price'), fieldtype: 'Currency', fieldname: 'sell_price',
				read_only: this._isTransfer() ? 1 : 0,
			}),
			consignment_commission_pct: showConsignment ? fp('[data-edit-consignment_commission_pct]', {
				label: __('Consignment Commission %'), fieldtype: 'Percent', fieldname: 'consignment_commission_pct',
			}) : null,
			// The same escape hatch as the pending card. Present here too because
			// a cost is editable after the line is added — a line edited down to
			// $0 with no way to say WHY would be a payload the server refuses and
			// this page could not fix, which is the dead end being closed.
			zeroCost: this._buildZeroCostTrio(fp, $editRow, {
				wrapper: '[data-edit-zero-cost-wrapper]',
				detail: '[data-edit-zero-cost-detail]',
				confirmed: '[data-edit-zero_cost_confirmed]',
				reason: '[data-edit-zero_cost_reason]',
				note: '[data-edit-zero_cost_note]',
			}, () => (this._editing && this._editing[idx]
				? parseFloat(this._editing[idx].rate.get_value()) || 0 : 0)),
			serials: rgNeedsSerials(line) ? fp('[data-edit-serials]', {
				label: this._serialsLabel(line), fieldtype: 'Small Text', fieldname: 'serials', reqd: 1,
			}) : null,
			service: fp('[data-edit-service]', {
				label: __('Service needed (gunsmith / repair)'), fieldtype: 'Check', fieldname: 'service_need',
			}),
			manufacturer: line.is_firearm ? fp('[data-edit-manufacturer]', {
				label: __('Manufacturer'), fieldtype: 'Link', options: 'Brand', fieldname: 'manufacturer', reqd: 1,
			}) : null,
			model_name: line.is_firearm ? fp('[data-edit-model_name]', {
				label: __('Model'), fieldtype: 'Data', fieldname: 'model_name', reqd: 1,
			}) : null,
			firearm_type: line.is_firearm ? fp('[data-edit-firearm_type]', {
				label: __('Type'), fieldtype: 'Select', fieldname: 'firearm_type', reqd: 1,
				options: ffl.FIREARM_TYPE_OPTIONS,
			}) : null,
			caliber: line.is_firearm ? fp('[data-edit-caliber]', {
				label: __('Caliber'), fieldtype: 'Link', options: 'Caliber', fieldname: 'caliber', reqd: 1,
			}) : null,
			importer: line.is_firearm ? fp('[data-edit-importer]', {
				label: __('Importer'), fieldtype: 'Data', fieldname: 'importer',
			}) : null,
			is_antique: line.is_firearm ? fp('[data-edit-is_antique]', {
				label: __('Antique (pre-1899 / GCA-exempt)'), fieldtype: 'Check', fieldname: 'is_antique',
			}) : null,
			// Optional provenance, shown only while Antique is ticked (mirrors the
			// pending card). Never blocks the line from saving.
			year_made: line.is_firearm
				? fp('[data-edit-year_made]', this._yearMadeDf(line.item_year_made))
				: null,
		};
		// The wrapper's initial show/hide is baked into the _renderLines HTML, but
		// acquisition_type can change after a row was rendered (unlike is_firearm), so
		// keep the commission wrapper in sync with the control we just (re)built.
		$editRow.find('[data-edit-consignment-wrapper]').toggle(showConsignment);
		this._editing[idx].qty.set_value(line.qty);
		this._editing[idx].rate.set_value(line.rate);
		// Seeded AFTER the cost, because what the trio shows depends on it.
		this._editing[idx].zeroCost.set(line);
		this._editing[idx].service.set_value(line.service_need ? 1 : 0);
		// Sell price applies to every line now — seed it outside the firearm block.
		if (this._editing[idx].sell_price && line.sell_price > 0) {
			this._editing[idx].sell_price.set_value(line.sell_price);
		}
		if (this._editing[idx].consignment_commission_pct && line.consignment_commission_pct > 0) {
			this._editing[idx].consignment_commission_pct.set_value(line.consignment_commission_pct);
		}
		if (rgNeedsSerials(line)) {
			this._editing[idx].serials.set_value(line.serials.join('\n'));
			if (rgCanLackSerial(line)) {
				this._editing[idx].noSerial = this._noSerialCheck($editRow.find('[data-edit-no_serial]'), line.no_serial_qty);
			}
			// Size the serials textarea to match the current Qty (and re-size
			// when the user edits Qty mid-edit).
			this._sizeTextarea(this._editing[idx].serials, line.qty);
			this._editing[idx].qty.$input && this._editing[idx].qty.$input.on('input change', () => {
				const q = parseFloat(this._editing[idx].qty.get_value()) || 0;
				this._sizeTextarea(this._editing[idx].serials, q);
			});
		}
		if (line.is_firearm) {
			this._editing[idx].manufacturer.set_value(line.manufacturer || '');
			this._editing[idx].model_name.set_value(line.model_name || '');
			this._editing[idx].firearm_type.set_value(line.firearm_type || '');
			this._editing[idx].caliber.set_value(line.caliber || '');
			this._editing[idx].importer.set_value(line.importer || '');
			this._editing[idx].is_antique.set_value(line.is_antique ? 1 : 0);
			if (line.year_made) this._editing[idx].year_made.set_value(line.year_made);
			const toggleYearMade = () => {
				const on = !!this._editing[idx].is_antique.get_value();
				$editRow.find('[data-edit-year_made]').toggle(on);
				if (on) return;
				this._editing[idx].year_made.set_value('');
			};
			toggleYearMade();
			this._editing[idx].is_antique.$input
				&& this._editing[idx].is_antique.$input.on('change', toggleYearMade);
			if (line.antique_locked) {
				this._editing[idx].is_antique.$input && this._editing[idx].is_antique.$input.prop('disabled', true);
			}
		}
		this._reflectReadiness();
	}

	async _saveLineEdit(idx) {
		const line = this.lines[idx];
		const ctrls = this._editing && this._editing[idx];
		if (!line || !ctrls) return;
		const qty = parseFloat(ctrls.qty.get_value()) || 0;
		const rate = parseFloat(ctrls.rate.get_value()) || 0;
		const sell_price = ctrls.sell_price ? (parseFloat(ctrls.sell_price.get_value()) || 0) : 0;
		const consignment_commission_pct = ctrls.consignment_commission_pct
			? (parseFloat(ctrls.consignment_commission_pct.get_value()) || 0) : 0;
		if (qty <= 0) { frappe.msgprint(__('Enter a quantity.')); return; }
		// The same tiers the pending card applies — through the same kernel, so
		// a cost edited down to $0 after the line was added is asked the same
		// question the card asked, rather than being refused at Submit.
		const zc = ctrls.zeroCost ? ctrls.zeroCost.read() : {};
		const costGap = this._lineCostGap({ rate, ...zc });
		if (costGap) { frappe.msgprint(this._costGapMessage(costGap)); return; }
		// Sell Price intentionally optional here too — matches pending-card.
		// No serial box for this line (not serial-tracked): what it holds is kept.
		const serials = ctrls.serials
			? (ctrls.serials.get_value() || '').split('\n').map(s => s.trim()).filter(Boolean)
			: undefined;

		const no_serial_qty = rgNoSerialQty(ctrls.noSerial && ctrls.noSerial.get_value(), qty, serials);
		const gap = serials === undefined ? ''
			: this._serialGapMessage(rgSerialGap(line, qty, serials, no_serial_qty), qty, serials);
		if (gap) { frappe.msgprint(gap); return; }
		let fa = null;
		if (line.is_firearm) {
			fa = {
				manufacturer: ctrls.manufacturer.get_value() || '',
				model_name: ctrls.model_name.get_value() || '',
				firearm_type: ctrls.firearm_type.get_value() || '',
				caliber: ctrls.caliber.get_value() || '',
				importer: ctrls.importer.get_value() || '',
				is_antique: ctrls.is_antique.get_value() ? 1 : 0,
				year_made: parseInt(ctrls.year_made.get_value(), 10) || 0,
			};
			const missing = [];
			if (!fa.manufacturer) missing.push(__('Manufacturer'));
			if (!fa.model_name) missing.push(__('Model'));
			if (!fa.firearm_type) missing.push(__('Type'));
			if (!fa.caliber) missing.push(__('Caliber'));
			if (missing.length) {
				frappe.msgprint(__('Fill in {0}.', [missing.join(', ')]));
				return;
			}
		}

		const confirmed_serials = await ffl.confirmTypedSerials(serials);
		if (!confirmed_serials || !this._editing || this._editing[idx] !== ctrls) return;

		// A line that now carries a real cost — or a confirmed $0 — is no longer
		// the un-ticked-transfer leftover the re-prompt was about.
		if (line.needs_cost && (rate > 0 || zc.zero_cost_confirmed)) line.needs_cost = 0;
		rgApplyLineEdit(line, {
			qty, rate, zero: zc, sell_price, consignment_commission_pct, serials, no_serial_qty, confirmed_serials, fa,
			service_need: ctrls.service.get_value() ? 1 : 0,
		});
		this._editing = {};
		this._renderLines();
		this._reflectReadiness();
	}

	_collapseLineEdit(idx) {
		const $tbody = this.$body.find('#lines-tbody');
		$tbody.find(`.line-edit-row[data-idx="${idx}"]`).hide();
		$tbody.find(`.line-summary[data-idx="${idx}"]`).removeClass('editing');
		if (this._editing) delete this._editing[idx];
		this._reflectReadiness();
	}

	_updateTotals() {
		const total = this.lines.reduce((s, l) => s + (l.qty * l.rate), 0);
		this.$body.find('#line-count').text(__('Total of {0}', [ffl.count(this.lines.length, 'line', 'lines')]));
		this.$body.find('#total').text(format_currency(total));
	}

	_reflectReadiness() {
		const individual = this.fields.acquisition_source
			&& this.fields.acquisition_source.get_value() === 'Individual';
		// A session made only of order buckets books each receive against the
		// order's own house (receive_lines): no supplier / source to pick here.
		const ordersOnly = this.lines.length > 0 && this.lines.every((l) => rgBucketOf(l) !== 'stock');
		const supplierOk = individual || ordersOnly || !!this.fields.supplier.get_value();
		const sellerOk = !individual || (
			!!this.fields.seller_customer.get_value()
			&& !!this.fields.seller_first_name.get_value()
			&& !!this.fields.seller_last_name.get_value()
			&& !!this.fields.seller_id_type.get_value()
			&& !!this.fields.seller_id_number.get_value()
			&& !!this.fields.seller_address_line1.get_value()
			&& !!this.fields.seller_city.get_value()
			&& !!this.fields.seller_state.get_value()
			&& !!this.fields.seller_zip.get_value());
		const sourceOk = ordersOnly || !!this.fields.source.get_value();
		const linesOk = this.lines.length > 0;
		const $btn = this.$body.find('#btn-submit');
		const $rd = this.$body.find('#readiness');
		const missing = [];
		if (!supplierOk) missing.push(__('Supplier'));
		if (!sellerOk) missing.push(__('Seller + ID'));
		if (!sourceOk) missing.push(__('Source'));
		if (!linesOk && !this.pending) missing.push(__('Item'));
		if (this.pending) missing.push(__('Add or cancel the open item'));
		if (this._lineOpen()) missing.push(__('Save or cancel the open line'));
		// The per-line readiness gate the "no blanket cost > 0 rule" decision left
		// behind, now asking the same kernel _addPending asks. A line is
		// added valid, but a HEADER change can invalidate it afterwards —
		// un-ticking FFL Transfer (custody_zeroed → needs_cost) or moving the
		// Acquisition Type off Consignment both turn a legitimate $0 into a
		// purchase that has not said why. Both land here rather than at Submit.
		const awaitingCost = this.lines.filter((l) => this._lineCostGap(l));
		if (awaitingCost.length) {
			const codes = awaitingCost.map((l) => l.item_code).join(', ');
			missing.push(awaitingCost.some((l) => l.needs_cost)
				? __('Cost for {0}, no longer a transfer', [codes])
				: __('Cost for {0}', [codes]));
		}
		// A staged gun (Incoming panel) whose echoed serial was blank needs the
		// serial read off the gun before it can book.
		const noSerial = this.lines.filter((l) => rgNeedsSerials(l)
			&& l.serials.length + (l.no_serial_qty || 0) !== Math.round(l.qty));
		if (noSerial.length) {
			missing.push(__('Serial for {0}', [noSerial.map((l) => l.item_code).join(', ')]));
		}
		if (missing.length) {
			$rd.text(__('Required: ') + missing.join(', '));
			$btn.prop('disabled', true);
		} else {
			$rd.text('');
			$btn.prop('disabled', !!this._submitting);
		}
		this._updateTotals();
	}

	// ------------------------------------------------ submit, one receive per bucket

	// Order buckets first (receive_lines: booked against the order's own house,
	// serials the receiver typed, then held for the customer), then the stock
	// bucket (create_receive, the classic path). A bucket that fails stays in the
	// session so it can be fixed and submitted again. One Submit at a time
	// (_submitting, until finish()): only the lines sent leave the page.
	//
	// Bought from a private seller: the server says first whether and how much the
	// seller is paid (seller_payment_preview: the rule and the amount the receipt
	// will book), then one dialog asks how (Cash already picked). The answer lasts
	// for this one Submit (finish() clears it): a retry asks again.
	_submitBuckets() {
		if (this._submitting) return;
		if (this.fields.acquisition_source.get_value() === 'Individual' && !this._sellerPayment) {
			this._askSellerPayment();
			return;
		}
		const groups = rgGroupByBucket(this.lines);
		const order = Object.keys(groups).filter((k) => k !== 'stock');
		this._submitting = true;
		const $btn = this.$body.find('#btn-submit');
		$btn.prop('disabled', true).text(__('Receiving…'));
		const failed = [];
		const results = [];
		const next = (i) => {
			if (i >= order.length) {
				this._submitStockBucket(groups.stock || [], failed, results);
				return;
			}
			const key = order[i];
			const lines = groups[key];
			const bucket = lines[0].bucket;
			const isInvoice = bucket.kind === 'invoice';
			const items = lines.map(rgBucketItem);
			const posting_date = this._postingDate();
			frappe.call({
				method: isInvoice
					? 'ffl_integrations.distributor.receive_bridge.receive_invoice_lines'
					: 'ffl_integrations.distributor.receive_bridge.receive_lines',
				args: isInvoice ? { invoice_name: bucket.name, items: JSON.stringify(items), posting_date }
					: { do_name: bucket.name, items: JSON.stringify(items), posting_date },
				freeze: true, freeze_message: __('Receiving…'),
			}).then((r) => {
				results.push({ bucket: key, name: (r.message || {}).name, lines });
				this._dropLines(lines);
				next(i + 1);
			}, () => { failed.push(rgCandLabel(lines[0].do_meta) || bucket.name); next(i + 1); });
		};
		next(0);
	}

	_askSellerPayment() {
		if (this._asking || (this._payDialog && this._payDialog.display)) return;  // a second click on Submit
		this._asking = true;
		const stock = this.lines.filter((l) => rgBucketOf(l) === 'stock');
		frappe.call({
			method: 'ffl_core.api.receive_goods.seller_payment_preview',
			args: { payload: JSON.stringify(this._stockPayload(stock)) },
			callback: (r) => {
				const preview = r.message || {};
				if (!preview.pays) {
					this._sellerPayment = { method: null };  // nobody is paid at receipt: submit as it is
					this._submitBuckets();
					return;
				}
				this._showPayDialog(preview);
			},
			always: () => { this._asking = false; },
		});
	}

	_showPayDialog(preview) {
		const esc = frappe.utils.escape_html;
		const seller = [this.fields.seller_first_name.get_value(), this.fields.seller_last_name.get_value()]
			.filter(Boolean).join(' ');
		const dialog = this._payDialog = new frappe.ui.Dialog({
			title: __('Pay the seller'),
			fields: [
				{ fieldtype: 'HTML', options: `<p>${__('Pay {0} <b>{1}</b> for these goods.', [
					esc(seller || __('the seller')), format_currency(preview.amount)])}</p>` },
				{ fieldtype: 'Select', fieldname: 'method', label: __('Paid by'), reqd: 1,
					options: preview.methods.join('\n'), default: 'Cash' },
				{ fieldtype: 'Data', fieldname: 'reference', label: __('Check or confirmation number'),
					depends_on: "eval:doc.method !== 'Cash'", mandatory_depends_on: "eval:doc.method !== 'Cash'" },
			],
			primary_action_label: __('Pay & Receive'),
			primary_action: (v) => {
				// The shared check (pos_tender_guard.js), against the server's methods.
				const gap = ffl.payoutProblem(v.method, v.reference, preview.methods);
				if (gap) {
					frappe.msgprint(gap === 'reference' ? __('Enter the check or confirmation number.')
						: __('Pick how the seller was paid.'));
					return;
				}
				dialog.hide();
				this._sellerPayment = { method: v.method, reference: String(v.reference || '').trim() };
				this._submitBuckets();
			},
		});
		dialog.show();
	}

	_submitStockBucket(stockLines, failed, results) {
		const finish = () => {
			this._submitting = false;
			this._sellerPayment = null;
			this._renderLines();
			this._reflectReadiness();
			this._loadIncoming();
			this.$body.find('#btn-submit').text(__('Submit & Receive'));
			const esc = frappe.utils.escape_html;
			const ok = results.map((x) => {
				const cand = x.lines && x.lines[0].do_meta;
				return `<a href="/desk/purchase-receipt/${x.name}">${x.name}</a>: ${cand ? esc(this._bucketText(cand)) : __('Store stock')}`
					+ (x.paid ? `, ${__('seller paid {0} ({1})', [format_currency(x.paid.amount), esc(x.paid.method)])}` : '');
			});
			if (ok.length) frappe.show_alert({ message: ok.join('<br>'), indicator: 'green' }, 10);
			if (failed.length) {
				frappe.msgprint({
					title: __('Not everything was received'), indicator: 'orange',
					message: __('Still on this page: {0}. Fix the problem and submit again.', [esc(failed.join(', '))]),
				});
			}
			// An item card opened, or a line added, while this ran is the start of the next receipt.
			if (!this.lines.length && !this.pending) this._resetForNext();
		};
		if (!stockLines.length) { finish(); return; }
		this._submitStock(stockLines, (name, message) => {
			if (name) {
				results.push({ bucket: 'stock', name, paid: (message || {}).seller_payment });
				this._dropLines(stockLines);
				ffl.showNoSerialNames((message || {}).no_serial);
			} else {
				failed.push(__('store stock'));
			}
			finish();
		});
	}

	_dropLines(sent) {
		this.lines = this.lines.filter((l) => !sent.includes(l));
	}

	// The create_receive payload of these lines (also what seller_payment_preview reads).
	_stockPayload(lines) {
		return {
			supplier: this.fields.supplier.get_value(),
			source: this.fields.source.get_value(),
			acquisition_type: this.fields.acquisition_type.get_value(),
			acquisition_source: this.fields.acquisition_source.get_value(),
			is_ffl_transfer: this.fields.is_ffl_transfer.get_value() ? 1 : 0,
			transfer_for_customer: this.fields.transfer_for_customer.get_value(),
			seller_customer: this.fields.seller_customer.get_value(),
			seller_first_name: this.fields.seller_first_name.get_value(),
			seller_middle_name: this.fields.seller_middle_name.get_value(),
			seller_last_name: this.fields.seller_last_name.get_value(),
			seller_suffix: this.fields.seller_suffix.get_value(),
			seller_address_line1: this.fields.seller_address_line1.get_value(),
			seller_city: this.fields.seller_city.get_value(),
			seller_state: this.fields.seller_state.get_value(),
			seller_zip: this.fields.seller_zip.get_value(),
			id_type: this.fields.seller_id_type.get_value(),
			id_number: this.fields.seller_id_number.get_value(),
			id_document: this.fields.seller_id_document.get_value(),
			posting_date: this._postingDate(),
			notes: this.fields.notes.get_value(),
			// How the private seller was paid (the Pay the seller dialog); absent otherwise.
			...(this._sellerPayment && this._sellerPayment.method ? {
				seller_payment_method: this._sellerPayment.method,
				seller_payment_reference: this._sellerPayment.reference,
			} : {}),
			items: lines.map((l) => ({
				item_code: l.item_code,
				qty: l.qty,
				rate: l.rate,
				// The zero-cost trio (create_receive Schema): confirmed + reason,
				// plus the note the server REQUIRES when the reason is "Other".
				// Sent on every line, not only the $0 ones — the server reads
				// them only where they matter, and a conditional here would be a
				// second place for the tiers to be decided.
				zero_cost_confirmed: l.zero_cost_confirmed ? 1 : 0,
				zero_cost_reason: l.zero_cost_reason || '',
				zero_cost_note: l.zero_cost_note || '',
				sell_price: l.sell_price || 0,
				consignment_commission_pct: l.consignment_commission_pct || 0,
				serials: l.serials,
				// Asked when the box was ticked (_noSerialCheck).
				no_serial_qty: l.no_serial_qty || 0,
				no_serial_confirmed: l.no_serial_qty ? 1 : 0,
				confirmed_serials: l.confirmed_serials || [],
				service_need: l.service_need ? 1 : 0,
				manufacturer: l.manufacturer || '',
				model_name: l.model_name || '',
				firearm_type: l.firearm_type || '',
				caliber: l.caliber || '',
				importer: l.importer || '',
				is_antique: l.is_antique ? 1 : 0,
				year_made: l.year_made || 0,
				storage_location: l.storage_location || '',
			})),
		};
	}

	_submitStock(lines, onDone) {
		frappe.call({
			method: 'ffl_core.api.receive_goods.create_receive',
			args: { payload: JSON.stringify(this._stockPayload(lines)) },
			freeze: true, freeze_message: __('Receiving…'),
		}).then((r) => onDone(r.message?.ok ? r.message.name : null, r.message), () => onDone(null));
	}

	_resetForNext() {
		this.lines = [];
		this.pending = null;
		this.session = { choices: {} };
		this.fields.scan.set_value('');
		this.fields.notes.set_value('');
		this._filledDate = frappe.datetime.now_date();
		this.fields.posting_date.set_value(this._filledDate);
		// The seller's identity and the transfer box belong to THIS receive: kept,
		// the next private purchase would be booked (and pushed to the bound book)
		// under the previous seller's name, ID and address. Supplier, source and
		// acquisition type stay, so batch distributor receiving still works.
		this._seller = '';
		['seller_customer', 'seller_first_name', 'seller_middle_name', 'seller_last_name',
			'seller_suffix', 'seller_id_type', 'seller_id_number', 'seller_id_document',
			'seller_address_line1', 'seller_city', 'seller_state', 'seller_zip',
		].forEach((f) => this.fields[f].set_value(''));
		this.fields.is_ffl_transfer.set_value(0);
		this._onTransferChange();  // hides transfer_for_customer and clears it
		this.$body.find('#pending-area').empty();
		if (this._itemPicker) this._itemPicker.close();
		this._renderLines();
		this._reflectReadiness();
		this.$body.find('#btn-submit').text(__('Submit & Receive'));
		this.fields.scan.set_focus?.();
	}
}

// Node unit tests import the pure kernel (no DOM / Frappe). Harmless in the
// browser, where `module` is undefined.
if (typeof module !== 'undefined' && module.exports) {
	module.exports = {
		ReceiveGoodsApp,
		rgCanLackSerial,
		rgNoSerialQty,
		rgSerialsText,
		RG_ZERO_COST_REASONS,
		RG_ZERO_COST_OTHER,
		RG_CONSIGNMENT_ACQUISITION_TYPES,
		rgIsConsignmentAcquisitionType,
		rgLineCostGap,
		rgOpeningCost,
		rgCatalogCost,
		rgFreshDate,
		rgBucketKey,
		rgBucketOf,
		rgGroupByBucket,
		rgCandKind,
		rgCandBucket,
		rgCandLabel,
		rgSessionQtyFor,
		rgInvoiceCandidate,
		rgHasRoom,
		rgBucketItem,
		rgSlotRows,
		rgApplyLineEdit,
		rgNeedsSerials,
		rgSerialGap,
		rgLoadShipments,
	};
}
