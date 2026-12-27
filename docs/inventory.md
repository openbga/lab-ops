# OpenBGA Lab Ops Inventory

Use **Inventory** to see how much of each internal supply a performing laboratory can issue.
Open an item to find its lots, then a lot to see where it is stored and who changed the
balance. A lot past its expiry date still appears in the register, but none of its balance
counts toward available stock.

Inventory is independent of [client supply orders](product.md#supply-order-fulfilment).
Filling an order leaves these balances alone. The laboratory keeps analytical reagent
records, chemical safety records and purchasing in its own systems.

## Try the demonstration

Start with a [fresh local demonstration](../README.md#local-development) of this version.
Sign in as `demo_supervisor` with the demonstration password.
Open **Menu → Quality → Inventory** at `/inventory/`. On a phone, tap **Sections** in the menu
to find **Quality**.
Use synthetic data only. Another visitor may have changed the balances on a shared demo.

| Item | Available at the start | What to check |
| --- | ---: | --- |
| GLOVE-M · Nitrile gloves (medium) | 6 boxes | Lot GL-042 expires 15 days after setup. The minimum is 4. |
| LABEL-01 · Thermal labels | 3 rolls | The 8 expired rolls in LB-108 are still on hand. Only the 3 in LB-109 count toward the minimum of 5. |
| LINER-01 · Bench liner | 18.75 m | A recount of BL-017 explains the difference from the original 20 m. |
| WIPES-01 · Lint-free wipes | 0 packs | The laboratory has set a minimum of 2 packs and has yet to receive a lot. |

Use `demo_supervisor` for the exercises below. For a read-only view of the same balances
and history, use `demo_technical`. Running `seed_demo` again preserves visitors’ changes.
Only a fresh demonstration gets the example items and the initial Inventory setting.

### Find the three usable rolls

1. Choose **Expired stock** and open **LABEL-01**. Its two lots hold 11 rolls in total.
2. Open **LB-108**. The lot holds 8 rolls, but its expiry date has passed and
   **Issue stock** is unavailable.
3. Follow **LABEL-01** back to the item. The 3 rolls in **LB-109** are available.
   That puts the item 2 rolls below the minimum.

### Issue two boxes and check the minimum

1. Return to **Inventory** and open **GLOVE-M**, then **GL-042**. The laboratory
   received 10 boxes and issued 4.
2. Select **Issue stock**. Enter `2` for **Quantity** and “Restock the sample receiving
   desk.” for **Reason**. Save the issue.
3. Check that 4 boxes remain. Return to **Inventory** and open **Low stock**. The item
   appears because the available balance has reached the minimum.

### Correct the balance after a recount

1. Return to **GL-042** and select **Recount stock**.
2. Enter `5` for **Quantity** and “One unopened box was still on the top shelf.” for
   **Reason**. Save the recount.
3. Check the lot history. The recount adds one box and keeps both earlier issues.
   The item now has 5 boxes available and leaves **Low stock**.

### Receive the first lot of wipes

1. Open **WIPES-01** and select **Receive lot**.
2. Enter `WP-031` for **Lot number**, `Store A · Shelf 3` for **Storage location** and
   `12` for **Quantity**. Leave **Expiry date** blank and save.
3. On **WP-031**, check that a receipt accounts for all 12 packs. If a later delivery carries the
   same lot number, use **Receive stock** on that lot to add the quantity delivered.

## Set up your laboratory

An administrator opens **Regions and laboratories**, switches **Inventory** on and gives
a reason. Switching it off hides the register and keeps the records for later use.

| Who | Access |
| --- | --- |
| Active staff | Read items, lots and movement history. |
| Supervisors and administrators | Also create items, receive lots and record stock changes for active laboratories. |
| Client portal accounts | No access to Inventory. |

With region access enabled, all staff need **Every region** for Inventory. Membership
of a team at one performing laboratory alone does not give access.

Select **New item**. Choose the performing laboratory and enter a code, name and unit.
Use a unique code within each laboratory. Set **Minimum** if the laboratory wants a
low-stock warning. Record quantities in the chosen unit, with up to four decimal places.
Check the laboratory, code and unit before saving. These stay fixed, as does the lot
number chosen when you receive each lot.

## Read and update stock

The register totals the balances of lots with no expiry date or with an expiry date of
today or later. Dates follow the deployment time zone. Select a count to see the
matching items, or use **Show** to change the filter. Search by item code, name, lot
number or storage location. The counts follow your search and **Performing laboratory**
selection. One item can appear in several lists.

| Filter | Items included |
| --- | --- |
| Low stock | Available quantity at or below the item’s minimum. Leave the minimum blank to skip this warning. |
| Out of stock | No available stock, including items with no lots. |
| Expires within 30 days | At least one lot with stock expires today or in the next 30 days. |
| Expired stock | At least one lot past its expiry date still has stock. |

Open a lot to review its movements. You can record a count of expired stock, but you
cannot issue it. Follow your laboratory’s policy for handling those supplies.

| Action | What to enter | Effect on the lot |
| --- | --- | --- |
| Receive lot | A new lot number for this item, storage location, starting quantity and optional expiry date | Opens a lot with its first receipt. |
| Receive stock | Quantity delivered for an existing lot | Adds the delivery to its balance. |
| Issue stock | Quantity taken from the lot | Subtracts that amount. An issue cannot exceed the lot balance. |
| Recount stock | Total quantity now on hand and the reason for the count | Records the difference and keeps the earlier movements. Enter zero for an empty lot. |

## Correct details or change a threshold

On an item, select **Edit item** to change the name or minimum. Clear the minimum to
remove the warning. A minimum of zero still flags an item with no available stock.
On a lot, use **Edit lot** to update the storage location or correct its expiry date.
Check the label first. Correcting the date may change whether the stock can be issued.
The lot number and balance stay the same. For either edit, record a reason and choose
**Save changes**. The record’s history shows both values and who made the change.

If someone changes a lot while your form is open, review the latest balance and history
before entering the change again. Check that the movement you intended is still needed.
