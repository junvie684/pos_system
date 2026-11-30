# Product Units (case/bottle, sack/kilo): Design

Date: 2026-11-30
Status: draft, awaiting owner approval
Builds on: receiving, stock counts, reorder levels (all 2026-11-30 designs).
Followed by (separate design, later): variants (sizes/colors).

## Intent

Stores buy and sell the same goods in more than one size of pack: a case of 24
bottles or a single bottle; a 25 kg sack, a kilo, or a ½ kilo of rice. Today a
product has one price, one barcode and a whole-number stock, so a store either
creates fake separate products (and their stock drifts apart) or does the maths by
hand. This feature lets one product be sold and received in several **units**, each
with its own price and barcode, while stock stays one number in the product's
**base unit**.

The owner asked for recommendations and accepted the direction ("units first, then
variants, no decimals; loose goods via a small base unit"). Every decision below is
**Claude's call** unless marked as the owner's.

## Goals

- Each product has a **base unit** name (default "piece") — the smallest thing counted
  and sold. Stock, reorder levels, counts and losses stay in base units, unchanged.
- A product can have extra **units**: name (e.g. "Case"), how many base units it
  holds (factor, whole number ≥ 2), its own selling price, an optional barcode.
- **At the till:** scanning a unit's barcode adds that unit; tapping a product that has
  units asks which one (base unit first). The cart line shows e.g. "2 × Case (24)" at
  the case price; checkout takes `quantity × factor` off stock and refuses if short.
- **Refunds** work in the unit sold and restock `quantity × factor`.
- **Receiving:** each line can pick a unit; quantity and cost are entered per that unit;
  stock goes up by `quantity × factor`; product cost becomes `unit cost ÷ factor`.
- **Stock shown in big units too** where people read stock (product list, restock list,
  product history header, count screen): e.g. "307 kilos · 12 sacks + 7 kilos".
- **Price checker** shows each unit's price.
- Reports keep revenue and profit right, and every "units sold" figure counts base
  units, so a case sold counts as 24 bottles.
- Loose goods without decimals: base unit = the smallest step sold ("½ kilo"), with
  bigger units on top (Kilo = 2, Sack = 50). (Owner accepted this approach.)

## Non-goals

- Decimal or weighed quantities (1.37 kg off a scale). A separate, later project if ever.
- Variants (size/color) — next design.
- Automatic unit pricing or bulk discounts (each unit's price is set by hand).
- Units on the price-checker kiosk beyond showing their prices.
- Converting existing duplicate "case" products into units automatically.

## Anti-goals

- Selling a case taking 1 bottle off stock (or 24 cases).
- Past sales, deliveries or reports changing when a unit's factor, price or name is
  edited or the unit is removed.
- "Units sold" adding cases and bottles together as if equal.
- Any change for products that have no extra units (they behave exactly as today).

## Decisions (Claude's calls)

### Data
- `Product.base_unit` — short name, default `piece`, editable in the product modal.
- `ProductUnit` (TenantModel): product, name (≤ 30, unique per product,
  case-insensitive, not equal to the base unit name), factor (whole number 2…10 000),
  price (≥ 0), barcode (optional; unique across all product and unit barcodes in the
  store), `is_active`, `for_receiving` (bool; at most one per product — the unit
  deliveries default to, e.g. Case or Sack).
- Units are never hard-deleted once used; removing one deactivates it. Inactive units
  can't be sold or received but history still shows them.
- **Snapshots on every line** so history never changes: `SaleItem` gains `unit_name`,
  `unit_factor` (1 for the base unit) and `base_quantity` (= quantity × factor);
  `DeliveryLine` gains `unit_name` and `unit_factor`. Existing rows backfill to the
  product's base unit name, factor 1, base_quantity = quantity.
- `SaleItem.unit_price` and `unit_cost` are per **sold** unit (cost snapshot =
  product cost × factor, rounded to centavos), so revenue (`quantity × unit_price`)
  and COGS (`quantity × unit_cost`) formulas stay as they are.
- **Cost precision (after builder check):** `Product.cost`, `DeliveryLine.previous_cost`
  and `StockAdjustment.unit_cost` store **4 decimal places** (displayed to centavos), so
  a ₱250 case of 24 is ₱10.4167 a bottle and a case sold books ₱250.00, not ₱250.08.
  Receiving's void rule compares costs at that same precision.
- **Refunds count base units too:** `RefundItem` and `ArchivedRefundItem` gain
  `base_quantity` (= quantity × the sale line's factor), backfilled; every "refunded
  units" figure uses it (e.g. the Dashboard products table).

### Splitting the base unit (owner's choice: option A)
Existing products must be able to move to a smaller base (rice per kilo → per ½ kilo)
without breaking their numbers. A **Split base unit** action on the Units page
(managers/admins only) takes a new base name and a whole factor *n* ≥ 2, shows a
preview, and in one transaction on the main database:
- multiplies stock, reorder level and reorder quantity by *n*; divides price (to
  centavos, half up) and cost (4 dp) by *n*;
- multiplies every existing unit's factor by *n*;
- turns the old base into a unit (old name, factor *n*, old price) and **moves the
  product's barcode to it**, so shelf labels keep selling a kilo;
- rescales history so totals still add up: `SaleItem.unit_factor` and `base_quantity`,
  `RefundItem.base_quantity`, `DeliveryLine.unit_factor`, `StockAdjustment.quantity_change`,
  open/closed `StockCountLine.expected` and `counted` are multiplied by *n* (money and
  sold-unit quantities are untouched);
- records the change (who, when, old base, new base, *n*) shown on the product page.
Then the archive database's `ArchivedSaleItem` / `ArchivedRefundItem` rows for the
product get the same ×*n* (a second step, since it's another database; if it fails the
split stays done and the archive step can be retried from the same page).
Refused while the product is on an **open stock count**. Not reversible as an action
(a split by *n* can be followed by nothing that "un-splits"); the preview says so.

### Managing units
- A **Units** page per product (link on each product row and in the product modal),
  Products switch: list units (name, factor, price, barcode, receiving default,
  active), add, edit, deactivate/reactivate. Shows a hint: "1 Case = 24 pieces".
- The product modal gains the **Base unit** field.

### Till (New Sale)
- Product payloads (grid and lookup) carry the active units.
- Scan: product barcode → base unit; unit barcode → that unit.
- Tap a card with units → small picker: base unit and each active unit with price and
  "= N base". Products without units add directly, as today.
- Same product in two units = two cart lines. Stock check on the client and on the
  server uses base units summed across all lines of the product.
- Held (pending) sales keep the unit; resuming restores it.
- Receipt lines show the unit name ("2 Case").
- Server trusts only the unit id: unit must be active and belong to that product and
  store; price comes from the server as today.

### Refunds
- Refund quantity is in the line's unit (can't exceed what's left of that line);
  restocking adds `quantity × unit_factor`.

### Receiving
- **One line per product per delivery stays** (after builder check): the clerk picks one
  unit per product; the line shows the base total live ("= 77 bottles").
- Each line has a unit picker (base + active units), defaulting to the product's
  `for_receiving` unit if set. Quantity and unit cost are per that unit.
- Stock += `quantity × factor`. Product cost = `unit_cost ÷ factor`, rounded to
  centavos (half up). Old → new cost shown per base unit and per chosen unit.
- Void subtracts `quantity × factor` (the stored snapshot).
- Restock list's suggested order and Start delivery: suggested base quantity is
  converted to the receiving unit, rounded **up** to whole units
  (e.g. need 30 bottles, case = 24 → 2 cases).

### Stock display helper
- `format_stock(product)`: base quantity with base unit name, plus a breakdown into
  the largest active unit when stock ≥ that unit's factor:
  "307 kilos · 12 sacks + 7 kilos". Plain names, simple "s" plural.

### Reports and history
- Every "units sold" / quantity total over sales uses `base_quantity` (product history,
  dashboard tiles/rows, performance, charts, P&L detail, ledger, product figures,
  archive, and the New Sale best-sellers ranking). Revenue and cost totals unchanged.
- Receipts and history show a unit name only when the line isn't in the base unit or
  the product has units, so products without units look exactly as today.
- The price-checker kiosk finds a product by a unit's barcode too and lists all unit
  prices.
- Archived sale items copy the three new fields; archive migration backfills.

### Access
- Units page: Products switch. Selling: anyone who can sell. Receiving units: Receiving
  switch. No new switch.

## Constraints from the existing system

- Many modules sum `SaleItem.quantity` (`sales/views.py`, `reports/{tiles,pnl,
  performance,ledger,charts}.py`, `products/{views,figures}.py`, `archive/`): each
  "units" sum moves to `base_quantity`; money sums stay.
- Stock deduction at checkout is `F('stock') - qty` under row locks with a DB
  constraint `stock >= 0`; it becomes `F('stock') - base_qty`.
- `Product.barcode` is globally unique; unit barcodes must not collide with it (check
  both tables on save of either).
- Archive lives in a second database; its models mirror sales models.
- Tests on SQLite with `DATABASE_URL= ARCHIVE_DATABASE_URL=`; dev DB is SQLite.

## Left to the builder

- Model/URL/function names; exact picker UI within the design language.
- Whether the Units page is a page or a modal.
- Where `format_stock` lives and how "+" breakdown handles a zero remainder
  ("12 sacks").
