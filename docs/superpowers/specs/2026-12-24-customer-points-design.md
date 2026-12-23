# Customer Points and Freebies — Design

## Why

Regular customers should get something back for coming back. The store owner
wants a points scheme they control: customers earn points on what they buy, and
trade the points for free products the owner has chosen. Each product decides
for itself whether it earns points and whether it can be claimed as a freebie.

Success: a cashier attaches a customer, rings the sale, and the receipt shows
the points earned and the new balance. On a later visit the cashier taps
**Claim freebie**, picks a product the customer can afford, and it rings up at
₱0 with the points taken off — and the owner can always see why any customer
has the balance they have.

## Goals

- Points are earned automatically on completed sales that have a customer.
- The store sets the earning rate and can switch the whole scheme on or off.
- Per product: an **Earns points** checkbox and a **Customer freebie** checkbox
  with **Points needed**.
- Freebies are claimed at the till, ring up at ₱0, and take stock like a sale.
- Every change to a balance is a recorded entry that explains it.
- Refunds take back what they should and give back what they should.

## Non-goals

- Spending points as a peso discount (the owner chose freebies).
- Points expiry, tiers, birthday bonuses, double-points days.
- Customer self-service (cards, apps, SMS balance checks).
- A separate points report; the customer page and its history cover it.
- Earns points / freebie columns in the bulk product import (defaults cover
  it; can be added later).

## Anti-goals

- A balance that nobody can explain. Balances are never edited as a number;
  they are the sum of their entries.
- Cashiers handing out points. Only completed sales, refunds and
  manager-approved adjustments change a balance.
- Slowing down a normal sale. Walk-in sales and stores with points off see no
  change at the till.
- Freebies disturbing the money: cash closing, payment totals and discount
  limits are unaffected by a ₱0 freebie line.

## How it works

### Store settings

New fields on `Tenant`:

- `points_enabled` — on/off, default **off**.
- `peso_per_point` — pesos spent for 1 point, whole number 1–100000, default
  **100**.

Edited on a new **Customer points** settings page, same access as the existing
Discount settings page (`manager_or_admin_required`), linked from where the
Discount settings page is linked. Turning points off hides earning and the
Claim freebie button; balances and history are kept and come back when it is
turned on again.

### Products

New fields on `Product`:

- `earns_points` — default **true** (existing products included).
- `is_freebie` — default false.
- `freebie_points` — positive whole number, required when `is_freebie` is on.

Shown on Add/Edit Product as a small **Customer points** section: the two
checkboxes and the Points needed box, which only matters when Customer freebie
is ticked. A freebie is always one **base unit** (one piece), never a pack.
A product may be both sold normally and claimed as a freebie.

**Splitting a base unit** (`products/split.py`, e.g. kilo → ½ kilo): the split
turns Customer freebie off for that product, and its confirmation page says so
("Customer freebie will be turned off — set Points needed again for the new
unit size"). A held sale's freebie line that the split moved onto a non-base
unit is dropped when the sale is resumed, listed with the existing "removed
from the cart" notice. (Builder's call: fewer points for the same amount would
be a guess about the owner's pricing.)

The section shows even when the store has points off, so products can be set
up before switching it on.

### Earning

- Only `completed` sales with a customer earn. Held (pending) sales earn
  nothing until completed.
- Earning amount = the sum, over the sale's lines whose `SaleItem.earns_points`
  is on and which are not freebie lines, of what was actually paid
  for the line: `unit_price × quantity − line discount`, where the line
  discount already includes the line's share of any sale-wide discount.
- Points = `floor(earning amount / peso_per_point)`, computed on the sale as a
  whole (not per line). A sale under the rate earns 0 and writes no entry.
- The rate used is kept on the sale (`Sale.points_rate`, null when points
  were off or no customer), so a later rate change never alters what a past
  sale earned or what its refund takes back.

### Claiming freebies at the till

- With points on and a customer chosen, the cart shows the customer's
  balance and a **Claim freebie** button. Walk-in: no button.
- Claim freebie opens a list of the store's active freebie products with their
  points needed; ones the customer can't afford (balance minus points already
  claimed in this cart) are shown disabled.
