# Pending Orders

For counter staff, several times a day, to see every order that still owes something: a gun to book out, money to collect, goods to order or receive, or a parcel to ship.

Open it from **Orders** under **Sales** in the sidebar. The page is titled **Pending Order**.

<figure markdown>
![The Pending Order queue](../screenshots/page-pending-order.webp){ .screenshot }
<figcaption>Filter and search on top, then the orders grouped by what has to happen next. The filled button at the top of a card is the next step.</figcaption>
</figure>

## Before you start

- You need one of these roles: Sales User, Sales Manager, Stock Manager, or System Manager.
- **Refresh** at the top right reloads the queue. The page also reloads when you come back to it and after every action.
- When a list does not load, the top of the page names it, for example "Could not load: web orders." Its orders are missing below until you click **Refresh**.
- New web and GunBroker orders, and distributor parcels shipped to the store, also ring the notifications bell.

## Kinds of row

| Row | Comes from | How to tell |
|---|---|---|
| Counter order | [Create Order](build-an-order.md) | The invoice number |
| Web order | A paid WooCommerce order | "Web order #…" |
| GunBroker order | A sale won on GunBroker | "GunBroker #…" |
| Pre-order | A **Pre-order** line on Create Order | The order number, then "Pre-order" |

What a card can do depends on which kind it is. See [Web orders](web-orders.md) and [GunBroker orders](gunbroker-orders.md) for those two.

A pre-order's money is taken and paid back at the register. One taken from a tax-exempt buyer is handed over without tax, even if the exemption has ended since, and nothing else can go on that ticket.

A row leaves the queue once nothing is left to book out, collect or ship, and no distributor leg is still open.

## Find a row

1. Pick a filter above the list: **All** (the default), **Counter**, **Web** or **GunBroker**.
2. Type in the search box ("Customer, order, serial…"). It matches the customer, the order number, the serials and the distributor's reference.

Each card shows the order date and how many days it has waited. At the limit in **Pending Order overdue after (days)** on [FFL Settings](../admin/ffl-settings.md) (7 unless changed) the count turns red, except on a pre-order. Once a day an email to the **Alert Recipients** there lists the counter orders that are blocked or overdue.

## The sections

Rows are grouped by the next thing somebody has to do, oldest first. The number beside each heading is how many rows it holds.

| Section | What is in it |
|---|---|
| **Needs attention** | Something blocks the row. The reason is on the card. |
| **To place with distributor** | A distributor order you can place now. |
| **Awaiting arrival** | Goods on their way, or a web order still waiting for its serial. |
| **Ready to ship** | Everything is in hand and paid where it must be. |
| **Ready for pickup** | The customer collects here, and the goods are in hand. |
| **Shipped, not disposed** | Sent to ShipStation or marked shipped, and a gun still has to be booked out of the bound book. |

Why a row is in **Needs attention**:

