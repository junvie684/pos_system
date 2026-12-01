# Discounts with Manager Approval Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cashiers can discount a line or the whole sale (pesos or percent, with a reason); discounts above the store's limits need a manager PIN; every money figure in SafePOS becomes "after discount"; a Discounts report shows who gave what and who approved it.

**Architecture:** One new stored money column per line (`SaleItem.discount`, `RefundItem.discount`, archive twins) holds the pesos taken off that line, including its share of any whole-sale discount, so every report only subtracts one column. `SaleDiscount` rows record what the cashier entered (reason, given by, approved by). Discount math lives in a pure module (`sales/discounts.py`), PIN logic in `sales/pins.py`; checkout calls both.

**Tech Stack:** Django 6, SQLite in tests, existing TenantModel / tenant_context, inline JS on the till page.

**Spec:** `docs/superpowers/specs/2026-12-01-discounts-design.md` (includes "Settled after the builder check" — binding).

## Global Constraints

- Reasons (code → label): `promo` Promo, `damaged` Damaged item, `near_expiry` Near expiry, `suki` Suki / loyal customer, `price_match` Price match, `other` Other. Note required for `other` ("Add a note for Other."). Note max 200 chars.
- Limits on `Tenant`: `discount_limit_percent` default `10.00`, `discount_limit_amount` default `100.00`. Approval needed iff `D > amount_limit` or `D / G × 100 > percent_limit` (equal is allowed). D = all discounts on the sale, G = gross total.
- PIN: 4–6 digits, hashed (`make_password` / `check_password`), on `UserProfile.discount_pin`. Approvers: `get_user_role(u) in ('manager','admin')`, `u.is_active`, profile in this store, PIN set. A manager/admin ringing up needs no PIN (`approved_by` stays null).
- Lockouts: cashier 5 failed in 5 minutes → "Too many wrong PINs. Try again in N minutes."; manager 10 failed against their PIN in 24 hours → their PIN is cleared.
- Money: `ROUND_HALF_UP`, 2 dp. Server computes everything; browser figures are preview only.
- Held (pending) sales keep no discounts.
- Every money sum = `quantity × unit_price − discount`. Unit counts unchanged.
- Tests (from `pos_system`): `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput`. Always pass labels. Full suite ~20 min.
- Never `git stash` / `git reset` / `git checkout --`. Stage only files you changed. Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Files may be CRLF; keep each file's existing line endings.

## Review Focus

1. Tampered checkout POST (percent 150, negative value, "NaN", discount larger than the line, over the limit with no approver) → refused with a message, nothing saved. Test: Task 4 `test_tampered_discounts_are_refused`.
2. Wrong PIN → nothing saved, cart **and its discounts** come back on the till. Test: Task 4 `test_wrong_pin_keeps_cart_and_discounts`.
3. Whole-sale discount spread over lines with awkward rounding → line discounts sum exactly to the entered amount. Test: Task 2 `test_spread_sums_exactly`.
4. A discounted line refunded in several parts → refunds sum exactly to what was paid. Test: Task 6 `test_partial_refunds_sum_to_paid`.
5. One discounted sale → dashboard tile, P&L, daily report, shift report, analytics all show the same after-discount amount. Test: Task 9 `test_every_report_counts_paid_amount`.

---

### Task 1: Data model

**Files:**
- Modify: `sales/models.py`, `tenants/models.py`, `accounts/models.py`, `archive/models.py`
- Create: `sales/money.py`; migrations in `sales`, `tenants`, `accounts`, `archive` (via `makemigrations`)
- Test: `sales/test_discount_models.py`

