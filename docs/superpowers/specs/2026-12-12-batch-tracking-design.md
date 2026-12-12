# Batch Tracking (expiry and FIFO): Design

Date: 2026-12-12
Status: draft, builder check done, awaiting owner approval
Builds on: receiving (`2026-11-30-stock-receiving-design.md`), stock adjustments and counts
(`2026-11-30-stock-adjustments-and-counts-design.md`), product units
(`2026-11-30-product-units-design.md`), reorder levels (`2026-11-30-reorder-levels-design.md`).

Origin: this resumes the "Batch and expiry dates: sell earliest-expiring first" brainstorm
paused on 2026-12-01. The owner then widened it: batches with a batch number, usable for
products that never expire too (plain FIFO). Decisions are marked **Owner** (said or
accepted by the owner) or **Claude's call** (a default the owner hasn't seen yet).

## Intent

Stock today is one number per product, so the system can't say which delivery an item
came from, and nothing stops old or expired stock being sold after newer stock. This
feature lets a product's stock be held as **batches** (one per delivery line), each with
an optional expiry date and a batch number. The till always sells the right batch
automatically; the manager sees what is expiring and can write off what has expired.

## Goals

- Per-product "Track batches" switch. A delivery line on a tracked product becomes a batch.
- The till takes stock from batches itself: soonest expiry first, then oldest delivery
  (FIFO). The cashier never picks a batch.
- Expired stock can never be sold.
- An "Expiring" list and sidebar badge so expiring stock gets noticed and written off.
- Works for products with no expiry (batches without a date are plain FIFO).

## Non-goals

