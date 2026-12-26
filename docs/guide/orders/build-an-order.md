# Build an order and its splits

For counter staff, when the buyer is not walking out with the goods today: a gun mailed to a dealer, accessories shipped to a home, or something the store has to order in.

You build every such order on the **Create Order** page. Open it from **Create order** under **Sales** in the sidebar, or click **New order** at the top of the [Dashboard](../start/dashboard.md).

<figure markdown>
![The Create Order page](../screenshots/page-create-order.webp){ .screenshot }
<figcaption>Create Order runs top to bottom: Buyer, Items, Ship to, Payment, Fulfillment.</figcaption>
</figure>

This page explains the screen. Walk-throughs: [Ship a firearm to another dealer](ship-to-dealer.md), [Ship accessories to a customer](ship-to-customer.md), [Deposits and special orders](special-orders.md).

## Before you start

- You need one of these roles: Sales User, Sales Manager, Stock Manager, or System Manager. See [Roles and sign-in](../start/roles.md).
- The register must be set up for the store that holds the guns. No register shift is needed.
- The page never runs a Form 4473. A gun handed over at your counter goes through the register instead. See [Sell a gun](../counter/sell-a-gun.md).

## Steps

1. Pick the buyer type: **Individual** or **Business (FFL)**.
2. Fill in the buyer.
3. Add the items.
4. If any line comes from a distributor, click **Plan fulfillment**, then **Apply plan**.
5. Under **Ship to**, set the **Destination FFL** for a firearm (see [Ship a firearm to another dealer](ship-to-dealer.md)), type an address for anything else, or tick **Pickup in store**.
6. Take the payment, or tick **Pay later**.
7. Pick how the order ships: **Dispose later** or **Dispose & ship now**.
8. Click **Create Order**.

The bar at the bottom lists what is still missing after "Required:". **Create Order** works once nothing is.

## Buyer

Pick **Individual** for a retail customer. Pick **Business (FFL)** when the buyer is another licensed dealer buying on its own license.

An individual's firearms may not leave the store until the order is paid in full. A business may ship on account. A **Business (FFL)** order cannot include a distributor line.

For an individual, pick the **Customer**. FFL dealers are not listed. **Phone** and **Receipt Email** fill from the customer, and can be changed for this order. To add someone new, see [Customers](../counter/customers.md).

The pencil beside **Customer** opens **Fix Customer Name**, for spelling fixes only.