**Interfaces:**
- Produces:
  - `sales.models.REASONS` (list of (code, label) above); `SaleDiscount` fields per spec (`sale` related_name `discounts`, `sale_item` null, `kind` choices `amount`/`percent`, `value`, `amount`, `reason`, `note`, `given_by`, `approved_by`, `created_at`); `SaleDiscount.label` property → `"Promo"`, `"Promo 10%"` for percent (value normalised, `10.00` → `10`), `"Other: <note>"` for other.
  - `SaleItem.discount` Decimal(10,2) default 0; `SaleItem.gross` = qty×price; `SaleItem.subtotal` = gross − discount.
  - `Sale.gross_total`, `Sale.discount_total` (properties); `Sale.total` unchanged code (now net via subtotal).
  - `RefundItem.discount` Decimal(10,2) default 0; `RefundItem.subtotal` = qty×price − discount.
  - `DiscountPinAttempt(TenantModel)`: `cashier` FK User SET_NULL null, `manager` FK User SET_NULL null, `succeeded` bool, `pin_cleared` bool default False, `created_at` auto (db_index).
  - `Tenant.discount_limit_percent` Decimal(5,2) default 10.00; `Tenant.discount_limit_amount` Decimal(10,2) default 100.00.
  - `UserProfile.discount_pin` CharField(128, blank).
  - Archive: `ArchivedSaleItem.discount`, `ArchivedRefundItem.discount` (same), their `subtotal` minus discount; `ArchivedSaleDiscount(TenantModel)`: `sale` FK ArchivedSale related_name `discounts`, `sale_item` FK ArchivedSaleItem null, `kind`, `value`, `amount`, `reason`, `note`, `given_by_name`, `approved_by_name` (CharField 150 blank), `created_at` DateTimeField; same `label` property (share the implementation — a small mixin in `sales/models.py`).
  - `sales.money.line_net(prefix='')` → `ExpressionWrapper(F(prefix+'quantity') * F(prefix+'unit_price') - F(prefix+'discount'), output_field=DecimalField(max_digits=14, decimal_places=2))`.

- [ ] **Step 1: Write failing tests** in `sales/test_discount_models.py`:
  - `test_line_subtotal_is_after_discount`: SaleItem qty 2 @ 50.00, discount 15.00 → `gross == 100.00`, `subtotal == 85.00`; sale `total == 85.00`, `gross_total == 100.00`, `discount_total == 15.00`.
  - `test_refund_item_subtotal_subtracts_share`: RefundItem qty 1 @ 50.00 discount 7.50 → `subtotal == 42.50`.
  - `test_line_net_expression`: aggregate `Sum(line_net())` over the item above → `85.00`.
  - `test_store_limit_defaults`: new tenant → `(10.00, 100.00)`.
  - `test_label`: percent 10.00 promo → `"Promo 10%"`; amount other note "bent" → `"Other: bent"`.
  - `test_archived_item_subtotal_subtracts_discount` (databases incl. archive).
- [ ] **Step 2: Run** `... manage.py test sales.test_discount_models --noinput` → FAIL (fields missing).
- [ ] **Step 3: Implement** fields, properties, `sales/money.py`, then `manage.py makemigrations sales tenants accounts archive`. Defaults backfill 0 / limits.
- [ ] **Step 4: Run** the same → PASS; also `manage.py migrate --database=archive` works in tests (archive router).
- [ ] **Step 5: Commit** `feat: discount data model`.

### Task 2: Discount math

**Files:** Create `sales/discounts.py`; Test `sales/test_discount_math.py`

**Interfaces:**
- Produces:
  - `class DiscountError(Exception)` — message shown to the cashier.
  - `@dataclass(frozen=True) DiscountInput(kind: str, value: Decimal, reason: str, note: str)`.
  - `parse_discount(post, prefix: str) -> DiscountInput | None` — reads `<prefix>disc_kind`, `<prefix>disc_value`, `<prefix>disc_reason`, `<prefix>disc_note`. Blank kind or value → None. Errors (exact messages): bad kind / unparsable / NaN / ≤ 0 → `"Enter a discount above zero."`; percent > 100 → `"A discount can't be more than 100%."`; unknown reason → `"Pick a reason for the discount."`; other without note → `"Add a note for Other."`. Note stripped, cut to 200.
  - `@dataclass Computed(line_own: list[Decimal], sale_amount: Decimal, line_total: list[Decimal], total: Decimal)` — `line_total[i]` = own + spread share; `total` = sum.
  - `compute(grosses: list[Decimal], line_inputs: list[DiscountInput|None], sale_input: DiscountInput|None) -> Computed`. Rules per spec "money rules" 1–3: line first (amount > gross → `DiscountError(f"The discount on line {i+1} is more than the line.")`), whole-sale on the remaining total (amount > remaining → `"The discount is more than the sale total."`), spread proportional to each line's after-line-discount amount, remainder to the largest (ties: lowest index); lines at ₱0 get no share.
  - `needs_approval(total_discount: Decimal, gross: Decimal, tenant) -> bool` (gross 0 → False when discount 0).
