# Set up the range

For managers, before the first booking. Do the steps in this order.

## Before you start

- You need the **Sales Manager** or **System Manager** role.
- Write down your lanes, prices and opening hours.
- Open **Range board** in the sidebar and click **⋯** at the top. All the setup pages are in this menu.

## 1. Add areas

An area is a group of lanes with the same rules, such as "Pistol bay" or "Rifle, 100 yards".

1. Click **⋯**, then **Areas**, and add a new one.
2. Type the **Area name**.
3. Tick what is allowed: **Pistols**, **Rifles**, **Shotguns**.
4. Fill in **Calibers**, **Size** and **Steel targets** if you want staff to see them.
5. Type the **Most people per lane**. 0 means no limit.
6. Add photos if you like, and save.

## 2. Add lanes

1. Click **⋯**, then **Lanes**, and add a new one.
2. Type the **Lane name**, such as "Lane 1", and choose its **Area**.
3. Type its **Order in its area**: 1 for the first lane, 2 for the next.
4. Save, and repeat for each lane.

A lane follows its area's rules. If one lane is different, tick **Different from its area** and set its own rules.

## 3. Add what customers book

A range service is something a customer can book, such as "Lane, 1 hour".

First make the product that carries the price. Under **Inventory**, open **Items** and add an item. Choose the **Item Group** named **Service**, untick **Maintain Stock** and type the **Selling Price**. Ask your bookkeeper whether you charge sales tax on it.

1. Click **⋯**, then **Range services**, and add a new one.
2. Type the **Name on the board**.
3. In **Item**, choose the product you made.
4. Set the **Default length (minutes)**.
5. In **Charged**, choose **Per lane** or **Per person**.
6. Choose the **Areas** where it can be used. Empty means everywhere.
7. Save.

| Charged | Three friends on one lane at $25 |
|---|---|
| **Per lane** | $25 for the lane |
| **Per person** | $25 each, $75 together |

The price does not change with the length of the booking. For a two-hour price, make a second service.

## 4. Set hours and rules

Click **⋯**, then **Range settings**.

| Where | What to set |
|---|---|
| **Board** | The hours the board shows, the time step, and the minutes to clean a lane between bookings |
| **Hours** | **Opening hours** for each day, and **Closed days** such as holidays |
| **Blocked time** | The reasons staff can pick when they close a lane |
| **Online booking** | See [Online booking](online-booking.md) |
| **Check-in** | The **Waiver** that everyone signs |
| **Range ticket** | The item group your targets are in, so they show on the range ticket |

## 5. Add your waiver

1. In the sidebar, open **Customers**, then **Agreement templates**, and add a new one.
2. Type a title and paste your waiver text. Have your lawyer check it.
3. Set **Signed** to **Per customer**.
4. In **Valid For (Days)**, type how long a signature counts. For example, 365 for a year. 0 means it never runs out.
5. If young people shoot, tick **Minors Need a Parent or Guardian**.
6. Save it, then choose it as the **Waiver** in **Range settings**.

If **Waiver** is empty, nobody is asked to sign.

## Try it

Make a booking for yourself, check in and make a ticket. Then [delete the ticket](check-out.md#fix-a-wrong-ticket) and cancel the booking.

## Change something later

- **Price**: change the price on the product. New tickets use the new price.
- **Stop a service**: open it and untick **Active**.
- **Remove a lane**: open it and tick **Disabled**. Its past bookings stay in the records.
