# Deposits and special orders

For counter staff, when a customer orders something the store does not have, pays a deposit or nothing now, and collects it at the counter when it comes in.

The register has no button for an order the store has to source. You take it on **Create Order** as a pickup order, with a distributor line sent to the store.

## Before you start

- The customer must be an individual. A **Business (FFL)** order cannot include a distributor line.
- A gun already on your shelf cannot go on a pickup order. The customer takes it home today, so ring it on the register. See [Sell a gun](../counter/sell-a-gun.md).
- A gun ordered from a distributor to the store is allowed. No destination FFL is asked for. The Form 4473 runs at the register when the gun is handed over.
- An antique firearm needs no 4473, so it can be picked up from stock.

## Take the order

1. Open **Create order** under **Sales** in the sidebar.
2. Click **Individual** and pick the **Customer**.
3. Under **Ship to**, tick **Pickup in store**. The address boxes go away, and no shipping is charged.
4. Type the item into **Add Item** and pick it from the distributor results.
5. Click **Plan fulfillment**.
6. Choose **Ship to store** for the line, then click **Apply plan**.
7. Under **Payment**, type the deposit in **Amount**. The page shows the deposit and what is still due. For no money now, tick **Pay later**.
8. Click **Create Order**.

Adding a gun from your shelf turns **Pickup in store** off and says so.

## Place the distributor order

The order waits on [Pending Orders](pending-orders.md). Place its distributor leg there with **Place order**. A ship-to-store leg may be placed on a deposit, or before anything is paid, because the goods come to your own shelf.

Each leg is a draft distributor order until then. **Place order** confirms it and sends it to the distributor. See [Order from a distributor](../stock/distributor-orders.md).

## When the goods arrive

Receive them as usual. See [Receive a distributor delivery](../stock/receive-distributor.md).

- **A firearm.** Its serial is held for this order, and a $0 pickup ticket opens on the register if a shift is open. Otherwise click **Pickup** on Pending Orders. Run the 4473 on that ticket and collect the balance at hand-over, or earlier with **Record Payment**. See [Hand over a gun on a pickup ticket](../counter/sell-a-gun.md#hand-over-a-gun-on-a-pickup-ticket).
- **Anything else.** The order moves to **Ready for pickup**. Collect the balance with **Record Payment**, hand the goods over, then click **Mark Picked Up**.

The customer always pays the balance before taking the goods. The steps on the queue are on [Ship or hand over an order](ship-or-hand-over.md).

## Pay later

**Pay later** books the order on account with nothing collected. Collect with **Record Payment** on Pending Orders, or at the register when a pickup order's gun is handed over.

## What happens next

- The receipt is emailed to **Receipt Email** once the order is paid in full. A deposit sends none, so use **Print Invoice** if the customer wants paper.
- The order shows on Pending Orders until the goods are collected.
- The bell rings when the distributor ships, with the customer's name.

## Troubleshooting

| You see | Fix |
|---|---|
| Not a Counter Pickup | A shelf gun or a destination FFL is on the order. Ring the gun on the register, or clear **Pickup in store** or the FFL |
| … can't order … to the store: … Open the fulfillment plan again. | The distributor was switched off after you planned. Click **Plan fulfillment** and choose again |
| Distributors ship for individual customers only. | Switch to **Individual**, or sell from stock |