| Reason on the card | What to do |
|---|---|
| Record payment before shipping. | An individual's order still owes money. Use **Record Payment**. |
| Awaiting payment | Bank the GunBroker payment, then use **Record Payment**. |
| Shipped on account. Record payment | The goods left and the order still owes money. Collect it. |
| Verify the FFL first. | The license on file has lapsed. See [Verify an FFL](../compliance/ffl-verification.md). |
| Add the receiving FFL on the WooCommerce order | Add the dealer there. It comes back by itself. |
| A line about a serial, in red | Do what it says. See [Web orders](web-orders.md#the-serial-is-refused). |
| _Distributor_ cancelled, sent too few of, is holding or did not take the order, in red | See [Fix a distributor leg in trouble](ship-or-hand-over.md#fix-a-distributor-leg-in-trouble). |

A web order that was refunded or changed on WooCommerce says so under **Note**. See [Refunds and changes](web-orders.md#refunds-and-changes-on-woocommerce).

## Read a card

The customer name comes first, with a badge only when something needs action:

| Badge | Meaning |
|---|---|
| **No FFL yet** | No receiving dealer is on the order. |
| **FFL expired / unverified** | The license lapsed or was never verified. Dispose is blocked. |
| **Unpaid** / **Partly paid** | The order still owes money. |
| **Banned customer** | The buyer is marked Banned. A manager decides whether to ship, or cancel and refund. |

Under the name, one line says why the order waits. The facts follow: a link to the order, where the goods go, the date and the days waited, what is owed, and **Disposed** or **ShipStation #…** once that step is done.

**FFL not checked** beside the dealer of a web or GunBroker order means the POS has no ATF record of that license yet. It looks the license up when the order arrives or its FFL changes, and tries again daily. A dealer already on file is checked again when the last check is older than **Reuse Results For** on [FFL Settings](../admin/ffl-settings.md), a day by default. **Dispose** checks it too. A C&R license stays **FFL not checked** until you fill in the C&R form.

**Serial** lists the guns still to book out. When all are out, it lists the guns the order held. **Note** is the staff note typed on Create Order.

An order with distributor orders lists each one with its status and the reference to quote on the phone. An order to the store reads **arrived** or **partly arrived** once it is received. "From our stock" says what is still owed from your own shelf.

### Agreements

A counter order whose gun needs a signed agreement lists each one (with the gun's serial, when signed per gun) as **signed**, **sent, link open until** a date, **link expired**, **signature expired**, or **not signed**. The card updates by itself when the customer signs.

To send the link again:

1. Click **Resend link**.
2. Check the **Email**, and change it if needed.
3. Click **Send**. The old link stops working.

One link covers every unsigned gun on the order, unless the agreement has **One copy per gun** ticked. Booking a gun out before the customer signs is covered under [Book the guns out](ship-or-hand-over.md#book-the-guns-out-dispose).

## Which button do I need

Each card shows only the buttons that row is allowed. The filled button at the top is the next step. When a button is greyed out, the line under the customer's name says why.

| Button | Use it to |
|---|---|
| **Dispose** | [Book the guns out of the bound book](ship-or-hand-over.md#book-the-guns-out-dispose) |
| **Ship** | [Send the parcel to ShipStation for a label](ship-or-hand-over.md#ship-with-shipstation) |
| **Mark Shipped (no ShipStation)** / **Mark Picked Up** | [Close the shipping without ShipStation](ship-or-hand-over.md#mark-an-order-shipped-without-shipstation) |
| **Record Payment** | [Collect money on a counter order](ship-or-hand-over.md#collect-a-payment-record-payment) |
| **Record Payment** (GunBroker) | [Record a GunBroker payment](ship-or-hand-over.md#record-a-gunbroker-payment) |
| **Pickup** / **Open counter order** | [Hand a gun over at the counter](ship-or-hand-over.md#hand-a-gun-over-at-the-counter-pickup) |
| **Place order** | [Send the distributor orders](ship-or-hand-over.md#place-the-distributor-order) |
| **Fulfill from local stock** | [Serve a line from the shelf](ship-or-hand-over.md#serve-a-line-from-the-shelf) |
| **Re-source** / **Cancel line** | [Fix a distributor leg in trouble](ship-or-hand-over.md#fix-a-distributor-leg-in-trouble) |
| **Create Invoice** / **Enter tracking** (GunBroker) | [Finish a GunBroker order](gunbroker-orders.md#work-the-order) |
| **Edit** / **Cancel Order** | [Change or cancel an order](change-an-order.md) |

## Troubleshooting

| You see | Fix |
|---|---|
| Awaiting serial from WooCommerce. | Enter the gun's serial on the WooCommerce Edit Order screen. |
| Assign a gun to every unit first. | Click **Confirm** on the suggested gun, scan another one, or choose it in **Pick another gun…**. |
| … is not paid in full. Record the payment before shipping. | Use **Record Payment**, then ship. |
| Some distributor orders were not placed | Read each reason, fix it, and place again. |
| A row you expected is missing | It may be finished. A row leaves once nothing is left to book out, collect or ship. Search **All**. |

More messages are on [Ship or hand over an order](ship-or-hand-over.md#troubleshooting) and [Change or cancel an order](change-an-order.md).