- A claimed freebie is a cart line marked **Freebie**, price ₱0, quantity
  changeable, showing points used. It cannot be discounted and does not count
  toward discount limits or earning.
- Changing the customer to another customer or walk-in removes freebie lines
  from the cart, with a short notice.
- The server re-checks everything at completion, with the customer row locked
  (`select_for_update`) so two terminals can't spend the same points: the
  product is still an active freebie, the store still has points on, and the
  balance covers the total points used. On failure the checkout is refused
  with a plain message and the cart is kept, like other checkout errors.
- Points used = the product's `freebie_points` at completion × quantity.
- Stock and batches are taken exactly like a sold line. Cost is recorded, so
  the P&L shows the freebie's cost against ₱0 revenue.
- Held sales may contain freebie lines; no points move until completion, and
  resuming keeps them as freebie lines.

### Sale lines

New fields on `SaleItem`:

- `points_used` — positive whole number on freebie lines, 0 otherwise. A
  freebie line has `unit_price` 0 and no discount.
- `earns_points` — the product's Earns points setting when the sale was
  completed, so ticking or unticking a product later never changes what a
  past sale earned or what its refund takes back. (Builder's call: sale-time
  snapshot.)

Both fields are added to `ArchivedSaleItem` and copied when sales are archived.

A sale made only of freebies is allowed: it completes as a ₱0 cash sale with
an OR number, like any other sale. (Builder's call.)
Receipts, Sales History and the pending list label freebie lines "Freebie"
with their points.

### The ledger

New model `PointsEntry` (tenant-scoped):

- `customer` (CASCADE — deleting a customer deletes their history)
- `points` — signed whole number
- `kind` — `earned`, `claimed`, `refund` (taken back or given back by a
  refund), `adjustment`
- `sale_id` and `or_number` copies (plain fields, not a foreign key, because
  sales move to the archive database)
- `reason` (adjustments only, required there, max 200)
- `created_by` (SET_NULL) and `created_by_name` copy, `created_at`

A customer's balance is the sum of their entries. A checkout writes at most one
`earned` and one `claimed` entry per sale.

### Refunds

When a refund is recorded (inside its existing transaction):

- **Earning taken back:** recompute what the sale would earn on what is left
  after all its refunds so far, at the sale's `points_rate`; write a `refund`
  entry for the difference from what it has earned net so far (negative). A
  sale with no `points_rate` writes nothing.
- **Freebies given back:** refunded freebie quantity × that line's points per
  unit, as a positive `refund` entry.
- If the customer has already spent the points, the balance may go below
  zero. It is shown in red and freebies can't be claimed until it is positive.
- Points move even if the store has since turned points off, so the ledger
  stays true.

### Customers

- The customer list gains a **Points** column (shown when points are on, or
  when any customer has entries).
- A customer **points** page shows balance and history (date/time, what
  happened, sale OR number linking to the receipt where it still exists,
  points, running balance, who), newest first, paginated.
- **Adjust points** on that page, managers only (`is_staff or
  is_superuser`): a signed whole number and a required reason. Used for
  opening balances when moving customers over from paper cards, and for
  corrections. Cashiers never see it.

### Receipt

When the sale has a customer and points moved, the receipt prints: points
earned, points used on freebies, and the customer's balance after this sale.
The balance printed is the balance at the time the receipt is viewed (the
simple, honest number); reprints show the current balance.

### Store deletion

`tenants.admin_views.delete_store` deletes the store's `PointsEntry` rows.

## Left to the builder

- Exact layout and wording of the Claim freebie list, cart line badge and
  settings page, matching the existing POS and settings styles; must work at
  390px phone width without sideways scrolling.
- How the till learns the customer's balance (an endpoint or embedding it
  with the customer list).
- Indexes, migrations, and whether the balance is computed with a sum query
  each time (fine at this scale) or cached.
- Sidebar placement of the settings link.