- [ ] **Step 1: Failing tests** (exact values):
  - `test_line_percent_rounds_half_up`: gross 33.35, 10% → line_own `3.34` (3.335 → 3.34).
  - `test_line_amount_more_than_line_refused`: gross 20.00, amount 25 → DiscountError "The discount on line 1 is more than the line."
  - `test_sale_percent_applies_after_line_discounts`: grosses [100.00, 50.00], line 0 amount 10 → remaining 140; sale 10% → sale_amount 14.00; total 24.00.
  - `test_spread_sums_exactly`: grosses [10.00, 10.00, 10.00], sale amount 10.00 → spread [3.34, 3.33, 3.33] (remainder to first of the ties), line_total sums to 10.00.
  - `test_free_line_allowed`: 100% on gross 12.00 → line_own 12.00.
  - `test_parse_errors`: each message above, via a dict POST.
  - `test_needs_approval_edges`: tenant defaults; (100.00 of 2000) → False; (100.01 of 2000) → True; (10.00 of 100) → False; (10.01 of 100) → True; (0 of 0) → False.
- [ ] **Step 2: Run** `sales.test_discount_math` → FAIL (module missing).
- [ ] **Step 3: Implement** `sales/discounts.py`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: discount math`.

### Task 3: Manager PINs, lockouts, settings pages

**Files:**
- Create: `sales/pins.py`, `sales/views_discounts.py`, `templates/sales/discount_settings.html`, `templates/sales/my_pin.html`
- Modify: `sales/urls.py`, `tenants/store_users.py` + `templates/partials/store_users_modals.html` (admin "Clear discount PIN" checkbox on edit), `templates/base.html` (links: "Discount settings" for managers/admins near store-management items; "My discount PIN" in the account area for managers/admins)
- Test: `sales/test_pins.py`

**Interfaces:**
- Produces (`sales/pins.py`):
  - `class ApprovalError(Exception)`.
  - `approvers(tenant_id) -> list[User]` — rule in Global Constraints, ordered by full name/username.
  - `set_pin(profile, raw: str) -> None` — validates `^\d{4,6}$` else `ValueError("Use 4 to 6 digits.")`.
  - `clear_pin(profile) -> None`.
  - `verify_approval(*, cashier, manager_id, pin: str, tenant_id) -> User` — order: cashier lockout check → `ApprovalError("Too many wrong PINs. Try again in N minutes.")` (N = minutes until the oldest of the last 5 failures is 5 min old, rounded up, min 1); manager not an approver → `ApprovalError("Pick a manager.")`; wrong PIN → write failed `DiscountPinAttempt`; if that manager now has ≥10 failures in 24 h, clear their PIN and set `pin_cleared=True` on this row; raise `ApprovalError("Wrong PIN.")`. Right PIN → write succeeded attempt, return the manager. Attempt rows are written with `transaction.atomic()` on their own and the function is always called **outside** the checkout transaction.
- URLs (namespace `sales`): `discounts/settings/` → `discount_settings` (`manager_or_admin_required`): form with two fields, percent 0–100, amount ≥ 0, max 2 dp; success message "Discount limits saved." `discounts/pin/` → `my_pin` (staff/superuser only, else redirect with message): fields `current_password`, `pin`, `pin_again`; mismatch "The two PINs don't match."; wrong password "Your password is wrong."; success "Discount PIN saved."
- [ ] **Step 1: Failing tests:** `test_set_pin_hashes_and_validates`; `test_approvers_are_store_managers_with_pin` (cashier excluded, other store's manager excluded, inactive excluded, manager without PIN excluded); `test_verify_right_pin_logs_success`; `test_wrong_pin_logs_and_raises`; `test_cashier_lockout_after_five` (5 failures → 6th try with the right PIN still raises "Too many wrong PINs. Try again in 5 minutes."); `test_manager_pin_cleared_after_ten_in_a_day` (two cashiers, 10 total failures → PIN empty, last row `pin_cleared`); `test_settings_page_saves_limits_and_rejects_bad` (percent 101 rejected; cashier gets redirected); `test_my_pin_page` (manager sets; cashier refused); `test_admin_can_clear_pin_from_user_edit`.
- [ ] **Step 2: Run** `sales.test_pins` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; also `tenants accounts` test labels still pass.
- [ ] **Step 5: Commit** `feat: manager discount PINs and limits`.

### Task 4: Checkout records discounts

**Files:** Modify `sales/views.py` (`_checkout`, `_pop_preserved`/`PRESERVED_KEYS`, `_pos_screen_context`); Test `sales/test_discount_checkout.py`

**Interfaces:**
- Consumes: Task 2 `parse_discount`, `compute`, `needs_approval`, `DiscountError`; Task 3 `verify_approval`, `approvers`, `ApprovalError`; Task 1 models.
- POST fields: per line `items-N-disc_kind|disc_value|disc_reason|disc_note`; sale `sale_disc_kind|sale_disc_value|sale_disc_reason|sale_disc_note`; `approver` (user id), `approver_pin`.
- Produces for Task 5: preserved cart lines carry `disc_kind`, `disc_value`, `disc_reason`, `disc_note` when set; session key `preserved_sale_discount` → dict of the same four or None (added to `PRESERVED_KEYS`); `_pos_screen_context` adds `discount_limits` = `{'percent': str, 'amount': str}`, `approvers` = `[{'id', 'name'}]`, `reasons` = REASONS, `user_can_self_approve` bool.
- Behaviour:
  - Parse line discounts per posted line before merge; two posted lines of the same product+unit that both carry a discount → fail `"A product is in the cart twice with discounts. Remove one line."`.
  - `status == 'pending'`: discounts ignored entirely.
  - Pre-transaction: compute with current prices; on `DiscountError` fail with its message (cart preserved). If approval needed and user role is cashier: if `approver` blank → fail `"This discount needs a manager's PIN."`; else `verify_approval(...)` (outside the transaction); on `ApprovalError` fail with its message.
  - Inside the transaction (after locks): recompute from the locked prices; if approval is now needed and no approver was verified (and not self-approving) → `CheckoutError("Prices changed. Check the discount and try again.")`. Write `SaleItem.discount = line_total[i]`, one `SaleDiscount` per entered discount (`given_by` = request.user, `approved_by` = verified manager or None), `total` = gross − discount for `_settle_payment`.
  - Idempotent replay unchanged (returns before any PIN work).
- [ ] **Step 1: Failing tests** (client POSTs as in `sales/tests.py` checkout tests): `test_small_discount_needs_no_pin` (cashier, 5% promo on ₱100 → SaleItem.discount 5.00, SaleDiscount approved_by None, change computed on 95.00); `test_over_limit_without_approver_refused`; `test_over_limit_with_right_pin_records_approver`; `test_wrong_pin_keeps_cart_and_discounts` (no Sale, `preserved_cart[0]['disc_value'] == '20'`, `preserved_sale_discount` kept, message "Wrong PIN."); `test_manager_rings_up_without_pin`; `test_whole_sale_discount_spread_into_lines`; `test_held_sale_drops_discounts`; `test_tampered_discounts_are_refused` (percent 150, value -5, "NaN", amount larger than line, over-limit with approver id of a cashier → each: no sale created); `test_replay_returns_existing_sale_without_pin`; `test_screen_context_has_limits_and_approvers`.
- [ ] **Step 2: Run** `sales.test_discount_checkout` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; then `sales` label (existing checkout tests) → PASS.
- [ ] **Step 5: Commit** `feat: checkout records discounts with approval`.

### Task 5: Till UI

**Files:** Modify `templates/sales/create_sale.html`; Test `sales/test_discount_checkout.py` (render assertions only)

**Interfaces:** Consumes Task 4 context and POST field names.
- Cart line: a "Discount" button per line; footer "Discount sale" button. One shared panel (dialog, keyboard-accessible, same style as the unit picker): ₱ / % toggle, value, reason `<select>` from `reasons`, note (shown for Other), "Apply", "Remove". Line shows `Less: <label> −₱x.xx` under it; totals show Subtotal, Discount, Total. Preview math mirrors Task 2 (line first, then sale, spread not shown).
- Changing quantity keeps the line's discount; a peso discount bigger than the new line total is shown in red and Pay is blocked until fixed.
- At Pay, if the preview total discount crosses either limit and `user_can_self_approve` is false: approval panel — manager `<select>` from `approvers` + PIN field (`inputmode="numeric"`, `autocomplete="off"`, masked); if `approvers` is empty show "No manager has set a discount PIN yet. Lower the discount to continue." and block Pay.
- "Hold sale" with any discount: confirm "Discounts aren't kept on hold. Hold anyway?"
- `buildItemFields` posts the Task 4 fields; preserved cart / `preserved_sale_discount` restore discounts after a failed checkout.
- [ ] **Step 1: Failing test** `test_till_renders_discount_controls`: GET `/new/` contains `id="discount-panel"`, `id="approval-panel"`, each reason label, and the limits as `data-limit-percent="10.00"` / `data-limit-amount="100.00"`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS; run the dev server and click through: line discount, sale discount, over-limit approval, wrong PIN, hold. Note in the report what was clicked.
- [ ] **Step 5: Commit** `feat: discount and approval panels on the till`.

### Task 6: Refunds pay back what was paid

**Files:** Modify `sales/views.py` (`refund_sale`), `templates/sales/refund_confirm.html`; Test `sales/test_discount_refunds.py`

**Interfaces:** Produces `sales.discounts.refund_share(item_discount: Decimal, item_qty: int, already_refunded_qty: int, already_refunded_discount: Decimal, qty: int) -> Decimal` — `round(item_discount × qty / item_qty, 2)`, except when `already_refunded_qty + qty == item_qty` → `item_discount − already_refunded_discount`.
- Refund view: sets `RefundItem.discount`; success message amount and `left_total` are after discount; screen shows "Paid per unit" = `(gross − discount) / qty` (2 dp) per line.
- [ ] **Step 1: Failing tests:** `test_refund_share_math` (discount 10.00 over 3: 1 → 3.33, then 1 → 3.33, then last 1 → 3.34); `test_partial_refunds_sum_to_paid` (line 3 @ 50.00 discount 10.00 refunded 1+1+1 → refund subtotals sum 140.00 == line subtotal); `test_refund_screen_shows_paid_price`.
- [ ] **Step 2: Run** `sales.test_discount_refunds` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: refunds return the discounted amount`.