For a business buyer, see [Ship a firearm to another dealer](ship-to-dealer.md#a-dealer-buying-on-its-own-license).

In California, a peace officer or law enforcement agency can be exempt from the firearm excise tax. See [Peace-officer excise exemption](ship-to-customer.md#peace-officer-excise-exemption-california).

## Items

Type into **Add Item**. One box takes a scanned barcode, a SKU or part of a name, or a firearm serial number. Store stock is listed first, then distributor results.

Scanning a serial adds that exact gun at its tag price in one step.

A firearm from the list opens a card with **Serial (in stock)**, **Qty** and **Price**. Pick the serial and the price follows that gun. Quantity is one per serial. Click **Add to order**. The order cannot be created while a card is open: add the item or click **Cancel**.

A distributor result sits under **Distributor catalog**. Pick one, set **Qty** and **Price** (MAP when known, else MSRP), and click **Add to order**. The line reads "Choose a source in Plan fulfillment" until you do.

Gun parts are not firearms. An upper, a barrel or a conversion kit takes no serial and its quantity can change.

### The line table

Each line shows the serial or where the goods come from, the quantity, **Cost** (what it costs you, **—** when unknown), **Price** and **Subtotal**. Price can be changed on every line, quantity on non-firearm lines. The x button removes a line.

- **Taken from.** A line of loose stock from your shelf shows a dropdown of the [storage locations](../stock/find-and-move.md) that hold it. Pick the one you took it from. **Taken from: not said** is allowed; the units then wait on the Not placed list for someone to confirm.
- **Charge exactly**, under **Payment**. Type the total the customer pays, tax included, and press <kbd>Enter</kbd>. The line prices are worked back from it. Shipping stays as it is, so the total must be more than the shipping.
- **A price below the list price** asks for a manager when you click **Create Order**, as on the register. See [Sell accessories](../counter/sell-accessories.md). Distributor lines are not checked.

**Payment** shows the subtotal, a sales tax preview, **Shipping** and the **Total**. The real tax is worked out from the ship-to when the order is created. See [Sales tax follows the ship-to](ship-to-customer.md#sales-tax-follows-the-ship-to).

## Plan fulfillment: the splits

One order can be filled from your own stock and from distributors at once. Each source becomes a leg of the order.

Click **Plan fulfillment** under the lines. In the **Fulfillment plan** dialog, rows are your lines and columns are **Local stock** and every enabled distributor. The chosen source is outlined.

| Cell | Meaning |
|---|---|
| **_N_ in stock**, **From stock** | Your own stock covers the line. Units sold on other orders are not counted |
| **serial in hand** | The line already has a gun from your stock |
| **Use _N_, order _M_** | Some stock, not enough. Click to split the line |
| Cost, **_N_ available**, **Ship to store** | The distributor can send it to your store |
| **—** | The distributor does not carry it |
| **No answer** | The distributor could not be asked. Other columns still work |

1. Read the suggestion. The plan picks local stock when it covers the line, otherwise the cheapest distributor that can fill it. A line you planned before keeps its choice while it still works.
2. Click a different source to change a line.
3. Click **Apply plan**.

A line that fails is listed under **Plan partially applied**; choose again. After you change the quantity of a distributor line, run the plan again.

**Ship to store** has the distributor send the goods to you. A firearm is received into your bound book like any other and held for this order. Freight estimates and greyed buttons are explained on [Order from a distributor](../stock/distributor-orders.md#freight-on-the-fulfillment-plan).

An order with a distributor line always waits on [Pending Orders](pending-orders.md): **Fulfillment** lists its shipments instead of the two choices. Its distributor legs are placed there with **Place order**.

## Payment

<figure markdown>
![The Payment section with the totals beside the payment method](../screenshots/page-create-order-payment.webp){ .screenshot }
<figcaption>The totals and Charge exactly, beside the payment. On a store with the card terminal, Credit Card adds Charge via Terminal.</figcaption>
</figure>

| Control | Notes |
|---|---|
| **Payment Method** | Cash, Credit Card, Zelle, ACH, or Check/Money Order |
| **Amount** | The full total. Type less for a deposit |
| **Zelle Transaction Number**, **ACH Transaction Number**, **Check / money order number**, **Card Approval Code** | Required when the box shows |
| **Send payment link** | Emails the customer a page to pay by card. Needs a **Receipt Email** |

Less than the total is a deposit, and the balance due shows below. **Pay later** takes nothing now; collect it from Pending Orders.

A card on the terminal (**Charge via Terminal**, ticked by default) is charged after the order is created:

1. Click **Create Order**. The order books on account first.
2. **Waiting for terminal** opens. The customer dips or taps the card.
3. On approval the payment is recorded on the order. The **Order Created** dialog shows the authorization code.

If the card is declined or times out, the order still exists on account. Click **Retry card**, or collect later with **Record Payment** on [Pending Orders](pending-orders.md). An order paid on the terminal or by payment link ships from Pending Orders, never at once.

A card already run on the Virtual Terminal: untick **Charge via Terminal** and type the **Card Approval Code** from the receipt. More on cards in [Take payment](../counter/payments.md).

!!! warning "Never type a card number"
    The reference boxes are for an approval or confirmation code. A full card number is refused.

## Fulfillment

- **Dispose later** (the default) puts the order on [Pending Orders](pending-orders.md). The gun stays in stock and in the bound book until you ship it.
- **Dispose & ship now** books the transfer and takes the gun out of stock as the order is created.

**Order Note (staff)** is internal. It shows on Pending Orders and stays off the customer's printed invoice.

!!! danger "Dispose is a bound book entry"
    Disposing books the transfer in the bound book and sends it to FastBound. Do this only when the gun is really leaving. Undoing it means cancelling the whole order.

## What happens next

- The receipt is emailed to **Receipt Email** once the order is paid in full.
- The **Order Created** dialog links the **Sales Order** and **Sales Invoice** and says what was paid, what is still due, and where the order waits. **Print Invoice** prints it.
- With ShipStation, **Dispose & ship now** also sends the shipment there so you can buy the label. A missing agreement signature emails the signing link; the gun then waits on Pending Orders until it is signed (use **Resend link** there if the email failed).

## Save Draft and Drafts

**Save Draft** parks the half-built form. Drafts are shared shop-wide.

**Drafts** lists them with who touched each last and its total. **Load** restores one and **Delete** removes it. A draft reserves nothing: a gun that sold since is dropped from the form with the reason.

To change an order after it is created, see [Change or cancel an order](change-an-order.md).

## Troubleshooting

| You see | Fix |
|---|---|
| Required: Fulfillment plan | Click **Plan fulfillment**, then **Apply plan** |
| No source can fill 1 line. | Close the plan. Remove the line or lower its quantity |
| An individual's order must be paid in full before it ships. | Collect the balance, or pick **Dispose later** |
| The card was not charged. … still due. | The order exists. Click **Retry card**, or collect from Pending Orders |
| Some firearms are no longer available | A gun on the draft sold since. Pick a replacement |

More messages: [Troubleshooting](../help/troubleshooting.md).
