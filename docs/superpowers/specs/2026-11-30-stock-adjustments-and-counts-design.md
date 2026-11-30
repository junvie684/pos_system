# Stock Adjustments and Counts: Design

Date: 2026-11-30
Status: draft, awaiting owner approval
Builds on: `2026-11-30-stock-receiving-design.md` (same patterns: no editing, manager voids, one transaction with locked product rows).

## Intent

Stock in the system drifts from what's on the shelf: items get damaged, expire, or go
missing, and today the only fix is hand-editing a product's stock number, which leaves
no record of why. This feature gives the store two things:

1. **Adjustments:** log lost stock (damaged, expired, missing, other) with a reason,
   taking it off stock and recording who, when and what it cost.
2. **Counts:** count a section of the shelf, compare counted vs expected, and have a
   manager apply the differences, so the system matches reality with a trail.

The owner asked for recommendations and accepted them unchanged ("no missing"). So,
apart from the request itself (log damaged/expired/missing items; compare with a
physical count), every decision below is **Claude's call**, accepted by the owner.

## Goals

- Log a loss: product, quantity, reason, note. Stock goes down immediately.
- Each loss valued at the product's cost at that moment; totals by reason and period.
- Count one section at a time (one or more categories, or hand-picked products),
  any time; whole store = all categories.
- Count screen shows expected vs counted and the difference per item; uncounted items
  are clearly marked and are never changed.
- A manager reviews and applies a finished count; each non-zero difference becomes an
  adjustment with reason "Count correction".
- Sales during a count don't distort it: each line remembers the expected stock at
  the moment it was counted, and applying uses only the difference.
- Stockmen can log losses and do counts; only managers/admins apply counts and void.

## Non-goals

- Losses changing the profit/P&L reports.
- Scheduled or recurring counts; count reminders.
- Moving stock between stores/branches.
- Turning "not restocked" refunds into damage entries automatically.
- Removing the hand edit of stock on the product form (stays; the stale-edit guard
  from receiving still protects it).

## Anti-goals

- A stock change with no record of who, why and when.
- An uncounted item silently set to zero.
- A count that undoes sales made while counting.
- A stockman able to make missing stock disappear without a manager seeing it.
- Stock going below zero.

## Decisions (Claude's calls, accepted)

### Adjustments
- Fields: product, `quantity_change` (signed whole number: losses are negative, count
  corrections either sign), reason (`damaged`, `expired`, `missing`, `other`,
  `count` = "Count correction"), note (optional; **required for `other`**), unit cost
  snapshot (product cost at that moment, may be empty), recorded by/at, void fields
  (voided at/by, reason), and for count corrections a link to the count.
- Logging a loss: quantity ≥ 1; refused if it exceeds current stock
  ("Only 3 in stock."). One product per entry; the "Log loss" screen can take several
  lines and saves them all or none (same scan/search behaviour as New delivery).
- Saving: one transaction, product rows locked, stock decreased.
- **No approval step.** A stockman's loss changes stock immediately; "a manager seeing
  it" means it is in the Losses history (with who logged it) where a manager can void
  it. (Owner accepted "saving takes the quantity off stock right away".)
- Losses can be logged against **inactive** products too, as long as they have stock:
  discontinued items are often exactly the expired or damaged ones. The stock lookup
  endpoint therefore returns inactive products with stock > 0 (marked "Inactive"),
  unlike receiving's lookup.
- Value = |quantity_change| × unit cost snapshot. Entries without a cost show "—" and
  are counted separately ("3 items without a cost").
- **Losses and gains are totalled separately, never netted.** "Lost" = all negative
  changes (damaged, expired, missing, other, and count shortfalls). "Found" = positive
  count corrections. Totals by reason show lost items/value; count corrections show
  both "short" and "over" figures. The Counts list shows short value and over value
  per count, not a single net number.
- No editing. Managers/admins void with a reason: the stock change is reversed. Void is
  blocked if reversing would push stock below zero (a positive correction whose units
  were since sold): "Can't void: Soap: only 2 in stock, needs 5." Voided entries stay
  visible, marked Voided, and are excluded from totals.

### Counts
- A manager or stockman starts a count by choosing categories (one or many,
  "Uncategorized" as its own choice, or "All") and/or individual products. The count
  gets a name (default "Count – <categories> – <date>") and lists the chosen products
  that are **active, or inactive with stock > 0**. "All" means every such product,
  including uncategorized ones.
- A product can be on only one open count at a time; starting a count that overlaps
  an open one is refused, naming that count.
- Count screen: scan or search jumps to the item's line; type the counted number
  (whole number ≥ 0). Entering a number records `expected` = the product's stock at
  that moment, plus who counted and when. Re-entering overwrites both. A line can be
  cleared back to "not counted".
- Lines show: product, expected, counted, difference (red when short, green when
  over), or "Not counted". Filters: all / not counted / differences only.
  Progress shown ("42 of 60 counted").
- Statuses: **Open** → **Applied** or **Cancelled**. Open counts can be edited by
  anyone with the switch. Cancel: managers/admins, or the person who started it.
- **Apply** (managers/admins): a review page lists every counted line with a non-zero
  difference and its value at current cost, plus how many lines weren't counted (left
  unchanged). Applying, in one transaction with locked rows: for each counted line,
  `difference = counted − expected`; the applied change is `max(difference,
  −current_stock)` so stock never goes below zero; create a "Count correction"
  adjustment for each non-zero applied change; mark the count Applied with who/when.
  If an applied change was clipped, its adjustment note says so
  ("Clipped: counted 5, expected 12, only 3 in stock").
- Applied and cancelled counts are read-only and stay in the list.

### Pages
New sidebar entry **Stock** (switch-gated), with tabs:
- **Losses:** history of adjustments, newest first; filters reason, product, date range;
  totals for the filtered period (items and value) by reason; "Log loss" button.
  Count corrections appear here too (reason filter can hide them).
- **Log loss:** the multi-line entry screen described above.
- **Counts:** list (name, status, created by/at, progress, total difference value);
  "Start a count"; each count opens the count screen or, once applied, its result.
Product history page gains an **Adjustments** section next to Deliveries (latest 20).

### Access
- New switch `can_access_stock` ("Stock counts") following the receiving switch
  pattern; default on for manager/admin with a backfill migration.
- Switch: log losses, start/do counts, see history.
- Manager/admin role additionally: apply counts, void adjustments, cancel any count.

## Constraints from the existing system

- New models extend `TenantModel`; views use `.objects`; services use
  `all_objects.filter(tenant_id=…)` and lock products with `select_for_update()`
  ordered by pk.
- `Product.stock` is a `PositiveIntegerField` (and sales enforce stock ≥ 0).
- Product FKs `on_delete=PROTECT`; store deletion (`tenants/admin_views.delete_store`)
  must delete adjustments and counts before products.
- Reuse what receiving built where it fits: product lookup endpoint pattern, scan/search
  screen behaviour, `parse_pk`, tab bar style, `LATEST_FIRST`-style ordering.
- Tests run on SQLite with `DATABASE_URL= ARCHIVE_DATABASE_URL=` (see receiving plan).

## Left to the builder

- App name (`stock` suggested), model/field/URL names.
- Exact layout within the existing design language.
- Pagination size; whether "Log loss" from the product list is a link or a modal.