### Task 7: Receipt

**Files:** Modify `sales/views.py` (`receipt`), `templates/sales/receipt.html`; Test `sales/test_discount_receipt.py`

- Line shows gross; under a discounted line `Less: <label> −₱x.xx` (its own discount, not the spread). Whole-sale discount: `Less: <label> (whole sale) −₱x.xx` above the total. `Total discount ₱x.xx` when any. VAT from `sale.total` (net). Prefetch `discounts`.
- [ ] **Step 1: Failing tests:** `test_receipt_shows_line_and_sale_discounts` (contains "Less: Damaged item", "(whole sale)", "Total discount", and the net total); `test_receipt_without_discount_unchanged` (no "Less:").
- [ ] **Step 2–4:** run `sales.test_discount_receipt` FAIL → implement → PASS.
- [ ] **Step 5: Commit** `feat: discounts on the receipt`.

### Task 8: Archive keeps discounts

**Files:** Modify `archive/services.py` (`_copy`, `_copy_refunds`), `archive/views.py`, archived receipt template (the one `archive/views.py` renders); Test `archive/test_discounts.py`

- Copy `discount` onto archived items/refund items; copy each `SaleDiscount` to `ArchivedSaleDiscount` in the same batch (map `sale_item` to the new archived item; names via the same username snapshot the archive uses for cashiers). `ArchivedSale.total` and `ArchivedRefund.total` are already copied from the (now net) properties — assert it.
- [ ] **Step 1: Failing tests:** `test_archiving_copies_discounts` (archived item discount, ArchivedSaleDiscount label/approver name, ArchivedSale.total net); `test_archived_receipt_shows_discount`.
- [ ] **Step 2–4:** `archive.test_discounts` FAIL → implement → PASS; then `archive` label PASS.
- [ ] **Step 5: Commit** `feat: archive keeps discounts`.

