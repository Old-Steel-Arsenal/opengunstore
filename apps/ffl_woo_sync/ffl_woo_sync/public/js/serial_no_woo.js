/**
 * Serial No form: Send to WooCommerce, and Actions > Delist from WooCommerce, for one gun.
 *
 * Only for a firearm priced gun by gun (is_firearm and not uniform_sell_price): the others are one
 * product, listed from the Item form. A delisted gun keeps its product id, so the Delist action reads
 * woo_delisted too, and the form says "Delisted from WooCommerce"; Send puts it back.
 */
frappe.ui.form.on('Serial No', {
    refresh(frm) {
        if (frm.is_new() || !frm.doc.item_code) return;

        frappe.db
            .get_value('Item', frm.doc.item_code, ['is_firearm', 'uniform_sell_price'])
            .then(function (r) {
                const item = (r && r.message) || {};
                // cint(), not Boolean(): get_value can answer "0", which Boolean() reads as true.
                const is_per_serial =
                    cint(item.is_firearm) && !cint(item.uniform_sell_price);
                if (!is_per_serial) return;

                if (cint(frm.doc.woo_delisted)) {
                    frm.dashboard.add_indicator(__('Delisted from WooCommerce'), 'orange');
                }

                if (frm.doc.status === 'Active') {
                    frm.add_custom_button(__('Send to WooCommerce'), function () {
                        frappe.call({
                            method: 'ffl_woo_sync.woocommerce.client_api.push_serial_now',
                            args: { serial_no: frm.doc.name },
                            freeze: true,
                            freeze_message: __('Sending to WooCommerce…'),
                            callback(resp) {
                                const r = resp.message || {};
                                if (r.ok) {
                                    frappe.show_alert({
                                        message: __('Sent to WooCommerce as product {0}.', [r.woo_product_id]),
                                        indicator: 'green',
                                    });
                                    frm.reload_doc();
                                    return;
                                }
                                if (r.skipped) {
                                    frappe.msgprint({
                                        title: __('Not sent to WooCommerce'),
                                        message: r.message,
                                        indicator: 'orange',
                                    });
                                    frm.reload_doc();
                                }
                            },
                        });
                    });
                }

                if (frm.doc.woo_product_id && !cint(frm.doc.woo_delisted)) {
                    frm.add_custom_button(__('Delist from WooCommerce'), function () {
                        frappe.confirm(
                            __('Take {0} off the web store? Its product becomes a draft with stock 0.', [frappe.utils.escape_html(frm.doc.name)]),
                            function () {
                                frappe.call({
                                    method: 'ffl_woo_sync.woocommerce.client_api.delist_serial_now',
                                    args: { serial_no: frm.doc.name },
                                    freeze: true,
                                    freeze_message: __('Delisting from WooCommerce…'),
                                    callback(resp) {
                                        if (resp.message && resp.message.ok) {
                                            frappe.show_alert({ message: __('Delisted from WooCommerce.'), indicator: 'green' });
                                            frm.reload_doc();
                                        }
                                    },
                                });
                            }
                        );
                    }, __('Actions'));
                }
            });
    },
});
