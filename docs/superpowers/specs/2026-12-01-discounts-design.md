# Discounts with manager approval — design

Date: 2026-12-01
Status: draft for approval
First of three compliance features, in order: **discounts** → Senior Citizen / PWD discount → BIR receipts and X/Z readings. SC/PWD will reuse this feature's discount records, so the model below must leave room for it (see "Room for SC/PWD").

## Why

Stores give discounts every day (promos, dented cans, near-expiry goods, a suki) but SafePOS has no way to record one. Today the cashier either changes the product price by hand (wrong for every later sale) or gives the money back from the drawer (invisible). The owner wants:

- every peso given away recorded, with a reason and who gave it;
- small discounts fast, at the counter, without bothering anyone;
- big discounts only with a manager's say-so, on the spot;
- a report that makes a cashier who discounts too often stand out.

Success: a manager can open one report and see, for any date range, every discount, its reason, who gave it and who approved it; and all sales figures (dashboard, P&L, analytics, shift report) count what customers actually paid.

## Goals

1. Discount **one line** or the **whole sale**, as a **peso amount** or a **percent**.
2. Every discount carries a **reason** from a fixed list.
3. A cashier can give discounts alone up to the store's **limits**; above them the till asks for a **manager's PIN**.
4. Discounts are stored with the sale: amount, reason, given by, approved by.
5. Receipt shows each discount as its own line.
6. A **Discounts report** (screen + CSV).
7. Every money figure in the system becomes **after discount**. Units are unaffected.

## Non-goals

- Automatic promos (buy 2 get 1, bundles, happy hour, scheduled price drops).
- Coupons or vouchers.
- Per-cashier limits (one pair of limits per store).
- Senior Citizen / PWD (next feature; it builds on this).
- Changing a product's normal price or stock. A discount never touches either.

## Anti-goals (would make it a failure even if it works)

- A discount that silently changes reports' unit counts, stock, or the product price.
- A way to give a large discount without a recorded approver (e.g. splitting one big discount into several small ones).
- Sales totals that disagree between the receipt, the dashboard, the P&L and the shift report.
- A slower till for the 95% of sales that have no discount.

## Decisions the user made

- Line and whole-sale discounts; peso or percent. (recommended, accepted)
- Reason required, from: **Promo, Damaged item, Near expiry, Suki / loyal customer, Price match, Other** (Other requires a note). (accepted)
- Approval: manager PIN at the till; the cashier stays logged in. PIN is 4–6 digits, separate from the password. A manager or admin ringing up the sale needs no PIN. (accepted)
- Limits: **both** a percent limit (default **10%**) and a peso limit (default **₱100.00**) per sale; the PIN is needed when **either** is crossed. All discounts on one sale are added up before checking. Peso limit ₱0 means every discount needs a PIN. Set per store by a manager or admin. (accepted)
- Refunds pay back what the customer actually paid, not the full price. (accepted)
- 5 wrong PIN tries locks discount approval for that cashier for 5 minutes; every failed try is logged. (accepted)
- Shift report and P&L show discounts as their own line; sales figures are after discount. (accepted)
- No automatic promos in this feature. (accepted)

## How it works

### Data

**`sales.SaleDiscount`** (TenantModel) — one row per discount the cashier entered:

| field | notes |
|---|---|
| `sale` | FK Sale, CASCADE, related_name `discounts` |
| `sale_item` | FK SaleItem, null = whole-sale discount |
| `kind` | `amount` or `percent` |
| `value` | Decimal(10,2): pesos, or percent 0.01–100 |
| `amount` | Decimal(10,2): the pesos it actually took off (server-computed) |
| `reason` | choice: `promo`, `damaged`, `near_expiry`, `suki`, `price_match`, `other` |
| `note` | CharField(200), blank; required when reason = other |
| `given_by` | FK User (the cashier on the sale), SET_NULL |
| `approved_by` | FK User, SET_NULL, null = no approval needed |
| `created_at` | auto |

**`SaleItem.discount`** Decimal(10,2), default 0 — the total pesos taken off this line, **including its share of any whole-sale discount**. This is the one number every report subtracts, so reports never need to know where a discount came from.

- `SaleItem.subtotal` becomes `quantity × unit_price − discount` (what the customer paid for the line). Add `SaleItem.gross` = `quantity × unit_price`.
- `Sale.total` stays the sum of line subtotals, so it is automatically after discount. Add `Sale.gross_total` and `Sale.discount_total`.

**`RefundItem.discount`** Decimal(10,2), default 0 — the share of the line's discount that goes with the refunded quantity. `RefundItem.subtotal` becomes `quantity × unit_price − discount`.

