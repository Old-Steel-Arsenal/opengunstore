# Set up member benefits

For managers, when members should pay less, get free visits or bring guests.

Members get their benefits by themselves. Once you save a benefit, the register and the range checkout use it whenever a member is on the sale.

## Before you start

- [Make the plan](plans.md) first.
- You need the **Sales Manager** or **System Manager** role.
- Pick the way that suits you. Both do the same thing:
    - **From the product**: best for a price on one product or a group of products.
    - **From the plan**: best for setting all of one plan's benefits together.

## Set a member price from the product

1. In the sidebar, open **Inventory**, then **Items**, and open the product.
2. On the **Item** tab, scroll down to **Member prices** and click **Add member price**.
3. Choose the **Plan**.
4. Choose the **Benefit**: **Percent off**, **Amount off** or **Fixed price**.
5. Type the number. For example, 10 with **Percent off** takes 10% off.
6. Click **Save**.

<figure markdown>
![Member prices on a product: each plan with its price, limit and the price today](../screenshots/item-member-prices.webp){ .screenshot }
<figcaption>Member prices on one hour of lane time.</figcaption>
</figure>

The table then shows each plan's price for this product. To give a price on a whole group, such as all targets, open the item group and do the same there.

## Set benefits from the plan

1. In the sidebar, open **Customers**, then **Memberships**.
2. Click **Edit** next to the plan, open **More options** and click **Edit fees and member prices**.
3. Under **Benefits**, click **Add row**, then the pencil at the end of the row.
4. In **Applies To**, choose **Item**, **Item Group** or **Price List**, then pick which one.
5. Choose the **Benefit** and type the number in **Percent, Amount or Price**.
6. Click **Save** on the plan.

<figure markdown>
![One benefit row: a fixed price of 0 on lane time, one use per member each day](../screenshots/dialog-member-benefit.webp){ .screenshot }
<figcaption>One free lane visit a day: a fixed price of 0, used once a day.</figcaption>
</figure>

## Limit how often a benefit can be used

| Field | What it does |
|---|---|
| **Uses per member** | How many times each person gets this price. 0 means no limit |
| **Uses counted per** | When the count starts again: **Day**, **Week**, **Month** or **Membership period** |
| **Only on Days** | The days it works, such as `Mon, Tue`. Empty means every day |
| **Reason Shown on the Sale** | The words on the sale line. Empty shows the deal and the plan, such as `Member 10% (Gold)` |

A week runs Monday to Sunday. **Membership period** is the time one payment covers.

When a member has used them all, they pay the regular price until the count starts again.

## Examples to copy

For lane time, choose the product that your [range service](../range/setup.md#3-add-what-customers-book) charges for.

| What members get | Benefit | Number | Uses per member | Uses counted per |
|---|---|---|---|---|
| 10% off all targets | Percent off | 10 | 0 | |
| One free lane visit a day | Fixed price | 0 | 1 | Day |
| Four free visits a month | Fixed price | 0 | 4 | Month |
| $15 lane time, any time | Fixed price | 15 | 0 | |

A free price is refused on a product that you charge sales tax on. Ask your bookkeeper about the tax before you set one.

If lane time is charged per lane, each lane counts as one use.

## Give guest passes

A guest pass gives a member's friend a free or cheaper visit. The friend does not need a membership.

1. Add a benefit for your lane time, for example **Fixed price** 0.
2. Set **Uses per member** to the number of passes, for example 2.
3. Set **Uses counted per** to **Month**.
4. Tick **For the member's guests** and save.

Guest passes work at [range checkout](../range/check-out.md), when the member made the booking and the friend is a guest on it. Each pass used comes off the member's count. Keep the member's own free visits as a separate benefit without the tick.

## What happens next

- The Memberships page lists each plan's benefits.
- Members see the new price on their next sale. Sales already paid do not change.
- See [Member prices at the register](at-the-register.md) for what staff see.

## Troubleshooting

| You see | Fix |
|---|---|
| A free price is refused | The product is taxed. Ask your bookkeeper |
| A warning that the price is under cost | Check the number. You can still save it |
| You cannot find **Add member price** | Sign in as a manager. Counter staff can only look |
