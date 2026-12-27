# Fix a mistake

For stock managers, when stock went in wrong: a mistyped serial, a wrong cost, a gun filed under the wrong model.

## Before you start

- Most of these tools need **Stock Manager** or **System Manager**. Without it the screen shows "Not permitted" and asks you to contact your manager. Ask a manager.
- Almost every tool works on an **in-stock** gun only. A sold or transferred gun left the books under the details it had then, and fixing it is a job for the bookkeeper, not a button.
- Read what each tool leaves alone. Several do not touch FastBound or the accounts.

## Pick the right tool

| The problem | The tool and where it is |
|---|---|
| The serial number is mistyped | **Correct Serial**, on the gun's serial record or the item's **Serial Numbers** tab |
| A gun's cost is wrong | **Correct Cost**, on the item, the serial record or the Firearms In Stock report |
| One ammo or accessory count is wrong | **Adjust Quantity**, on the item |
| Many shelf counts are wrong | [Count the shop](inventory-count.md) |
| Found stock that was never booked in | **Add Stock**, on the item |
| The gun is filed under the wrong model | **Reassign Item**, on the serial record |
| The POS and the bound book disagree | **Sync with FastBound**, on the serial record |
| A test item has to disappear | **Force Delete**, on the item (System Manager) |
| A seller payment or cash entry was wrong | **Undo** on the [Cash drawer](../counter/cash-drawer.md) page |

Open a gun's serial record from the sidebar: **Inventory**, then **Serial numbers**. Open an item from **Inventory**, then **Items**. On both records the tools are in the **Actions** menu.

## Correct Serial

Use it when the serial on the receiver does not match the system, usually a typo at receiving. The gun must be in stock and unsold. On the item's **Serial Numbers** tab it is the **Correct** button on each in-stock row.

1. Under **Actions**, click **Correct Serial**. The title of the dialog shows the current serial.
2. Type the **New serial number**.
3. Type a **Reason**. It is required and goes to the A&D audit trail and FastBound.
4. Click **Correct Serial**.

What changes:

- The gun keeps everything (stock, price, photos, cost, FastBound link) under its new serial. Its acquisition records point to the new serial, with an audit line naming both serials, the reason, who and when.
- FastBound's copy is corrected in the same step. If FastBound refuses, nothing changes.
- A per-gun web listing is republished. A GunBroker listing cannot be corrected, so it is ended and someone lists the gun again.

!!! warning "Federal recordkeeping"
    A corrected serial must be corrected in the bound book too. With FastBound switched off, the fix still goes through here, and a comment on the gun says that its bound book item "still has the old serial." Fix it in FastBound by hand before you switch the integration back on.

The tool never merges two guns. If another gun already has the new serial, first make sure the same gun was not entered twice. Both guns are kept, and this one gets a labeled record name, such as `12345 (FB 1074)`.

## Correct Cost

Use it when an in-stock gun the store owns has the wrong cost. The classic case is a gun received at $0 before the dealer invoice arrived, so its sale would show almost 100% margin. On the Firearms In Stock report it is the small `$` link in the serial cell.

1. Under **Actions**, click **Correct Cost**.
2. Confirm the **Serial Number** and read the current cost under it.
3. Enter the **New Cost**. It must be above 0.
4. Enter a **Reason**, for example "Found dealer invoice, true cost $900".
5. Tick **The amount actually paid to the seller was different** only if the seller really was paid a different amount. The box shows only when the seller was paid through the cash drawer.
6. Click **Correct Cost**.

What changes:

- The gun's cost changes from today. The Sales Report uses the new cost when the gun sells. A comment on the gun records old cost, new cost, reason and your name.
- No money moves, unless you ticked the seller box. Then the difference is booked against the cash drawer or bank the seller was paid from. A **Cash drawer** note says why if it could not be.
- The bound book is not touched. Cost is not an ATF field.

If the gun had almost no recorded cost, a **Bookkeeping note** follows. Pass it to your bookkeeper. See [For the bookkeeper](../admin/bookkeeper.md).

