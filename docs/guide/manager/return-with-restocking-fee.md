# Return with a restocking fee

For managers, when a customer brings back part of a paid register sale and the store keeps a restocking fee. It works through one example, at the register and with an assistant.

## Before you start

- A card refund on a return needs **Sales Manager** or **System Manager**. Card refunds in general are on [Card voids and refunds](card-refunds.md).
- This page covers accessories and parts. A firearm return is refused at the register, because it has to reverse the bound book entry. Send it to the back office.
- Check the item before you take it back. If it cannot be sold again, tell your bookkeeper, because the return puts it back on the shelf count.
- Use your store's own fee and your state's tax rules. Ask your bookkeeper if your state treats a restocking fee differently.

## The example

A customer paid by card for two accessories on one ticket and returns the second one. The store keeps a 15% restocking fee.

| | Item | Sales tax (8.25%) | Total |
|---|---|---|---|
| Paid for the returned item | $275.00 | $22.69 | $297.69 |
| Store keeps (15%) | $41.25 | $3.41 | $44.66 |
| Refund to the card | $233.75 | $19.28 | $253.03 |

The register cannot add a separate fee line to a return. A return only carries items that were on the original sale. You take the fee off the returned item's rate instead: $275.00 × 0.85 = $233.75.

The register then works out the tax on $233.75 by itself. The tax on the fee stays with the store, along with the fee. Rounding can move the refund by a cent.

## Steps at the register

1. Click **Recent Orders** and open the original sale. Search by the receipt number or the customer.
2. Click **Return**. The cart fills with every item on the sale, as negative quantities.
3. Select the item the customer keeps and click **Remove**. Only the returned item stays in the cart.
4. Select the returned item, click **Rate** and type the rate less the fee. Here that is 233.75.
5. Check the cart total. It should match your refund, here −$253.03.
6. Click **Checkout**. Put the whole refund on **Credit Card**.
7. Click **Complete Order**. The register sends the refund to the original card first, and completes the return only when the refund is approved.
8. Print the receipt from the return and give it to the customer.

If your store asks for a manager on returns, the manager approves at **Checkout** with their PIN and a reason. See [Sell accessories](../counter/sell-accessories.md).

## Steps with an assistant

A connected assistant can do the same return. Send it the receipt number, or a photo of the receipt, and say what to do:

> Return the selector switch from receipt ACC-PSINV-2026-00123. Keep a 15% restocking fee and refund the rest to the original card.

1. The assistant reads the sale and tells you the refund, what the store keeps and which card gets the money.
2. Check the item, the amounts and the card against the receipt. Correct anything that is wrong.
3. Say yes. It makes the return, refunds the card and tells you the return's number and the processor's refund reference.

Tell it up front if the item cannot be sold again or if it is a firearm. For how to word requests and confirm changes, see [Working with an assistant](../ai/working-with.md).

## What happens next

- The customer's card shows the refund in a few business days. The return shows **Return** in **Recent Orders**.
- The returned item goes back on the shelf count when the register shift is closed.
- The fee and its tax stay in the day's sales and sales tax. Nothing else needs booking.

## Troubleshooting

| You see | Fix |
|---|---|
| `Returned Item … does not exist` | You added a fee line. Remove it and lower the returned item's rate instead |
| The refund is a cent off your math | Rounding. The register's total is the right one |
| The refund is locked or not confirmed | See [Unlock a stuck refund](card-refunds.md#unlock-a-stuck-refund-on-a-register-return) |
| The return is refused for a firearm | Firearm returns go to the back office |
