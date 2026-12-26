# RSR FDS after-sale SOP — denied 4473, refused transfer, returns

> RSR's API has no cancel/return call, and the cost invoice is never reversed
> automatically. Applies to firearms shipped through
> RSR's **FDS** lane, i.e. straight from RSR to the buyer's transfer dealer
> (a Distributor Order with Order Type **Dropship Firearm**).
> Accessory drop-ships follow the ordinary store return policy.
>
> Audience: store operations + whoever keeps the books. The decisions here are
> deliberately not automated.

## Why this is manual

Three facts force a human into the loop:

1. **RSR has no cancel or return API.** Once an order is `Placed`, the only way
   to stop or recall it is to phone/email RSR. The system will not pretend
   otherwise: when the sale is cancelled, a placed Distributor Order keeps its
   status and the alert recipients get an email. A counter Sales Invoice cannot
   be cancelled at all while its placed order is still open (any status but
   `Complete` or `Cancelled`). Once RSR confirms a cancellation, open the
   Distributor Order, choose **Actions › Cancel Order** and tick that the
   distributor has confirmed it.
2. **The gun was never in our bound book.** It shipped from RSR's inventory to
   the receiving dealer's, so there is no A&D acquisition and no disposition of
   ours to reverse. Our record is the sale (the Woo Online Order, or the Sales
   Invoice of a counter order) plus the Distributor Order, whose line holds
   RSR's serial under **Serials**.
3. **We may still owe RSR for it.** Whether the cost reverses depends entirely
   on whether RSR accepts the goods back and issues a credit. Reversing our
   Purchase Invoice on our own initiative would erase a debt that still exists.

## The four situations

### A. Buyer's 4473 is denied at the transfer dealer

The gun is at the receiving FFL and cannot be released to the buyer.

1. **Record it** on the Distributor Order: set **Hold / Cancel Reason** to
   `4473 denied at <dealer>`, and note the date and who you spoke to. The web
   store gets the order's status, never this text.
2. **Refund the customer** — the revenue side is safe to reverse because there
   is no disposition behind it. **Never** add a −1 firearm line; that corrupts
   Sales Report quantities.
   - **Web order, full refund:** refund it on WooCommerce. The POS marks the web
     order Cancelled and writes an Error Log entry. It does not reverse the
     Sales Invoice: cancel that, and the Payment Entry that collected it, by
     hand.
   - **Web order, keeping a restocking fee:** on WooCommerce, refund the smaller
     amount and leave the refunded quantity at 0. The POS cancels the invoice
     and books an amended one at the net amount. With a quantity entered, a
     smaller refund is held ("Web refund held for …") and the invoice is not
     changed.
   - **Counter order:** cancel the Sales Invoice, or cancel it and amend it to
     the net amount. The Distributor Order moves to the amended invoice. Then
     record the money you gave back.
3. **Decide the gun's fate with RSR** (below), then handle the cost side.

### B. RSR accepts the return and issues a credit

1. Get the **credit memo number and amount** from RSR. Note that RSR charges its
   own restocking fee, which is separate from the store's 15% policy — the
   credit is usually less than what we were billed.
2. Find the order's cost invoice: the Purchase Invoice whose **Distributor
   Order** field names it. The system leaves it as a Draft. Check it against
   RSR's invoice and submit it, because a return can only be made from a
   submitted invoice.
3. Book a **Purchase Return / Debit Note against the original Purchase
   Invoice** (**Create › Return / Debit Note**), for the amount RSR actually
   credited:

   ```
   Dr  Creditors - <abbr> [RSR's Supplier]       <credit amount>
       Cr  Cost of Goods Sold - <abbr>               <goods portion>
       Cr  Freight and Forwarding Charges - <abbr>   <freight portion, if credited>
   ```

   Any difference between what we were billed and what RSR credited stays in
   COGS — that difference is a real cost of the failed sale.
4. Record the credit number on the Distributor Order (**Hold / Cancel Reason**
   or a comment) so the month-end "refunded but not credited" review can close
   the line.

### C. RSR does NOT take it back

1. **Do not reverse the Purchase Invoice.** We bought the gun; the cost and the
   payable are both real. This is exactly the case that rule exists to protect.
2. Decide where the gun goes:
   - **Brought back to the shop** — it is now our inventory and must be
     **acquired into the bound book** from the receiving dealer (an ordinary FFL
     acquisition in Receive Goods, with the cost we actually paid). Receive Goods
     books that cost into inventory against Stock Received But Not Billed. It does
     not take it out of COGS, so tell the bookkeeper to move it; otherwise we have
     expensed a gun we are still holding.
   - **Sold by the receiving dealer / disposed of otherwise** — no acquisition;
     the cost stays in COGS and whatever we recover is recorded against it.

### C-bis. Short-ship (RSR shipped fewer than we ordered)

Common when fill-or-kill is off (web orders; counter orders have it on): RSR
ships M of N units. The order stays **Partially Shipped** while units RSR confirmed
have not left. When RSR will send nothing more, open it and choose **Actions ›
Nothing more coming**: it closes with what has shipped. The system **alerts
automatically** (email "Distributor order short-shipped"; while the order stays open
it comes again once a week, and at once when another line falls short). 14 days after
it was placed, the POS stops checking an open order and the weekly email is
"Distributor order open for more than 14 days" instead.

The cost Purchase Invoice and the Sales Report both use **Confirmed**, the quantity
RSR acknowledged when the order was placed. They are right when RSR acknowledged
M, or when you closed the order with **Nothing more coming**. When **Confirmed** is
higher than what shipped, the cost is too high.

The customer paid for N, though, so the refund for the N−M un-shipped units is a
**manual** step (v1 does not auto-refund):

1. Refund the customer for the short units, never with a −1 phantom line. On a web
   order, refund the amount on WooCommerce with the refunded quantity at 0 (as in
   A); once the sale is invoiced, the POS holds a refund for part of a line's quantity.
2. Compare **Confirmed** with **Invoiced Qty** on the Distributor Order's lines.
   If Confirmed is higher, lower the quantity on the draft cost invoice to what RSR
   shipped before it is submitted. The Sales Report cannot be corrected this way.

### D. Buyer simply never collects

Chase it as a normal abandoned transfer with the receiving dealer, then follow
B or C depending on what RSR agrees to. The refund decision is store policy
("all sales final" / 15%), not an accounting rule.

## Month-end review (goes with the accountant's month-end close)

Two lists, both short. The system has no report for them; work from the Purchase
Invoices that name a Distributor Order.

1. **Refunded but not credited** — orders with a cancelled/amended Sales Invoice
   whose Purchase Invoice has no matching return. Each line is either "RSR credit
   still pending" (fine, note the date) or "RSR refused" (fine, it stays in
   COGS). A line with no explanation is the one to chase.
2. **Guns that came back to the shop** — confirm each has a bound-book
   acquisition and that its cost was moved out of COGS into inventory.

## What the system does and does not do

| | Automatic | Manual |
|---|---|---|
| Alert when a cancelled Woo order has a live distributor order | ✅ | |
| Withdraw a not-yet-placed distributor order | ✅ | |
| Cancel a placed order at RSR | | ☎️ no API |
| Reverse the revenue (Sales Invoice) | semi — existing refund path | approval |
| Reverse the cost (Purchase Invoice) | **never** | ✅ after a real credit |
| Bound-book entries for an FDS gun | none exist — nothing to reverse | |