### Task 9: Every report counts what was paid

**Files:** Modify `reports/ledger.py`, `reports/pnl.py`, `reports/tiles.py`, `reports/performance.py` (`_lines` adds `discount`; `Totals.add(qty, base, price, discount)`), `reports/trends.py`, `reports/charts.py`, `reports/views.py` (shift report), `templates/reports/shift_report.html`, `templates/sales/pnl.html`, `products/figures.py`, `products/views.py`, `sales/views.py` (the three `Sum(F('quantity') * F('unit_price'))` sites); Test `reports/test_discounts.py`

**Interfaces:** Consumes `sales.money.line_net(prefix)`; archive item queries use the same helper (same field names).
- Replace every `Sum(F('quantity') * F('unit_price'))` (sales and refund items, main and archive) with `Sum(line_net())`. Python-side revenue sums subtract `discount`.
- `reports.ledger.discounts_given(start, end) -> Decimal` — sum of `SaleDiscount.amount` on sales made in the range (main + archive, same mid-move dedupe as `sales_made`); also a count.
- Shift report: "Discounts" row (count, ₱) beside refunds, for the same cashier filter. P&L: "Discounts given" info line (not subtracted again).
- [ ] **Step 1: Failing tests:** `test_every_report_counts_paid_amount` — one sale qty 2 @ 50.00 with a 20.00 discount today: dashboard Today tile `sales == 80.00`; P&L revenue 80.00; daily report net 80.00; shift report total 80.00 and Discounts row ₱20.00; analytics performance revenue 80.00; product figures revenue 80.00. `test_refund_of_discounted_sale_nets_to_zero` (full refund → net 0.00 everywhere, Discounts given still 20.00). `test_archived_discount_counted` (archive the sale; P&L still 80.00).
- [ ] **Step 2: Run** `reports.test_discounts` → FAIL.
- [ ] **Step 3: Implement** (grep `unit_price'))` must return no sales/refund money sums afterwards).
- [ ] **Step 4: Run** `reports products sales archive` labels → PASS.
- [ ] **Step 5: Commit** `feat: reports count money after discount`.

