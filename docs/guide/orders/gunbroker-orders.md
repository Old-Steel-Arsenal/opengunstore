# GunBroker orders

For counter and operations staff, when a gun or accessory sold on GunBroker has to be paid, booked out and shipped. Listing on GunBroker is on [List a gun online](../stock/list-online.md).

## How a GunBroker order arrives

Every fifteen minutes the POS reads new and changed orders from GunBroker and makes a **GunBroker Order** for each new one. The notifications bell rings: "New GunBroker order #…" with the buyer and the total. An order more than a week old, such as one read back later, does not ring.

The order appears on [Pending Orders](pending-orders.md) as "GunBroker #…". Open the record itself from **GunBroker orders** under **Online** in the sidebar.

Almost every field on the record is copied from GunBroker and read-only. **Status** is the store's own state: Pending Fulfillment, Transferred (the bound book exit is booked) or Cancelled.

The buyer is matched to an existing customer by GunBroker account, then by email. A customer flagged as an FFL dealer is reused only when this GunBroker account is saved on it. See [Customers](../counter/customers.md).

## Work the order

1. **Wait for payment.** The buyer sends a certified check or money order, or pays the store by card, Zelle or ACH. GunBroker's own card checkout is off unless a gateway is connected.
2. **Bank it and wait for the funds to clear.** Do not ship on receipt of a check. Forged certified checks are the common fraud against GunBroker sellers.
3. Click **Record Payment** and record the payment. See [Record a GunBroker payment](ship-or-hand-over.md#record-a-gunbroker-payment).
4. **Wait for the receiving dealer's license.** Until it arrives the card shows **No FFL yet**. The system checks it with eZ Check.
5. **Name the gun when the card asks.** When a listing covers several identical guns, click **Confirm** on the suggested gun, scan another, or choose it in **Pick another gun…**. If the buyer was refunded for a unit you cannot fill, click **Refunded on GunBroker**.
6. Click **Ship** to send the order to ShipStation, and buy the label there. This works before or after Dispose. A Type 03 collector order must be disposed first.
7. Click **Dispose** on the day you pack the gun. See [Book the guns out](ship-or-hand-over.md#book-the-guns-out-dispose). A collector buyer gets the [C&R block](web-orders.md#a-collector-cr-type-03-buyer).
8. **If the invoice did not post**, click **Create Invoice** on the card. **Ship** comes back once it posts.

What happens at Dispose:

- The invoice is raised, the gun is in the bound book as a transfer, and the record goes to [FastBound](../admin/fastbound.md).
- The goods leave stock.
- Tracking goes back to GunBroker once the gun is disposed and the label is bought. For a label bought on a shipment you built in ShipStation by hand, click **Enter tracking** on the card and type its number.

GunBroker's own payment flag is a click on their website. It is recorded, but it does not open Dispose. **Record Payment** records what reached the bank.

GunBroker cards have no **Edit** and no **Cancel Order**, because a GunBroker sale cannot be undone from the seller's side. Cancellations and refunds start on GunBroker. See [Returns and cancellations](#returns-and-cancellations).

If the receiving dealer changes, a Stock Manager or System Manager corrects **FFL Number** on the record before Dispose. A shipment already in ShipStation is voided, so click **Ship** again. If its label is already bought, void the label in ShipStation first.

## The buyer picks up at this store

A local buyer can name your own license as the receiving dealer. The card then says "In-store pickup" and has **Pickup** instead of **Dispose** and **Ship**.

1. Record the payment as usual. **Pickup** stays gray until you do.
2. When the buyer comes in, click **Pickup**. A counter ticket opens with the gun on it at $0, because the buyer paid on GunBroker. Do not collect anything.
3. Run the 4473 on that ticket and click **Complete Order**. See [Form 4473](../compliance/4473.md).

Completing the ticket takes the gun out of stock and the bound book, posts the GunBroker invoice with that day's date, and marks the order shipped on GunBroker. Ammunition or parts on the same order leave stock with it. If the invoice did not post, the card stays with **Create Invoice**.

If the background check is denied, delete the ticket. Nothing was booked. The gun stays held for the order until GunBroker cancels it.

If GunBroker cancels the order after the 4473 is done but before **Complete Order**, the ticket no longer saves. A manager runs [Redo 4473](../compliance/4473.md#redo-4473), then you delete the ticket and the gun is free to sell.

The gun on the order cannot be changed once its 4473 is done. Redo the 4473 first.

Nothing else can go on this ticket. Ring anything the buyer adds as a separate sale.

## Antiques and accessories

An order made entirely of pre-1899 antiques, with no dealer license on it, skips the wait for a license. It ships to the buyer's own address, and Dispose takes the gun out of stock without writing the bound book or FastBound. Mix an antique with a regulated gun, or let the buyer give a license number, and the whole order ships to the receiving FFL.

An ammunition or accessory order has no serials, and Dispose takes the goods out of stock without touching the bound book. Unless the order also has a gun or a license number, it ships to the buyer, and the dialog's **Ships to** line reads "the buyer directly". It still asks where the goods came from.

## A gun sold on GunBroker is scanned at the counter

Before a counter sale of a gun listed on GunBroker goes through, the POS asks GunBroker whether it already has a buyer. Create Order also asks when you scan the gun, and warns you.

- **GunBroker says it is sold.** The counter cannot sell it. The GunBroker buyer paid first. Explain that the gun sold online and offer something else.
- **GunBroker does not answer in time.** The sale goes through with a warning. Check GunBroker before you hand the gun over. If a real double sale results, treat it as a refund case with your accountant.

Between two fifteen-minute reads, a gun can be sold on GunBroker and still look available on the shelf. That gap is what this counter check covers.

## Returns and cancellations

Start on GunBroker every time and let the POS follow what happens there. The POS has no button that refunds a GunBroker order. GunBroker collects and files the sales tax on these orders, so only their process moves the state filing with the refund.

When the POS sees a cancellation, refund or return on GunBroker, it raises an alert and changes no accounts.

- **The gun has not shipped.** Do not ship it. The gun goes back on the shelf and its shipment is voided by itself. When the alert says the shipment is still open, void it and its label in ShipStation.
- **Money was already banked.** The bookkeeper makes the correction (see [Month-end close](../admin/month-end.md)). Then fill in **Refund Handled At** on the GunBroker Order, or the order keeps appearing in the morning alert.
- **The gun left, shipped or picked up here, and comes back whole.** It must be acquired back into the bound book. Until then the book says somebody else has it, which is a federal recordkeeping problem. See [Receive goods](../stock/receive-goods.md), or [A carrier brings a shipment back](../compliance/bound-book.md#a-carrier-brings-a-shipment-back) when the dealer never took it in.

## Daily alerts

A daily audit emails one message per kind of problem. The last two rows come from an hourly listing check.

| Alert | What to do |
|---|---|
| Whose auction ended without a sale | Operations: click **Send to GunBroker** on the serial to list it again. |
| Shipped with no invoice | Operations: **Create Invoice** on the card. |
| Paid and not shipped | Operations: waiting for an FFL, or forgotten. |
| Returned, refunded or cancelled but still booked as revenue | Operations and accounting: see [Returns and cancellations](#returns-and-cancellations). |
| Charged back | Accounting: a payment was reversed. |
| Invoiced with no seller fee booked, invoiced and still unpaid, or cancelled with the seller fee still booked | Accounting: each line says what to do. |
| Failing to sync | The administrator: it will not sync again on its own. |
| A listing ended outside the POS | Operations: confirm why. |
| Duplicate listings for the same gun | End the extra one at once. It is a double-sale risk. |

## Do not do these

- Do not change a price on the GunBroker site. The next update from the POS overwrites it.
- Do not create a listing by hand on the GunBroker site. The POS will not recognize it, stock will not match, and it can still be bought.
- Do not press End again because GunBroker's in-progress list still shows a finished listing. That list catches up slowly. Judge by the single item's own status and wait a few minutes.
- Do not relist because the item number changed. GunBroker gives a listing a new number every thirty days when it renews it, and the POS adopts the new number by itself.

## Troubleshooting

| You see | Fix |
|---|---|
| Verify the FFL first. | The dealer's license on file has lapsed. See [Verify an FFL](../compliance/ffl-verification.md). |
| Clear the serial problem, then dispose. | Settle what the red line says, then click **Dispose**. The gun is looked up again. |
| Awaiting payment | Bank the payment, then **Record Payment**. |
| "names this store as the receiving dealer" | The buyer picks up here: click **Pickup**. |
| Disposed, but the invoice did not post. | Click **Create Invoice** on the card. See [Troubleshooting](../help/troubleshooting.md). |
| The order keeps appearing in the morning alert | Fill in **Refund Handled At** once the refund is settled. |
