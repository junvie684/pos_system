# Stock Receiving: Design

Date: 2026-11-30
Status: draft, awaiting owner approval

## Intent

Today, when a supplier delivery arrives, the manager or stockman opens the product
and types a new stock number. The count ends up right, but nothing records that a
delivery happened: who supplied it, when, how many, or what it cost.

Stock receiving replaces that hand edit with a **delivery record**. The person
receiving works from the supplier's **delivery receipt**, which lists each item and
its unit cost. Saving the delivery adds the quantities to stock and updates product
costs, and leaves a history the store can look back on ("when did we last get rice,
from whom, at what price?").

## Goals

- Record each supplier delivery: supplier, delivery date, receipt number, notes,
  who recorded it, and one line per item with quantity and unit cost.
- Saving a delivery adds stock and sets product costs, atomically.
- A saved supplier list (the store buys from the same suppliers every time).
- A delivery history, plus a per-product delivery history.
- Mistakes are corrected by a manager **voiding** a delivery, never by editing it.
- A stockman can receive deliveries without being able to change prices or products.

## Non-goals

- Purchase orders, supplier payments / accounts payable, returns to supplier,
  receipt photo uploads.
- Changing selling prices from the receiving screen.
- Creating products from the receiving screen.
- Removing the existing hand edit of stock on the product form (it stays for
  corrections and stocktakes).

## Anti-goals (would count as failure even if it works)

- A delivery that can be changed or deleted without a trace.
- A save that half-applies (some stock added, some not).
- Old sales' profit figures changing because a delivery changed a cost.
- A stockman being able to change what customers pay.

## Decisions

Owner decided: the users are the manager or a stockman; they work from a delivery
receipt with item costs; a saved supplier list is wanted. Everything below that is
marked **(my call)** was recommended by Claude and accepted by the owner without
change ("no missing").

### Cost (my call)
A delivery line's unit cost **becomes the product's cost** ("cost = what we last
paid"). No weighted average. Sales already snapshot `SaleItem.unit_cost` at sale
time, so past figures are unaffected.

"Latest" means the non-voided delivery line with the latest **delivery date**, ties
broken by when it was entered. Consequences:
- A **backdated** delivery adds stock but does not change `Product.cost` if the
  product has a non-voided delivery line with a later delivery date.
- See Voiding for how cost is recomputed.

### Suppliers (my call)
Fields: name (required, unique per store, case-insensitive), contact person, phone,
note, active flag. Managers/admins add, edit, deactivate. Stockmen can only pick
active suppliers. A supplier with deliveries cannot be deleted, only deactivated.

### Receiving screen (my call)
- Header: supplier (required, from list), delivery date (required, defaults to today,
  no future dates), receipt number (optional free text), notes (optional).
- Item lines added by **barcode scan or name search**, the same way New Sale finds
  products. Only existing, active products. Adding a product already on the list
  focuses its line instead of adding a duplicate.
- Each line: quantity (whole number ≥ 1) and unit cost (≥ 0, 2 decimals), cost
  pre-filled with the product's current cost (blank if none). Shows old → new cost.
  The line is highlighted red when new cost ≥ selling price.
- Running total (Σ qty × unit cost) at the bottom, to check against the receipt total.
- At least one line required. Validation happens server-side too.
- Managers see a "New product" link that opens the product list in a new tab (adding
  a product there is a modal on that list; there is no standalone Add page and
  building one is out of scope); a product added there is findable by search
  immediately. Stockmen don't see it; they note
  missing items in the notes field and a manager records them later as a follow-up
  delivery (same receipt number is allowed; receipt numbers are not unique).

### Saving (my call)
One database transaction: create the delivery and its lines, add each quantity to
`Product.stock`, set `Product.cost`. Lock the affected product rows
(`select_for_update`) so a sale at the same moment can't lose an update. Each line
also stores the product's **previous cost** (for void and for the old → new display).

### After saving (my call)
Go to the delivery detail page. It lists items whose cost went up. For users with
the Products switch, each links to the product list searched by that product's name
(editing is a modal there; no standalone edit page is built), so a manager can
adjust selling prices in one pass.

### Voiding (my call)
- Managers/admins only. Requires a short reason.
- In one transaction: subtract each line's quantity from stock; mark the delivery
  voided with who, when, reason. The record stays visible, shown as voided.
- **Cost on void:** for each product on the voided delivery, only if its current
  cost still equals the voided line's unit cost (i.e. nobody hand-edited it since),
  recompute it: the unit cost of the product's latest remaining non-voided delivery
  line (as defined under Cost); if none remain, the `previous_cost` stored on the
  product's earliest delivery line (its cost before receiving was ever used). If the
  current cost differs from the voided line's cost, leave it alone. This never lands
  on a cost that came from a voided delivery.
- **Blocked** if any product's current stock is less than the line quantity (some
  already sold). Message names the product(s), e.g. "Rice 25kg: 12 of 24 already
  sold." Nothing changes; the manager corrects stock by hand instead.
- No un-void. Re-enter the delivery instead.

### Delivery history (my call)
List, newest first: date, supplier, receipt number, item count, total cost, received
by, Voided badge. Filters: supplier, date range. Detail page shows header, lines
(product, qty, unit cost, previous cost, line total), notes, and void info.

### Per-product history (my call)
There is no product detail page and none is built. Instead:
- The existing per-product page `products:product_history` (Products switch) gains a
  "Deliveries" section: date, supplier, quantity, unit cost, voided marker, linking
  to the delivery (link shown only if the user also has Receiving).
- The delivery history list gains a **product filter**, so Receiving users can answer
  "when did we last get this?" without the Products switch.

### Protecting the product form's stock edit (my call)
`ProductForm` writes `stock` and `cost` as absolute values, so an edit modal opened
before a delivery would silently undo it. Fix: the edit form carries the stock and
cost values it was opened with (hidden fields); on save, if the product's current
stock or cost in the database differs from those, the save is refused with "This
product's stock or cost changed since you opened it (a delivery or sale). Reload and
try again." Sales changing stock while the modal is open trigger the same refusal;
that's acceptable.

### Access (my call)
A new access switch `can_access_receiving` ("Receiving") on `UserProfile`, following
the existing pattern: added to `PERMISSION_FIELDS`, `FEATURE_NAMES`, the user forms,
and defaulted on for manager/admin wherever role defaults are set (see
`tenants/admin_views.py`). A cashier-level user with the switch on is a "stockman".
- Receiving switch: record deliveries, view delivery history and details.
- Manager/admin role (is_staff/superuser) additionally: manage suppliers, void.

Sidebar: a "Receiving" entry, shown only with the switch.

## Constraints from the existing system

- Django, multi-store: every new model extends `TenantModel` (tenant-scoped manager,
  fails closed). Use `objects`, never `all_objects`, in POS views.
- POS views use the existing decorators (`feature_required`,
  `manager_or_admin_required`), which also reject non-POS sessions.
- `Product.stock` is a `PositiveIntegerField`; voids must never push it negative.
- Product lines use `on_delete=PROTECT` (as `SaleItem` does), so a product with
  deliveries can't be hard-deleted.
- Templates follow the existing `base.html` look (see `DESIGN.md`).
- New switch backfill for existing managers/admins: follow
  `accounts/migrations/0005` (did the same for the Dashboard switch).
- `recorded_by` / `voided_by` use `on_delete=SET_NULL`, like `Sale.cashier`.
- Store deletion (`tenants/admin_views.py` `delete_store`) deletes products directly;
  it must delete the store's deliveries (and suppliers) first because of PROTECT.
- Tests sit beside existing app tests; cover tenant isolation, access, atomic save,
  void rules.

## Left to the builder

- App placement (a new `receiving` app is suggested), URL names, model and field names.
- Exact page layout within the existing design language.
- Whether the item search reuses `sales:product_lookup` or a near copy that also
  returns cost (the current payload may not include cost; it must not be exposed to
  users without Receiving access).
- Pagination size for the history list.
