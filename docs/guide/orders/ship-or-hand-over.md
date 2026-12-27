# Ship or hand over an order

For counter staff, when an order on [Pending Orders](pending-orders.md) is ready to move: collect the money, book the guns out, ship the parcel, or hand the goods over at the counter.

Every button below is on the order's card on the **Pending Order** page. When a button is greyed out, the line under the customer's name says why.

## Collect a payment (Record Payment)

For a counter order sold on account, or one that still owes a balance. Web orders are paid before they reach the queue. GunBroker orders have their own [Record Payment](#record-a-gunbroker-payment).

1. Click **Record Payment** on the card.
2. Pick the **Payment Method**: Cash, Credit Card, Zelle, ACH, or Check/Money Order.
3. When **Transaction Number / Approval Code** shows, enter the Zelle or ACH confirmation, the check number, or a card's approval code. Never the card number.
4. Check the **Amount**. It starts at the outstanding balance.
5. Set **Payment received on** to the day the money arrived, even if that was an earlier day.
6. Save the payment.

On a store with the card terminal, **Credit Card** runs the terminal for the amount and says whether the order is fully paid or how much is still outstanding. A declined or cancelled card records nothing. See [Take payment](../counter/payments.md).

If the card was already run on the Virtual Terminal or a standalone terminal, tick **Already charged on Virtual Terminal** and enter the approval code instead.

## Record a GunBroker payment

Recording the money is what opens **Dispose**. GunBroker's own "payment received" flag on their website does not.

1. Click **Record Payment** on the card.
2. Pick the **Payment Method**: Credit Card, Zelle, ACH or Check/Money Order. GunBroker orders are not paid in cash.
3. Enter the check or money-order number, the Zelle or ACH confirmation, or the card approval code.
4. Check the **Amount**.
5. Set **Payment received on** to the day the money went into the bank, not the day the envelope arrived.

A manager can tick **Key in card number (no terminal)** to type the buyer's card on the card processor's payment page. Otherwise take the card on the Virtual Terminal and enter its approval code.

## Book the guns out (Dispose)

**Dispose** writes the gun's exit into the bound book. Do it on the day the gun is packed and leaves.

1. Click **Dispose** on the card.
2. Read the dialog: the customer, the receiving dealer with its license expiry, and every serial or item about to be booked.
3. Compare each serial in the dialog with the gun in your hand.
4. On a web or GunBroker order with ammunition, optics or parts, answer **Where did these come from?** with the storage location of each line. Leave it blank if you are not sure.
5. If the dialog says a web order was refunded, check on WooCommerce that every gun listed still ships.
6. Tick **I've verified the FFL and the serial numbers**.
7. Click **Dispose**.

!!! danger "This writes the bound book"
    Dispose is the entry in your bound book and it goes to FastBound. Never tick the box without the guns in your hand.

A blank location goes on the Not placed list to confirm later. See [Find and move stock](../stock/find-and-move.md). Counter orders do not ask, because the location was picked on Create Order.

What happens next:

- Each gun is in the bound book as a transfer to the receiving dealer, and leaves stock.
- The record goes to [FastBound](../admin/fastbound.md).
- The card shows **Disposed** and moves to its next step, or leaves the page.

A counter order with no receiving license never gets Dispose: there is no transfer to record. When Dispose cannot run yet, the line under the customer's name says why. [Pending Orders](pending-orders.md#the-sections) says what to do about each.

A collector buyer (C&R, Type 03) on a web or GunBroker order gets an extra block in the dialog. See [Web orders](web-orders.md#a-collector-cr-type-03-buyer).

### The customer has not signed

When an agreement on the order is unsigned, Dispose opens with a red warning. Booking out anyway is recorded on the order under your name.

1. Type a **Reason (optional)**.
2. Check the serials and tick the box as usual.
3. Click **Dispose without signature**.

Once the customer signs, Dispose works as usual.

## Ship with ShipStation

**Ship** sends the order to ShipStation, where you pick the carrier and buy the label. It does not touch the bound book.

1. Click **Ship** on the card.
2. Check the preview: recipient, the c/o line for the receiving dealer, the address, and the items with their serials.
3. Click **Push to ShipStation**.
4. Buy the label in ShipStation.

Ship is greyed out for an expired FFL, for an unpaid individual's order, and while a serial is missing or goods ordered to the store have not arrived. A counter pickup gets no Ship. On a GunBroker row, Ship opens after **Record Payment**, before or after Dispose. Web orders never get Ship: the ShipStation plugin on WooCommerce buys their label.

## Mark an order shipped without ShipStation

For a label bought elsewhere, ShipStation switched off, or a license that expired after Dispose. On a counter pickup the same button reads **Mark Picked Up**, for goods handed across the counter. Counter rows only.

1. Collect any balance first. An individual's order must be paid in full.
2. Click **Mark Shipped (no ShipStation)** or **Mark Picked Up**. When the card has a usable **Ship**, the button is inside Ship's window.
3. Confirm.

The order is stamped shipped, any accessories on it leave stock, and the row clears.

Marked before the guns are booked out, it closes the shipping only. The bound book is not touched, and the row stays with its **Dispose** button. A pickup that still has a gun to hand over is refused: the gun leaves on its pickup ticket.

## Hand a gun over at the counter (Pickup)

For an order the buyer collects here with a gun on it: a web or GunBroker order placed to your own license, or a counter order built with **Pickup in store**. These cannot be disposed, because a transfer to yourself would record an exit that never happened.

1. Click **Pickup** on the card. A draft register ticket opens for the gun.
2. Run the [Form 4473](../compliance/4473.md) on that ticket.
3. Collect any balance and complete the sale at the register.

The button then reads **Open counter order** and returns you to the same draft. A counter pickup's ticket usually opens by itself when the gun is received during an open register shift. See [Hand over a gun on a pickup ticket](../counter/sell-a-gun.md#hand-over-a-gun-on-a-pickup-ticket).

While the ticket cannot open yet, Pickup stays greyed with the reason, for example "The goods ordered to the store have not arrived yet." A web or GunBroker order with no regulated gun finishes on the spot.

## Place the distributor order

For an order with a distributor order not placed yet, or one the distributor did not take.

1. Click **Place order** on the card.
2. Read the confirmation. It names each distributor order, and what the customer still owes at pickup.
3. Confirm.

A distributor order to the store can be placed on a deposit or before anything is paid; the gun is not handed over until the order is settled. A placed order cannot be cancelled from here.

What could not be sent is listed under **Some distributor orders were not placed** with its reason. When it says the distributor may already have the order, call them first.

## Serve a line from the shelf

A ship-to-store line still on its way can be served from stock. **Fulfill from local stock (_n_)** shows only when something in stock, not sold on another order, could serve it. Click it and confirm. For a gun, pick the **Serial** and click **Hold this serial**. The distributor order stays placed, and its parcel becomes store stock when it lands.

## Fix a distributor leg in trouble

A line the distributor cancelled, sent short, held too long or did not take shows in red under **Needs attention**. The order does not ship until you settle it:

- **Re-source** makes a draft order at another distributor. Place it with **Place order**.
- **Cancel line** takes the line off the order through Edit.
- **Fulfill from local stock** serves it from the shelf.

If part of the line had already shipped, receive that parcel first. **Re-source** then orders the rest.

None of these reaches the distributor. **Re-source** and **Cancel line** show the order number and reference to quote when you phone them. Once the distributor confirms, cancel the distributor order on its own form. See [Order from a distributor](../stock/distributor-orders.md).

## Troubleshooting

| You see | Fix |
|---|---|
| … is marked shipped, but … not in the bound book yet | You marked it shipped first. Dispose the guns. |
| … still has a firearm to hand over. Complete its pickup ticket (4473) first. | Hand the gun over on its pickup ticket. |
| … still owes …. Collect the balance on the order before handing over the gun. | Collect it in the ticket's **Balance due** box, or with **Record Payment**. |
| No other distributor ships to the store. | Cancel the line, or wait for the distributor to restock. |
| Terminal not configured | Take the card on the Virtual Terminal, tick **Already charged on Virtual Terminal**, enter the code. |
