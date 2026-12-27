// POS Invoice desk form — manager "Void Card Charge" button.
//
// Reverses an UNSETTLED card capture on the processor that took it (Payroc
// has no discrete /void; its adapter PATCHes …/reverse). The primary case is a held order: under the
// charge-before-4473 flow a firearm sale takes payment then waits as a DRAFT
// for the 4473/NICS — if the buyer is denied, the manager voids the card here
// and deletes the draft. Settled/submitted sales must refund via POS Return
// instead (voiding a submitted sale would leave the books claiming payment),
// so the button is draft-only. Manager-gated, mirroring the server
// _check_refund_perm.

frappe.ui.form.on('POS Invoice', {
	refresh(frm) {
		const isManager = frappe.user.has_role('Sales Manager')
			|| frappe.user.has_role('System Manager');

		// Void Card Charge — reverse an unsettled card capture on a held draft.
		// Multi-card era: any live CHARGED row is voidable regardless of the
		// aggregate status (an in-flight sibling instruction must not hide the
		// button); legacy single-stamp invoices keep the old rule.
		const status = frm.doc.card_status;
		const pcMath = window.ffl && window.ffl.cardCharges;
		const liveRows = pcMath ? pcMath.liveChargeRows(frm.doc) : [];
		const canVoid = frm.doc.docstatus === 0            // unsettled draft only
			&& (liveRows.length
				|| (frm.doc.card_unique_reference
					&& (status === 'CHARGED' || status === 'PARTIAL')))
			&& isManager;
		if (canVoid) {
			frm.add_custom_button(__('Void Card Charge'), () => voidCardCharge(frm));
		}

		// Manager Override 4473 — force-complete a firearm sale whose 4473 was
		// completed in FastBound but never synced back (a serial edited in the
		// shared account, a deleted disposition, FastBound down). Pending is the
		// usual state; N/A happens when the clerk ran the 4473 straight in
		// FastBound without the POS button, so
		// any not-yet-Completed draft with a firearm on it qualifies. Manager-
		// only; books an audited manual-override Retail Sale disposition so
		// Complete Order unlocks.
		const canOverride = frm.doc.docstatus === 0
			&& !frm.doc.is_return
			&& frm.doc.form_4473_status !== 'Completed'
			&& isManager;
		if (canOverride) {
			const addOverride = () => frm.add_custom_button(__('Manager Override 4473'), () => override4473(frm));
			if (frm.doc.form_4473_status === 'Pending') {
				addOverride();
			} else {
				// N/A: only offer it when the order actually carries a firearm.
				const codes = (frm.doc.items || []).map((r) => r.item_code).filter(Boolean);
				if (codes.length) {
					frappe.call({
						method: 'ffl_core.firearm.firearm_items_in',
						args: { item_codes: codes },
					}).then((r) => {
						if (r && r.message && r.message.length && frm.doc.name) addOverride();
					});
				}
			}
		}

		// View Signed 4473 — the stored FastBound link needs the API key (a
		// browser click on it is a 401), so open this 4473's Form 4473 Log row
		// through the viewer (private copy, else FastBound; 4473 roles; Access Log).
		// Only the 4473 roles may read the log (the same set as COUNTER_4473_ROLES);
		// anyone else would get a permission popup on every such invoice.
		if (frm.doc.fastbound_4473_pdf_url && !frm.is_new()
				&& frappe.user.has_role(['Sales User', 'Sales Manager', 'System Manager'])) {
			frappe.db.get_value('Form 4473 Log', { pdf_url: frm.doc.fastbound_4473_pdf_url }, 'name')
				.then(({ message }) => {
					if (message && message.name) {
						frm.add_custom_button(__('View Signed 4473'), () => ffl.open4473Pdf(message.name));
					}
				});
		}

		// Unlock Card Refund — clear a return's UNKNOWN-OUTCOME re-refund lock
		// after the manager verified in the processor's portal that the refund did
		// NOT land. PARTIAL:* locks never unlock (the sentinel
		// is the one record of what this return already pushed back — its
		// residue goes to back-office manual processing), and real refund
		// references are completed refunds, not locks. Locked returns are
		// normally DRAFTS (the refund runs before submit), so the button shows
		// on drafts and submitted docs alike. Server re-checks everything.
		const unlockable = pcMath
			&& pcMath.isUnlockableLock(frm.doc.card_refund_reference);
		if (frm.doc.is_return && frm.doc.docstatus !== 2 && unlockable && isManager) {
			frm.add_custom_button(__('Unlock Card Refund'), () => unlockCardRefund(frm));
		}

		// Confirm Portal Refund — the manager exit for the switched-off refund
		// guard: a return of a GATEWAY-charged sale cannot submit while the card
		// processor that charged it is off until the portal refund is recorded here (its own field + timeline,
		// never the tender row's reference_no — that field is force-collected by
		// the standalone-terminal rule and cannot double as this guard's
		// evidence). Shown when the original carries gateway money facts and its
		// processor is not the one switched on now (none on, or the store has moved
		// to another processor); the server re-checks everything.
		// While the processor is on, the server offers it for a refund the POS cannot send
		// (payments.api.offer_portal_refund: a firearm return, a locked refund).
		if (isManager && (frm.doc.__onload || {}).card_portal_refund) {
			frm.add_custom_button(__('Confirm Portal Refund'), () => confirmPortalRefund(frm))
				.removeClass('btn-default').addClass('btn-danger');
		}
		const active = frappe.boot && frappe.boot.ffl_card_processor;
		if (window.ffl && window.ffl.switches && pcMath && pcMath.chargingProcessorOff
				&& active && frm.doc.is_return && frm.doc.docstatus !== 2
				&& frm.doc.return_against && !frm.doc.card_oob_refund_reference
				&& isManager) {
			// Which processor took the original's card money (its first live row;
			// none = a stamp-only sale from before rows, which was Payroc). Only
			// asked while a processor is on: with none on, any one is off.
			const chargedBy = Number(active.enabled)
				? frappe.db.get_value('Card Charge', { parent: frm.doc.return_against,
					parenttype: 'POS Invoice', status: 'CHARGED' }, 'processor', null, 'POS Invoice')
					.then((r) => (r.message || {}).processor || '')
				: Promise.resolve('');
			chargedBy.then((code) => {
				if (!pcMath.chargingProcessorOff(code, active)) return;
				return frappe.db.get_value('POS Invoice', frm.doc.return_against,
					['card_unique_reference', 'card_status']).then((r) => {
					const o = (r.message || {});
					if (!o.card_unique_reference && !o.card_status) return;
					frm.add_custom_button(__('Confirm Portal Refund'), () => confirmPortalRefund(frm));
				});
			});
		}
	},
});

