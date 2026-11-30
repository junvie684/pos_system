# Reorder Levels and Restock List: Design

Date: 2026-11-30
Status: draft, awaiting owner approval
Builds on: receiving (`2026-11-30-stock-receiving-design.md`) and stock counts
(`2026-11-30-stock-adjustments-and-counts-design.md`).

## Intent

Today "low stock" is one fixed rule for every product: 5 or fewer (product list chips,
the New Sale grid's "N left" badge, the public price checker's stock band). A pack of
gum and a sack of rice don't run out at the same number, and nothing tells the manager
what to order or from whom. This feature lets each product carry its own **reorder
level** and **reorder quantity**, raises quiet **alerts** when items reach their
level, and gives a **restock list** grouped by supplier that can be printed,
downloaded, or turned straight into a delivery.

The owner asked for recommendations and accepted them unchanged ("no missing"); apart
from the request itself (reorder level per product, alerts, restock list), every
decision below is **Claude's call**, accepted by the owner.

## Goals

- Optional per-product `reorder_level` and `reorder_quantity`.
- Blank reorder level = today's rule (5); nothing changes for products not set up.
- Every "low stock" display uses the product's own level.
- Alerts: a count badge on the Receiving sidebar entry; a "Needs reordering" panel on
  the Dashboard.
- Restock list grouped by last supplier, with suggested quantities, print, CSV, and a
  per-supplier "Start delivery" that pre-fills New delivery.

## Non-goals

- Automatic purchase orders, emailing/messaging suppliers.
- Reorder levels computed from sales velocity.
- Alerts at the till, pop-ups, emails or push notifications.
- Per-supplier price lists or preferred-supplier settings (last delivery decides).

## Anti-goals

- Existing stores suddenly seeing different low-stock results before anyone sets a level.
- Cashiers interrupted by reorder alerts.
- Inactive products showing up as needing reorder.
- A pre-filled delivery that saves without the receiver checking it.

## Decisions (Claude's calls, accepted)

### Fields and the low-stock rule
- `Product.reorder_level`: optional whole number ≥ 0. `Product.reorder_quantity`:
  optional whole number ≥ 1.
- Effective level = `reorder_level` if set, else **5** (`DEFAULT_REORDER_LEVEL`).
- **Needs reorder** = active product with `stock <= effective level`. (Level 0 means
  "only when out".) **Out** stays `stock == 0`; **Low** = needs reorder and stock > 0.
- One shared definition (a queryset filter + a per-product helper) used everywhere:
  product list chips and filters (server and its JS), New Sale grid badge, price
  checker band, product history and dashboard product rows (they hard-code 5 too),
  alerts, restock list. The price checker keeps showing only a band
  (in / low / out), never the number.
- Both fields are set in the product add/edit modal (Products switch). They're
  optional with a hint: "Leave blank to use 5".

### Alerts
- **Sidebar badge** on "Receiving": number of products needing reorder, shown to users
  with the Receiving switch, hidden when 0. Computed by a context processor with one
  COUNT query, only for signed-in POS users with the switch.
- **Dashboard panel** "Needs reordering": up to 5 products (out first, then lowest
  stock relative to level), each with stock and level, plus a link "See restock list
  (N)". Shown on the Dashboard to users who also have the Receiving switch; hidden when
  nothing needs reordering.

### Restock list (Receiving → "Restock list" tab; Receiving switch)
- Rows: every product needing reorder. Columns: product, stock, reorder level (with
  "default" marker when blank), suggested order, unit cost, last delivery date.
- **Unit cost is `Product.cost` everywhere** (column, group estimate, CSV, and the
  Start delivery pre-fill), so they never disagree. Receiving already keeps it equal to
  what was last paid, a hand edit is the manager's deliberate choice, and products never
  delivered still get a cost. Only the supplier and the last delivery date come from the
  latest non-voided delivery line. (Claude's call, after the builder check.)
- **Suggested order** = `reorder_quantity` if set, else `max(2 × level − stock, 1)`.
- **Grouped by supplier of the product's latest non-voided delivery** (receiving's
  "latest" ordering); products never delivered go under "No supplier yet", last.
  Groups ordered by supplier name; rows inside by product name.
- Each group shows an estimated total (suggested × unit cost, skipping rows without a
  cost, with a note when some are skipped).
- Filters: supplier, and "out of stock only".
- **Print**: a print stylesheet (no sidebar, one group per section) via the browser.
- **Download CSV**: same rows and filters, columns supplier, product, barcode, stock,
  reorder level, suggested order, unit cost, last delivery date.
- **Start delivery** per supplier group (not for "No supplier yet"): opens New
  delivery with the supplier selected and each item added as a line with quantity =
  suggested order and unit cost = current cost. Nothing is saved until the receiver
  presses Save, exactly as today, so they adjust quantities to what actually arrived.
  Only active suppliers get the button.

### Access
- Restock list, badge, Start delivery: Receiving switch.
- Dashboard panel: Dashboard switch **and** Receiving switch.
- Editing levels: Products switch (product modal).
- No new switch.

## Constraints from the existing system

- Product changes are a migration on `products.Product`; the product add/edit modal is
  `templates/products/product_list.html` (AJAX `ProductForm`), and its stale-edit guard
  must keep working.
- Tenant scoping via `TenantModel` / `.objects`; tests on SQLite with
  `DATABASE_URL= ARCHIVE_DATABASE_URL=` and explicit labels.
- The dev database is now SQLite (`pos_system/db.sqlite3`); migrations must run there.
- Reuse receiving's `LATEST_FIRST` ordering for "last supplier" and "last delivery date".
- The stale-edit guard on the product modal stays as is (it watches stock and cost);
  the new fields are ordinary form fields.

## Left to the builder

- Where the shared rule lives (e.g. `products/stock_levels.py`), names.
- How New delivery receives the pre-fill (query string vs session), as long as it is
  store-scoped, ignores unknown/inactive items, and saves nothing by itself.
- Exact layout and print styling.