### Task 10: Discounts report

**Files:** Create `reports/discounts.py`, `templates/reports/discounts.html`; Modify `reports/urls.py` (`discounts/` → `discounts`), `reports/views.py`, `templates/base.html` (Reports section link "Discounts", for `can_access_reports`); Test `reports/test_discount_report.py`

**Interfaces:**
- `reports.discounts.discount_rows(start, end, cashier_id=None, reason=None) -> (rows, archive_unavailable)` — each row: `when`, `or_display`, `cashier`, `item` (product name or "Whole sale"), `reason_label`, `note`, `amount`, `approved_by` (name or ""), `refund_state` ("", "Part refunded", "Refunded"); newest first; main + archive.
- `failed_attempts(start, end) -> list` of `DiscountPinAttempt` (succeeded False) with cashier, manager, `pin_cleared`.
- View `feature_required('can_access_reports')`: GET `from`, `to` (default today), `cashier`, `reason`; totals by reason and by cashier at the top; `?export=csv` → columns `Date, Time, OR, Cashier, Item, Reason, Note, Amount, Approved by, Refund`. Failed-attempts table below ("PIN cleared" badge).
- [ ] **Step 1: Failing tests:** `test_report_lists_discounts_with_approver_and_totals`; `test_filters_by_cashier_and_reason`; `test_csv_export_columns`; `test_failed_attempts_listed`; `test_cashier_without_reports_access_redirected`; `test_includes_archived`.
- [ ] **Step 2–4:** `reports.test_discount_report` FAIL → implement → PASS.
- [ ] **Step 5: Commit** `feat: discounts report`.

### Task 11: Whole-suite check

- [ ] Run the full suite from `pos_system` with all app labels (`accounts archive customers price_checker products receiving reports sales stock tenants`) → OK. Run `manage.py migrate` and `manage.py migrate --database=archive` on the dev SQLite DBs. No commit unless something needed fixing.