// The active card processor's name for messages ("Payroc" on a Payroc store).
function cardLabel() {
	return window.ffl.switches.cardProcessorLabel();
}

function unlockCardRefund(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Unlock Card Refund'),
		fields: [
			{
				fieldtype: 'HTML', fieldname: 'warn',
				options: `<p class="text-danger">${
					__('The last refund may have reached the card. Look in the {0} portal first. If any refund is there, do not unlock: the customer would be paid twice.', [cardLabel()])
				}</p>`,
			},
			{
				fieldtype: 'Small Text', fieldname: 'reason', reqd: 1,
				label: __('What the {0} portal shows', [cardLabel()]),
			},
		],
		primary_action_label: __('No refund there, unlock'),
		primary_action(values) {
			d.hide();
			frappe.dom.freeze(__('Unlocking…'));
			frappe.call({
				method: 'ffl_integrations.payments.api.unlock_refund_lock',
				args: { return_invoice_name: frm.doc.name, reason: values.reason },
				callback(r) {
					frappe.dom.unfreeze();
					if (r.message && r.message.ok) {
						frappe.show_alert({
							message: __('Unlocked. The refund can be sent again.'),
							indicator: 'green',
						});
						frm.reload_doc();
					}
				},
				error() { frappe.dom.unfreeze(); },
			});
		},
	});
	d.show();
	d.get_primary_btn().removeClass('btn-primary').addClass('btn-danger');
}

function override4473(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Manager Override 4473'),
		fields: [
			{
				fieldtype: 'HTML', fieldname: 'warn',
				options: `<p>${
					__('Only when the 4473 and NICS check are complete in FastBound but not here. The sale goes in the bound book under your name. FastBound is not updated: check its bound book yourself.')
				}</p>`,
			},
			{
				fieldtype: 'Small Text', fieldname: 'reason', reqd: 1,
				label: __('Reason'),
			},
		],
		primary_action_label: __('Override 4473'),
		primary_action(values) {
			d.hide();
			frappe.dom.freeze(__('Saving…'));
			frappe.call({
				method: 'ffl_integrations.fastbound.pos_4473.manager_override_4473',
				args: { invoice_name: frm.doc.name, reason: values.reason },
				callback(r) {
					frappe.dom.unfreeze();
					if (r.message && r.message.ok) {
						frappe.show_alert({
							message: __('4473 overridden for {0}. The order can be completed.',
								[ffl.count(r.message.n_firearms, 'firearm', 'firearms')]),
							indicator: 'green',
						});
						frm.reload_doc();
					}
				},
				error() { frappe.dom.unfreeze(); },
			});
		},
	});
	d.show();
	d.get_primary_btn().removeClass('btn-primary').addClass('btn-danger');
}