**Archive**: `ArchivedSaleItem.discount`, `ArchivedRefundItem.discount` (same meaning), and an `ArchivedSaleDiscount` copy of `SaleDiscount` (with user names snapshotted as text, like the archive does for cashiers), so the Discounts report and old receipts still work after archiving.

**Store limits** on `Tenant`: `discount_limit_percent` Decimal(5,2) default 10.00; `discount_limit_amount` Decimal(10,2) default 100.00.

**PIN** on `UserProfile`: `discount_pin` CharField(128), blank — stored **hashed** with Django's `make_password`, checked with `check_password`. Only staff (manager) and superuser (admin) users may have one.

**`sales.DiscountPinAttempt`** (TenantModel): `cashier` FK User, `manager` FK User (the one picked), `succeeded` bool, `created_at`. Used for the lockout and as the audit log of failures.

### The money rules (server is the only authority)

1. **Line discounts first.** Percent: `round(gross × value / 100, 2)`. Amount: `value`. Capped so the line can't go below ₱0.00 (a discount larger than the line is refused with a message, not silently capped).
2. **Whole-sale discount second**, applied to the total after line discounts. Percent of that total, or an amount no larger than it.
3. **Spreading a whole-sale discount over lines**: in proportion to each line's after-line-discount amount, rounded to centavos; the rounding remainder goes to the largest line (ties: lowest line order). The spread amounts are added into each `SaleItem.discount`. Sum of line discounts always equals the sum of `SaleDiscount.amount` exactly.
4. At most one discount per line and one whole-sale discount per sale.
5. Rounding: all money `ROUND_HALF_UP` to 2 dp.
6. **Limit check**: `D = sum of all discount amounts`, `G = gross total`. Approval needed if `D > discount_limit_amount` or `D / G × 100 > discount_limit_percent`. Equal to the limit is allowed without a PIN.
7. Cash tendered / change are computed on the after-discount total.

### At the till

