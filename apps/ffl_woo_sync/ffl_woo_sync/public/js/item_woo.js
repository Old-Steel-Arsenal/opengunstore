/**
 * Item form: Send to WooCommerce, and Actions > Delist from WooCommerce.
 *
 * Send calls push_item_now; the server decides between one product and one per Active gun. Delist sets
 * the product to draft with stock 0. A delisted record keeps its product id, so the Delist action reads
 * woo_delisted too, and the form says "Delisted from WooCommerce"; Send puts it back.
 */
frappe.ui.form.on('Item', {
    refresh(frm) {
        if (frm.is_new()) return;
        const esc = frappe.utils.escape_html;

        if (cint(frm.doc.woo_delisted)) {
            frm.dashboard.add_indicator(__('Delisted from WooCommerce'), 'orange');
        }

        frm.add_custom_button(__('Send to WooCommerce'), function () {
            frappe.call({
                method: 'ffl_woo_sync.woocommerce.client_api.push_item_now',
                args: { item_code: frm.doc.name },
                freeze: true,
                freeze_message: __('Sending to WooCommerce…'),
                callback(r) {
                    if (!r.message) return;
                    const msg = r.message;
                    // What was refused or failed is named: a gun still in draft must not read as sent.
                    const report = (sent, title, held) => {
                        if (!held.length) return frappe.show_alert({ message: sent, indicator: msg.ok ? 'green' : 'orange' });
                        frappe.msgprint({ title, indicator: 'orange', message: `<p>${sent}</p><ul>${held
                            .map(([name, why]) => `<li><b>${esc(name)}</b>: ${esc(why)}</li>`).join('')}</ul>` });
                    };
                    // Per-gun answers have "pushed"; a single product has "woo_product_id".
                    if (Object.prototype.hasOwnProperty.call(msg, 'pushed')) {
                        report(__('Sent {0} of {1} guns to WooCommerce.', [msg.pushed.length, msg.total]), __('Some guns were not sent'),
                            (msg.skipped || []).map((s) => [s.serial_no, s.message || s.reason])
                                .concat((msg.errors || []).map((e) => [e.serial_no, e.error])));
                    } else if (msg.skipped) {
                        frappe.msgprint({
                            title: __('Not sent to WooCommerce'),
                            message: msg.message,
                            indicator: 'orange',
                        });
                    } else {
                        report(__('Sent to WooCommerce as product {0}.', [msg.woo_product_id]), __('Some variants were not sent'),
                            Object.entries(msg.variation_errors || {}));
                    }
                    frm.reload_doc();
                },
            });
        });

        if (frm.doc.woo_product_id && !cint(frm.doc.woo_delisted)) {
            frm.add_custom_button(__('Delist from WooCommerce'), function () {
                frappe.confirm(
                    __('Take {0} off the web store? Its product becomes a draft with stock 0.', [esc(frm.doc.item_name || frm.doc.name)]),
                    function () {
                        frappe.call({
                            method: 'ffl_woo_sync.woocommerce.client_api.delist_item_now',
                            args: { item_code: frm.doc.name },
                            freeze: true,
                            freeze_message: __('Delisting from WooCommerce…'),
                            callback(r) {
                                if (r.message && r.message.ok) {
                                    frappe.show_alert({ message: __('Delisted from WooCommerce.'), indicator: 'green' });
                                    frm.reload_doc();
                                }
                            },
                        });
                    }
                );
            }, __('Actions'));
        }
    },
});