function voidCardCharge(frm) {
	// Multi-card sale → one charge row is reversed at a time; the manager
	// picks which. Single charge (row or legacy stamp) → no picker. Picker
	// labels are index-mapped back to unique_reference by the pure module —
	// values never round-trip through display text.
	const pcMath = window.ffl && window.ffl.cardCharges;
	const live = pcMath ? pcMath.liveChargeRows(frm.doc) : [];
	const picker = pcMath ? pcMath.buildVoidPicker(frm.doc.card_charges) : null;
	const multi = live.length > 1;
	const amount = live.length === 1 ? flt(live[0].amount)
		: (flt(frm.doc.card_charged_amount) || flt(frm.doc.grand_total));
	const fields = [
		{
			fieldtype: 'HTML', fieldname: 'warn',
			options: `<p>${multi
				? __('Voids one card at a time. Works only on the day of the charge, before the batch closes.')
				: __('<b>{0}</b> goes back to the card. Works only on the day of the charge, before the batch closes.', [format_currency(amount)])
			}</p>`,
		},
	];
	if (multi) {
		fields.push({
			fieldtype: 'Select', fieldname: 'charge', reqd: 1,
			label: __('Charge to void'),
			options: picker.labels.join('\n'),
		});
	}
	fields.push({
		fieldtype: 'Small Text', fieldname: 'reason', reqd: 1,
		label: __('Reason'),
	});
	const d = new frappe.ui.Dialog({
		title: __('Void Card Charge'),
		fields: fields,
		primary_action_label: __('Void the charge'),
		primary_action(values) {
			d.hide();
			frappe.dom.freeze(__('Voiding…'));
			frappe.call({
				method: 'ffl_integrations.payments.api.void_pos_invoice',
				args: {
					invoice_name: frm.doc.name, reason: values.reason,
					unique_reference: multi ? picker.resolve(values.charge) : undefined,
				},
				callback(r) {
					frappe.dom.unfreeze();
					if (r.message && r.message.ok) {
						frappe.show_alert({
							message: __('Card charge voided. Delete this draft or take payment again.'),
							indicator: 'green',
						});
						frm.reload_doc();
					}
				},
				// On a throw (gateway declined / already settled / no payment) the
				// server message surfaces automatically; just lift the freeze.
				error() { frappe.dom.unfreeze(); },
			});
		},
	});
	d.show();
	d.get_primary_btn().removeClass('btn-primary').addClass('btn-danger');
}


function confirmPortalRefund(frm) {
	const d = new frappe.ui.Dialog({
		title: __('Confirm Portal Refund'),
		fields: [
			{
				fieldtype: 'HTML', fieldname: 'warn',
				options: `<p>${__('The POS cannot send this refund. Refund the card in the processor\'s portal first. Recording it here moves no money.')}</p>`,
			},
			{
				fieldtype: 'Data', fieldname: 'portal_reference', reqd: 1,
				label: __('Portal refund reference'),
				description: __('Never the card number.'),
			},
			{
				fieldtype: 'Small Text', fieldname: 'reason', reqd: 1,
				label: __('What you checked in the portal'),
			},
		],
		primary_action_label: __('Record refund'),
		primary_action(values) {
			d.hide();
			frappe.dom.freeze(__('Recording…'));
			frappe.call({
				method: 'ffl_integrations.payments.api.confirm_out_of_band_refund',
				args: {
					return_invoice_name: frm.doc.name,
					portal_reference: values.portal_reference,
					reason: values.reason,
				},
				callback(r) {
					frappe.dom.unfreeze();
					if (r.message && r.message.ok) {
						frappe.show_alert({
							message: __('Portal refund {0} recorded.', [r.message.portal_reference]),
							indicator: 'green',
						});
						frm.reload_doc();
					}
				},
				error() { frappe.dom.unfreeze(); },
			});
		},
	});
	d.show();
}