- FIFO costing or profit by batch. Cost stays one number per product. (Each batch keeps
  its delivery's cost on its record so this can be added later; nothing reads it now.)
- Counting per batch. Counts stay total-only.
- Batch details on receipts or the public price checker.
- A cashier choosing a batch, or a manager overriding "expired, can't sell".
- Merging batches, or splitting one delivery line across several expiry dates.
- A per-store on/off switch for the feature (the per-product switch is off by default,
  so stores that don't use it see no change). **Claude's call.**

## Anti-goals

- Any change for products that don't have the switch on.
- `Product.stock` and the batches ever disagreeing for a tracked product.
- A cashier slowed down, or shown batch information, at the till.
- An expired item sold because of a rounding or timezone slip.

## Decisions

### Switch and batches (Owner, widened 2026-12-12)
- `Product.track_batches`, default off. Product add/edit modal. Replaces the earlier
  "Tracks expiry" name; expiry date is now optional on a batch.
- New model `Batch` (tenant-scoped): product, `batch_number`, `expiry_date` (optional),
  `received_on`, `quantity_received`, `quantity_remaining` (both in **base units**),
  `unit_cost` per base unit (recorded only; see non-goals), source
  (`delivery` / `opening` / `adjustment`), link to its `DeliveryLine` when from a delivery,
  created_at.
- **Invariant:** for a tracked product, `sum(batch.quantity_remaining) == product.stock`.
  `Product.stock` stays the total that everything else already reads; every code path that
  changes stock of a tracked product also changes batches in the same transaction.
- Batch number: optional on entry. Blank → generated, `YYYYMMDD-NN` (delivery date plus a
  sequence per product per day). Not unique: a supplier's lot number can legitimately
  repeat across deliveries. **Claude's call.**
- Batch number and expiry date can be corrected by anyone with Stock access, after the
  fact. The batch records who and when it was last edited. **Claude's call.**
- **An expired batch's date can't be changed** (otherwise an edit would un-expire it, a
  back door around "never sold"). A past date typed by mistake means the batch was never
  sellable, so it is untouched and the delivery can be voided and re-entered.
  **Owner**, confirmed 2026-12-12.
- Batches are never deleted. Every reference to a batch (sale pieces, loss pieces) is
  `PROTECT`; a batch goes away only when its delivery is voided and it is untouched.

### Order of sale (Owner for FEFO; undated rule Claude's call)
- Sell order: batches with an expiry date first, soonest first; undated batches after
  them. Ties and the undated group go oldest `received_on` first, then lowest pk.
  Only batches with remaining > 0 and not expired take part.
- A sale line larger than one batch takes from the next, and records every piece.
- New `SaleItemBatch` rows (sale item, batch, base quantity, quantity refunded so far)
  record exactly what the till took.
- Held sales take nothing; batches are picked when the sale is completed (as stock is
  today).

### Expired (Owner)
- A batch is expired from the start of its expiry date: `expiry_date <= today`, where
  "today" is the local date in the project's one `TIME_ZONE` (Asia/Manila), not UTC.
- Expired stock is never sold, for anyone. If a sale line needs more than the good stock,
  checkout refuses that line. When the good stock is zero: "Only expired stock left."
  Otherwise "Only N in stock" with N counting good stock only.
- Stock views show the total with the expired part: "30 (6 expired)".
- Checkout: a refused line refuses the whole sale (it's one transaction, as today), with
  a message naming the product. There is no offline or queued sale path in the till, so the
  rule can't be bypassed. The cashier sees only the refusal message, never batch details.
- The till grid's "N left" badge, out-of-stock state, low-stock chips and reorder alerts
  for a tracked product use **sellable (not expired) stock**, since expired stock can't
  be sold. **Claude's call.**

### Refunds (Owner)
- A refund with "restock" ticked returns units to the batches the sale took them from,
  using the sale item's `SaleItemBatch` rows, first-taken-first-returned, and increasing
  each row's refunded quantity. Partial refunds, and several refunds on one line, continue
  from where the last one stopped. **Claude's call.** Units go back even if that batch has since expired (they then show as
  expired stock). Without "restock", nothing returns to a batch.
- Sales made before the product was tracked have no batch rows: a restocked refund of such
  an item adds an `adjustment` batch (today, no date), after the product is tracked.

### Deliveries (Owner)
- On New delivery, a line for a tracked product shows two extra fields: Expiry date
  (optional) and Batch no. (optional). Saving creates one batch per such line.
- The existing rule stays: one line per product per delivery. A product arriving with two
  expiry dates in one delivery is entered as two deliveries (same receipt number).
  **Claude's call**; revisit if it proves a nuisance.
- Deliveries are never edited, only voided, so a batch only changes through the paths in
  this document. Editing a batch's number or date doesn't block a void.
- Voiding a delivery removes its batch, and is blocked unless the batch is untouched
  (`remaining == received`); the message names the quantity sold or written off, like
  today's "N of M already sold".

### Losses and write-offs (Owner: losses pick the batch)
- Log loss: for a tracked product the line has a Batch choice, defaulting to the
  soonest-expiring batch (expired ones first). Quantity can't exceed that batch's remaining.
- "Log as expired" on the Expiring list opens Log loss pre-filled with the product, batch,
  full remaining quantity and reason "expired".
- A loss records which batch it took from (`AdjustmentBatch`: adjustment, batch, signed
  base quantity). Voiding a loss puts the units back into the same batch.

### Counts and hand changes (Owner: counts total-only; details Claude's call)
- Counts stay one number per product. Applying a count difference on a tracked product:
  - shortage: taken from the soonest-expiring batch(es), expired included (the same rule as
    a hand decrease);
  - surplus: becomes a new `adjustment` batch, received today, expiry date entered
    optionally when the line is counted (blank = no expiry).
- The only other places stock is written are the product add/edit form (it has a stock
  field) and the base-unit split; there is no import. Creating a product with a starting
  stock and the switch on creates the opening batch, as turning the switch on does.
- A hand increase of stock (editing stock on a tracked product) asks for an optional
  expiry date and creates an `adjustment` batch; a hand decrease takes from the soonest
  batch. Like today, a hand edit writes no stock adjustment record (the product form just sets stock).

### Turning the switch on or off (Owner, one change)
- On with stock > 0: the form asks for the opening batch: expiry date of the stock on the
  shelf (earliest date; **optional now**, since products may not expire) and batch number
  (optional). One `opening` batch holds all current stock.
- On with stock 0: nothing to ask.
- Off: batches stay but are dormant (not read or changed while off).
- Back on: if there are no batches, the opening-batch prompt applies. If there are, any
  difference from the batches' sum is settled as a hand change (shortage from soonest,
  surplus asks for an optional date), then the invariant holds again. Dormant batches that
  expired meanwhile stay expired. The shortage rule is an approximation of what was really
  sold while off, accepted as such. **Claude's call.**
- Anyone with product-edit access can switch it, as for the other product settings.

### Expiring soon (Owner)
- Store setting "Expiring soon" days, default 30 (next to the default reorder level).
  Optional per-product override (blank = store default), in the product modal for tracked
  products.
- New page Stock > Expiring: batches with remaining > 0 that are expired or expiring
  within the window, soonest first, grouped as Expired / Expiring soon, showing product,
  batch no., expiry date, remaining, days left, and a "Log as expired" button on expired
  rows. Needs Stock access.
- Sidebar badge on Stock: count of such batches. Not shown to cashiers without Stock access.

### Product views
- Rule for surfaces: everything that decides *what can be sold or must be reordered*
  (till grid, out-of-stock, low-stock chips and filters, reorder alerts, restock list,
  price checker band) uses sellable stock; reports and anywhere the total is shown
  use `Product.stock`. Sellable stock for filters needs a query-level sum over
  non-expired batches, not a field. **Claude's call.**
- Product list and detail show stock as "30 (6 expired)" when any is expired.
- Product edit shows a read-only batch table (batch no., expiry, received, remaining, from).
- Batch with a date that passes while stock is on the shelf needs no job to run: expiry is
  always computed from the date at read time.

### Units and base-unit changes
- All batch quantities are in base units. Selling a case allocates `qty × factor`.
- The base-unit split (kilo → ½ kilo) multiplies batch quantities, `SaleItemBatch` and
  `AdjustmentBatch` quantities by n, in the same transaction as it rescales stock today.

### Archive
- `SaleItemBatch` rows belong to the live sale item and go with it when sales are archived
  or purged. Batch history is not carried into the archive database.

## Constraints

- Django project, every model tenant-scoped (`TenantModel`); follow the existing service
  pattern (row locks on products in pk order, then batches) and the existing test layout.
- Checkout and refund already lock product rows; batch changes happen under those locks.
- Migrations must leave every existing product untracked with no batch rows.

## Left to the builder

- Module layout (a `batches` app vs inside `stock`/`products`) and migration order.
- Exact UI of the Expiring page, batch table and form fields, matching existing styles.
- Whether `Batch.unit_cost` is filled from the delivery line only or also from product cost
  for opening/adjustment batches.
- A consistency check for the stock-equals-batches invariant (test helper or management
  command).
- Tests, following the existing per-app test files.