- Each cart line gets a small "Discount" action; the cart footer gets "Discount sale". Both open the same small panel: peso / percent toggle, value, reason (required), note (required for Other). The cart shows the discount under the line ("Less: Damaged item −₱5.00") and the new total live.
- A discount can be removed before payment.
- The till previews whether approval is needed (it knows the store's limits). When needed, at **Pay** it shows the approval panel: pick the manager from a list of the store's active managers/admins who have a PIN set, type their PIN. The PIN is sent with the checkout request; the server re-checks everything.
- Wrong PIN: checkout is refused, nothing saved, cart kept, message "Wrong PIN." A `DiscountPinAttempt` row is written (in its own transaction so it survives the rolled-back checkout).
- Lockout: 5 failed attempts by that cashier in the last 5 minutes → the till refuses discount approval with "Too many wrong PINs. Try again in N minutes." (Sales without a discount over the limit still go through.)
- If no manager in the store has a PIN, the approval panel says so ("No manager has set a discount PIN yet") and the cashier must lower the discount.
- A manager or admin logged in at the till: no approval panel; `approved_by` stays empty because `given_by` is the manager.
- Held (pending) sales do **not** keep discounts. Holding keeps the lines; discounts are re-entered on resume. (Approval belongs to the moment of payment.)

### Refunds

- Refund screen shows, per line, the price actually paid per unit.
- Refunding `q` of a line's `n` units gives back `quantity × unit_price − share`, where `share = round(line.discount × q / n, 2)`; the refund that brings a line's refunded quantity to `n` takes the exact remainder of the line's discount instead, so a fully refunded line returns exactly what was paid.
- Restocking is unchanged (by base quantity).

### Receipt

- Each discounted line shows its gross amount and, under it, `Less: <reason> −₱x.xx` (for a percent: `Less: Promo 10% −₱x.xx`).
- A whole-sale discount shows as one line above the total: `Less: Suki (whole sale) −₱x.xx`. The per-line spread is not printed.
- Shows `Total discount ₱x.xx` when there is any discount.
- The existing VAT breakdown is computed from the after-discount total (it already uses `sale.total`).
- Archived receipts show the same.

### Reports — every money figure becomes after discount

Every place that sums `quantity × unit_price` for sales or refunds subtracts `discount` (same for archive tables). Known places: `reports/ledger.py`, `reports/pnl.py`, `reports/tiles.py`, `reports/performance.py`, `reports/charts.py`, `reports/trends.py`, `products/figures.py`, `products/views.py`, `sales/views.py`, `archive/*`. A test per report proves a discounted sale counts at what was paid. Unit counts are unchanged.

- **Shift report**: a "Discounts" line (count and total) next to refunds; sales are after discount.
- **P&L**: sales are after discount; add a "Discounts given" line shown for information (not subtracted twice).
- **Discounts report** (new, under Reports, for users with `can_access_reports`): date range (default today), filters for cashier and reason; table of date/time, OR number, cashier, item or "Whole sale", reason, note, amount, approved by; totals by reason and by cashier at the top; CSV export; includes archived sales. Failed PIN attempts are listed in a second, smaller table (time, cashier, manager picked).

### Settings and PINs

- **Discount settings** page (managers and admins of the store): the two limits, with plain help text ("Discounts above either limit need a manager's PIN"). Validation: percent 0–100, amount ≥ 0.
- **My discount PIN** page for a logged-in manager/admin: set or change own PIN (enter twice; 4–6 digits; current password required to change). Admin can **clear** any user's PIN from the user edit page (cannot read or set it).
- If a user stops being a manager, their PIN no longer works (checked by role at approval time).

### Access

- Giving discounts: any user who can ring up sales.
- Approving: active staff/superuser of **this** store with a PIN.
- Discount settings: `manager_or_admin_required`.
- Discounts report: `feature_required('can_access_reports')`.

### Room for SC/PWD (next feature)

`SaleDiscount.reason` is a choice field; SC/PWD will add its own reasons and extra fields (ID number, name) in a later migration. The per-line `discount` column and the "all money is after discount" rule are what SC/PWD needs. Nothing here may assume VAT is always 12%-inclusive on the discounted amount beyond what the receipt does today.

## Constraints

- Django 6, existing multi-store `TenantModel` rules; every new query scoped to the store.
- Server computes all money; the browser's figures are only a preview.
- Checkout stays one transaction with products locked in pk order, as today; discounts are written inside it.
- Inline scripts are fine (current CSP); follow the till's existing look.
- Tests run on SQLite: `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput` from `pos_system`.

## Settled after the builder check (Claude's calls unless marked)

1. **Stored vs computed.** `SaleItem.discount`, `RefundItem.discount` (and their archive twins) are the only new stored money columns on existing tables. `SaleItem.subtotal`, `SaleItem.gross`, `RefundItem.subtotal`, `Sale.total`, `Sale.gross_total`, `Sale.discount_total` are Python properties. SQL reports aggregate `Sum(quantity × unit_price) − Sum(discount)`. Backfill: `discount = 0`.
2. **Discounts and refunds in reports.** "Discounts given" (Discounts report, shift report line, P&L info line) counts discounts **on sales made in the period, by sale date, regardless of later refunds** — a discount was given even if the goods came back. Sales and refunds figures are both after discount, so net sales stay consistent everywhere. The Discounts report marks a row "refunded" / "part refunded" when its sale has refunds.
3. **Who is a manager.** Exactly `accounts.decorators.get_user_role(user) in ('manager', 'admin')` (staff or superuser), active, with a profile in **this** store, checked at checkout time. The approval list shows those users who have a PIN set. The no-PIN shortcut applies when the logged-in user's role is manager or admin. A cashier can't pick themselves (they aren't in the list).
4. **₱0 lines and sales.** A 100% line discount (a freebie) is allowed; a sale whose total becomes ₱0.00 is allowed. Both always exceed the percent limit, so a cashier always needs a PIN. A ₱0 sale still gets an OR number; cash tendered may be 0.
5. **Idempotent retry.** If the checkout's idempotency key already maps to a completed sale, that sale is returned as today, with no PIN re-check and no attempt row. Failed attempts are each logged and counted.
6. **Archive.** In scope. The archive job copies `SaleDiscount` rows to `ArchivedSaleDiscount` alongside the sale's items, in the same way and the same run as it copies items today, with given-by and approved-by names snapshotted as text. Rows archived before this feature have `discount = 0` and no discount rows.
7. **PIN guessing (security call).** Two locks: (a) per cashier, 5 failed tries in 5 minutes locks that cashier out of approval for 5 minutes; (b) per manager, 10 failed tries against that manager's PIN within 24 hours **clears that manager's PIN**. The manager must set a new one, and the Discounts report's failed-attempts table shows it happened. This caps guessing a 4–6 digit PIN no matter how many cashiers try.
8. **Profit.** Revenue is after discount while `unit_cost` is unchanged, so profit and margin fall by the discount. That's intended.
9. **Limit base.** G is the gross total of the cart being paid at checkout (held sales carry no discounts, so there is nothing earlier to count).

## Left to the builder

- Exact layout of the discount and approval panels within the till's existing style.
- Report page layout, within the existing Reports style.
- Migration names and order; backfill is `discount = 0` everywhere.
- Where the Discount settings and My PIN links sit in the sidebar / account menu.