Correct Cost refuses a sold gun, a consigned gun, a customer's gun, a non-firearm and a closed accounting period.

## Adjust Quantity

Use it on one non-serialized item when the shelf disagrees: a write-off, stock found in the back room. It never appears on a firearm.

1. Under **Actions**, click **Adjust Quantity**.
2. Check the **Warehouse** first. **Set Quantity To** starts at that warehouse's count.
3. Change **Set Quantity To** to the number on the shelf now, not the difference.
4. Enter a **Reason**, such as "Found in back room" or "Damaged, written off".
5. Click **Update Quantity**.

The item is set to that quantity, with your reason on record. Units already on the shelf keep their cost, and added units take the same cost (or the item's cost when the warehouse held none). Nothing touches the bound book.

## Add Stock

Use it for non-serialized units that come in without a purchase: opening stock, found stock, an earlier undercount.

1. Under **Actions**, click **Add Stock**.
2. Enter the **Quantity** to add.
3. Confirm the **Warehouse**.
4. Enter the **Unit Cost** if you know it. It starts at the last purchase rate, then the distributor's dealer price. Left blank, the cost already on file is used. With no cost on file, you are asked to enter one.
5. Add **Remarks** if the reason is worth keeping.
6. Click **Add to Stock**.

A firearm has no **Add Stock**. A gun always goes through [Receive Goods](receive-goods.md), so it gets its own serial record and acquisition.

A service, such as a fee or labor, has no stock to add. Untick **Maintain Stock** on the item instead.

## Reassign Item

Use it when a gun is filed under the wrong model, for example a used gun that belongs in a shared model pool, or the wrong SKU picked at receiving.

1. Under **Actions**, click **Reassign Item**.
2. Pick the **Target Item**. Only firearm items are offered.
3. Click **Reassign**.

The gun moves to the new item with the same serial, cost, price, photos and details. Its acquisition records follow it. FastBound is not changed, because the bound book records the gun, not the SKU. Its own web store and GunBroker listings are taken down so the gun cannot sell twice.

Reassign refuses a sold or transferred gun, a non-firearm target, and moving a bound-book gun onto an antique item. It also refuses a gun that is sold, has bids or was only now sent to GunBroker.

## Sync with FastBound

Use it when **Check FastBound differences** on the Firearms In Stock report (see [Daily checks](../compliance/daily-checks.md)) says a gun differs from the bound book.

1. On the serial record, under **Actions**, click **Sync with FastBound**.
2. If the details match, you see "Already in sync with FastBound."
3. Otherwise the **Reconcile with FastBound** dialog lists each field that differs, with both values. Choose **Use FastBound** or **Use POS** for each, then click **Apply**.

A record that should not be in the bound book at all is a manager task. See [FastBound](../admin/fastbound.md).

## Force Delete

System Manager only. It is under **Actions** on the item, and on the item list for several at once. It is a cleanup tool for items created by mistake.

1. Click **Force Delete**. The **Force Delete Items** dialog lists what would be cancelled, deleted and removed.
2. Read the list. Deleted stock, serial number and bound book records cannot be brought back.
3. Click **Cancel & Delete**, or **Delete** when nothing submitted is involved.

It is all or nothing. When one record cannot be removed, **Force delete stopped** names it and nothing is deleted.

!!! danger "This destroys bound-book records"
    Force Delete removes this system's acquisitions and dispositions for the item, its serial records and its stock history. FastBound is not touched, so the two books no longer match. Never run it on an item that holds a real firearm. Use it for test data and mistakes made before anything was received.

## Troubleshooting

| You see | Fix |
|---|---|
| `Serial … is not in FastBound, so a correction here would not match the bound book. …` | Link it first with **Sync with FastBound**. |
| `The cost of … cannot be corrected: it is not in stock, or the store does not own it.` | The gun is sold, consigned or a customer's. For a sold gun, ask the bookkeeper. |
| `No cost on file for …` | Use **Add Stock** and type a **Unit Cost**. |
| `A register return of … is not closed yet …` | Count the returned units too, or close the register first. |

More messages: [Troubleshooting](../help/troubleshooting.md).
