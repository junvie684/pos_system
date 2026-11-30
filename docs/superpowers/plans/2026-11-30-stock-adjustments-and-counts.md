# Stock Adjustments and Counts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Log lost stock (damaged, expired, missing, other) and run section-by-section physical counts whose differences a manager applies, so every stock change has a reason and a trail.

**Architecture:** A new Django app `stock` with `StockAdjustment`, `StockCount`, `StockCountLine` (all `TenantModel`) and `stock/services.py` holding every state change (log losses, void, start/record/cancel/apply a count), each in one transaction with product rows locked in pk order. Views are thin and mirror the `receiving` app: a multi-line scan/search screen posting JSON, list/detail pages, manager-only actions. A new switch `can_access_stock` gates it.

**Tech Stack:** Django 6, SQLite (tests) / Postgres, server-rendered templates on `templates/base.html` with inline scripts, Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-30-stock-adjustments-and-counts-design.md` (read it with this plan).

## Global Constraints

- Paths are relative to `pos_system/` unless they start with `docs/`.
- Run tests from `pos_system/` (bash): `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput`. Always pass labels (running from the repo root finds 0 tests). Full suite ≈ 15 min: run it only in the last task.
- New models extend `TenantModel`; views use `.objects`; services use `all_objects.filter(tenant_id=…)` and lock products with `Product.all_objects.select_for_update().filter(...).order_by('pk')`.
- Tests that touch `.objects` or related managers outside a request wrap them in `tenants.middleware.tenant_context(tenant.id)`. Fixtures from `tenants/test_utils.py`; receiving's `receiving/tests/helpers.py` shows the style. Classes hitting product history or the dashboard declare `databases = {'default', 'archive'}`.
- Decorators: `feature_required('can_access_stock')` on every stock view; manager-only actions stack `manager_or_admin_required` **and** `feature_required('can_access_stock')`.
- Product FKs `on_delete=PROTECT`; user FKs `SET_NULL, null=True, related_name='+'`.
- Reuse: `receiving.forms.parse_pk` for ids; `receiving.services._locked_products` pattern (write a stock-local copy that orders by pk).
- Money `DecimalField(10,2)`; shown `₱{{ v|floatformat:"2g" }}`.
- Stock never below 0. A product can be on only one **open** count.
- Countable / loggable products: `Q(is_active=True) | Q(stock__gt=0)` ("active, or inactive with stock").
- Reasons (exact): `damaged` Damaged, `expired` Expired, `missing` Missing, `other` Other, `count` Count correction. Loss reasons = first four.
- Exact copy:
  - Not enough stock: `Only {stock} in stock.`
  - Note required: `Add a note when the reason is Other.`
  - Bad reason: `Choose a reason.`
  - Void blocked: `Can't void: {name}: only {stock} in stock, needs {n}.` then ` Fix the stock by hand instead.`
  - Clipped correction note: `Clipped: counted {counted}, expected {expected}, only {stock} in stock`
  - Overlap: `{n} of these products are already on the open count "{name}".` (name of the first conflicting count by pk)
  - Empty selection: `Choose at least one category or product.`; selection with no products: `No products to count in that selection.`
  - Count not open: `This count is already {status}.` (status lower-case: `applied` / `cancelled`)
  - Default count name: `Count – {labels} – {Mon DD, YYYY}`, labels = category names joined `, `, plus `Uncategorized`, or `All products`, or `Selected products` when only products were picked.

## Review Focus

1. **Scanning an item that's already counted** → its line is overwritten and `expected` re-snapshotted, not added to (test in Task 4).
2. **Applying the same count from two tabs** → second apply refused, stock changed once (test in Task 4).
3. **Typing a count into an applied or cancelled count** (stale tab) → refused with the not-open message, nothing changes (tests in Tasks 4 and 6).
4. **One line of a multi-line loss exceeds stock** → whole entry refused, error on that line, no stock changed (test in Task 3).
5. **Ids from another store, unknown reasons, or garbage numbers posted to the loss or count endpoints** → field errors, no 500, nothing saved (tests in Tasks 5 and 6).

---

### Task 1: Stock access switch

**Files:** Modify `accounts/models.py`, `accounts/decorators.py` (`FEATURE_NAMES`), `tenants/store_users.py` (`PERMISSION_FIELDS`), `tenants/admin_views.py` (`_permissions_from_user`), `tenants/test_utils.py` (`ROLE_ACCESS`), `templates/partials/store_users_{modals,js,table}.html`. Create `accounts/migrations/0007_userprofile_can_access_stock.py`. Test `accounts/tests.py`.

**Interfaces:** Produces `UserProfile.can_access_stock` (default False; manager/admin True); `FEATURE_NAMES['can_access_stock'] == 'Stock counts'`.

Mirror commit `cf3d3e2` (the Receiving switch) exactly: checkbox `add-perm-stock` / `edit-perm-stock` labelled "Stock counts" after "Receiving"; `'stock'` appended to the JS `fields` array and role matrix (admin/manager true); new trailing `openEditModal` argument `permStock`; `<span>Stock counts</span>` in the access column; migration backfills `is_staff or is_superuser`.

- [ ] **Step 1: Failing tests** `StockSwitchTests` mirroring `ReceivingSwitchTests`: `test_manager_and_admin_get_stock_by_default`, `test_store_user_form_saves_the_switch` (POST `can_access_stock='1'`), `test_new_store_owner_gets_stock`.
- [ ] **Step 2: Run** `manage.py test accounts.tests.StockSwitchTests --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test accounts.tests tenants.tests --noinput` → PASS.
- [ ] **Step 5: Commit** `feat: Stock counts access switch`.

---

### Task 2: Stock app and models

**Files:** Create `stock/{__init__,apps,models,admin}.py`, `stock/migrations/0001_initial.py` (makemigrations), `stock/tests/{__init__,helpers,test_models}.py`. Modify `pos_system/settings.py` (`'stock'` after `'receiving'`), `tenants/admin_views.py` (`delete_store`).

**Interfaces — Produces:**
- `stock.models.REASONS` (list of the five pairs above), `LOSS_REASONS = ('damaged', 'expired', 'missing', 'other')`.
- `StockCount(TenantModel)`: `name CharField(160)`, `status CharField(10, choices open/applied/cancelled, default 'open')`, `created_by`, `created_at auto_now_add`, `applied_by`, `applied_at null`, `cancelled_by`, `cancelled_at null`. `ordering = ['-created_at', '-pk']`. Property `is_open`.
- `StockCountLine(TenantModel)`: `count FK(StockCount, CASCADE, related_name='lines')`, `product FK(Product, PROTECT, related_name='count_lines')`, `expected PositiveIntegerField(null)`, `counted PositiveIntegerField(null)`, `counted_by`, `counted_at null`. `UniqueConstraint('count','product', name='stock_one_line_per_product')`; `ordering = ['product__name', 'pk']`. Properties `is_counted -> bool`, `difference -> int | None` (`counted - expected`).
- `StockAdjustment(TenantModel)`: `product FK(Product, PROTECT, related_name='adjustments')`, `quantity_change IntegerField` (non-zero), `reason CharField(10, choices=REASONS)`, `note CharField(200, blank)`, `unit_cost DecimalField(10,2,null)`, `count FK(StockCount, PROTECT, null, blank, related_name='adjustments')`, `recorded_by`, `recorded_at auto_now_add`, `voided_at null`, `voided_by`, `void_reason CharField(200, blank)`. `ordering = ['-recorded_at', '-pk']`. Properties `is_voided`, `value -> Decimal | None` (`abs(quantity_change) * unit_cost`).
- `stock/tests/helpers.py`: `make_adjustment(tenant, product, change, reason='damaged', cost=None, user=None)` and `make_count(tenant, products, user=None, name='Test count')` (rows only).
- Admin: all three registered **read-only** (`has_add/change/delete_permission` False) via `AllStoresAdminMixin`.

- [ ] **Step 1: Failing tests** `test_models.py`: `test_adjustment_value` (−3 × 12.50 → `Decimal('37.50')`; no cost → `None`); `test_count_line_difference` (expected 10, counted 7 → −3; uncounted → `None`, `is_counted` False); `test_one_line_per_product_per_count` (IntegrityError); `test_products_with_adjustments_or_count_lines_cannot_be_deleted` (ProtectedError); `test_delete_store_removes_stock_data` (platform admin deletes a store holding an adjustment linked to a count → all rows gone, copy `receiving/tests/test_models.py::test_delete_store_removes_receiving_data`).
- [ ] **Step 2: Run** `manage.py test stock --noinput` → FAIL (no app).
- [ ] **Step 3: Implement.** In `delete_store`, before products: `StockAdjustment…delete()`, then `StockCount…delete()` (cascades lines).
- [ ] **Step 4: Run** `manage.py test stock tenants.tests --noinput` → PASS.
- [ ] **Step 5: Commit** `feat: stock adjustments and counts models`.

---

### Task 3: Loss and void services

**Files:** Create `stock/services.py`, `stock/tests/test_loss_services.py`.

**Interfaces — Produces** (in `stock/services.py`):
- `class StockError(Exception)` with `.errors: dict[str, list[str]]`; `class VoidBlocked(Exception)` with `.messages: list[str]`.
- `log_losses(*, lines: list[tuple[Product, int, str, str]], user) -> list[StockAdjustment]` — `(product, quantity ≥ 1, reason in LOSS_REASONS, note)`. Under lock, any line with `quantity > stock` → `StockError({f'lines-{i}-quantity': ['Only {stock} in stock.']})` for every such line, nothing saved. Otherwise each line: adjustment with `quantity_change = -quantity`, `unit_cost = product.cost`, stock decreased.
- `void_adjustment(adjustment, *, user, reason: str) -> None` — blank reason → `StockError({'reason': ['Give a reason.']})`; re-read under lock, already voided → `StockError({'__all__': ['This entry is already voided.']})`; reversing (`stock - quantity_change`) below 0 → `VoidBlocked(["Can't void: {name}: only {stock} in stock, needs {n}."])` with `n = quantity_change`; else reverse stock and set void fields.
- `loss_totals(adjustments: QuerySet[StockAdjustment]) -> dict` — over non-voided rows: `{'by_reason': [{'reason', 'label', 'items', 'value'}] (loss reasons + 'count' shortfalls, items/value of negative changes only), 'lost_items', 'lost_value', 'found_items', 'found_value' (positive changes), 'uncosted_items'}`. Values are `Decimal('0.00')` when empty; rows without cost add to `uncosted_items`, not to value. Never nets lost against found.

- [ ] **Step 1: Failing tests** (Soap stock 10 cost 12.50; Rice stock 3 no cost):
  - `test_log_losses_takes_stock_off_and_snapshots_cost`: damaged 2 Soap + expired 1 Rice → stocks 8 and 2; Soap row `quantity_change -2`, `unit_cost 12.50`, `recorded_by`; Rice `unit_cost None`.
  - `test_any_line_over_stock_saves_nothing`: Soap 2 + Rice 5 → `StockError` with `errors == {'lines-1-quantity': ['Only 3 in stock.']}`; no rows; Soap still 10.
  - `test_void_gives_stock_back`: void the Soap loss → stock 10, void fields set.
  - `test_void_blocked_when_stock_would_go_negative`: a `count` adjustment of +5 on Rice (helper + bump stock to 8), then stock set to 2 → `VoidBlocked.messages == ["Can't void: Rice: only 2 in stock, needs 5."]`, nothing changed.
  - `test_void_twice_refused` (stale instance, as in receiving) and `test_void_needs_reason`.
  - `test_loss_totals_keep_lost_and_found_apart`: damaged −2 Soap, count −1 Soap, count +4 Soap, missing −1 Rice, a voided −3 Soap → `lost_items 4`, `lost_value Decimal('37.50')`, `found_items 4`, `found_value Decimal('50.00')`, `uncosted_items 1`; `by_reason` damaged items 2 value 25.00.
- [ ] **Step 2: Run** `manage.py test stock.tests.test_loss_services --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: log and void stock losses`.

---

### Task 4: Count services

**Files:** Modify `stock/services.py`. Create `stock/tests/test_count_services.py`.

**Interfaces — Produces:**
- `countable_products() -> QuerySet[Product]` — `Product.objects.filter(Q(is_active=True) | Q(stock__gt=0))` (store-scoped; call inside a request or `tenant_context`).
- `start_count(*, category_ids: list[int], uncategorized: bool, all_products: bool, product_ids: list[int], name: str, user) -> StockCount` — selection = countable products matching (all) or (category in ids) or (no category if uncategorized) or (pk in product_ids). Errors (StockError `__all__`): empty selection args, no products, overlap (copy above). Blank `name` → default name (copy above). Creates one line per product, `expected`/`counted` empty.
- `record_count(line, *, counted: int | None, user) -> StockCountLine` — count not open → `StockError({'__all__': ['This count is already {status}.']})`; `counted < 0` → `StockError({'counted': ['Enter a whole number of 0 or more.']})`; `None` clears line (expected, counted, counted_by/at empty); else locks the product row, sets `expected = product.stock`, `counted`, `counted_by`, `counted_at`.
- `cancel_count(count, *, user) -> None` — not open → same not-open error; sets status/cancelled fields.
- `count_summary(count) -> dict` — `{'total', 'counted', 'short_items', 'short_value', 'over_items', 'over_value', 'uncosted_items'}` using each product's **current** cost.
- `apply_count(count, *, user) -> list[StockAdjustment]` — re-read count under `select_for_update`; not open → not-open error; lock products of counted lines; for each counted line `difference = counted - expected`; `applied = max(difference, -product.stock)`; when `applied != 0` create adjustment (`reason='count'`, `quantity_change=applied`, `unit_cost=product.cost`, `count=count`, note = clipped copy when `applied != difference`, else blank) and change stock; mark applied. Uncounted lines untouched.

- [ ] **Step 1: Failing tests** (category Soaps: Soap stock 10, Bar stock 4 inactive; category Food: Rice 0 inactive; Salt no category stock 6):
  - `test_start_by_category_includes_inactive_with_stock`: Soaps → lines Soap, Bar; name starts `Count – Soaps – `.
  - `test_all_includes_uncategorized_and_skips_dead_items`: all → Soap, Bar, Salt (not Rice); name contains `All products`.
  - `test_uncategorized_choice`: `uncategorized=True` → Salt only.
  - `test_overlap_refused`: open count with Soap; starting Soaps → `StockError` `__all__ == ['1 of these products are already on the open count "Test count".']`.
  - `test_empty_selection_and_no_products`: messages exactly as in Global Constraints.
  - `test_record_snapshots_expected_and_overwrites`: record 7 → expected 10; stock set to 9; record 8 → expected 9, counted 8; clear → both None.
  - `test_record_refused_on_closed_count`: cancelled count → `This count is already cancelled.`
  - `test_apply_uses_difference_not_absolute`: Soap counted 7 vs expected 10, then a sale drops stock to 8 → apply → stock 5, adjustment −3 `reason 'count'`.
  - `test_apply_clips_at_zero_with_note`: expected 12 counted 5, stock now 3 → stock 0, change −3, note `Clipped: counted 5, expected 12, only 3 in stock`.
  - `test_apply_leaves_uncounted_and_zero_difference_alone`: no adjustment for them; status applied, `applied_by` set.
  - `test_apply_twice_refused`: stale instance → `This count is already applied.`; stock changed once.
  - `test_summary_keeps_short_and_over_apart`: short 3 @ 12.50, over 2 @ 12.50 → `short_value 37.50`, `over_value 25.00`.
- [ ] **Step 2: Run** `manage.py test stock.tests.test_count_services --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: stock count services`.

---

### Task 5: Losses pages (log, history, void, lookup)

**Files:** Create `stock/{urls,forms,views_losses}.py`, `templates/stock/{_tabs,loss_list,log_loss}.html`, `stock/tests/test_loss_views.py`. Modify `pos_system/urls.py` (`path('stock/', include('stock.urls'))`).

**Interfaces:**
- Consumes `log_losses`, `void_adjustment`, `loss_totals`, `StockError`, `VoidBlocked` (Task 3); `parse_pk` from `receiving.forms`.
- Produces `app_name='stock'`; URL names `loss_list` (`''`), `log_loss` (`log/`), `void_adjustment` (`adjustments/<int:pk>/void/`, POST, manager), `product_lookup` (`api/products/`). `stock.forms.parse_loss_lines(data) -> (lines, errors)` reading `lines-TOTAL_FORMS`, `lines-<i>-product|quantity|reason|note`; products from `countable_products()`; errors `Unknown product.`, duplicate `This product is already on the list.`, `Enter a whole number of 1 or more.`, `Choose a reason.` (anything not in `LOSS_REASONS`, incl. `count`), note required copy for `other`, note > 200 chars `Keep the note under 200 characters.`, empty `Add at least one item.`
- Lookup payload `{id, name, barcode, stock, cost, is_active}` over `countable_products()` (`?barcode=` exact, `?q=` name/barcode, 20 max).

Pages: `log_loss` follows `templates/receiving/new_delivery.html` (scan/search, one line per product with quantity, reason select, note; shows "N in stock"; Save disabled in flight; JSON `{success, redirect: '/stock/'}` with success toast via `messages`). `loss_list`: filters `reason` (incl. `count`), `product`, `date_from`, `date_to` (bad values ignored); totals panel from `loss_totals` (Lost: items/value per reason; Found separately; "N items without a cost"); table newest first, 25/page: date, product (links to `?product=`), change (signed), reason, note, value, recorded by, Voided badge; void form (reason) per row for managers only on non-voided rows. Void blocked → `messages.error` with message + ` Fix the stock by hand instead.`

- [ ] **Step 1: Failing tests** (stockman = cashier with `can_access_stock=True`):
  - `test_stockman_logs_losses`: two lines → `success`, redirect `/stock/`, stock reduced.
  - `test_without_switch_refused`: cashier → POST 403 JSON, GET list 302, lookup 403.
  - `test_rejects_bad_input` (subTests): quantity `0`/`-1`/`x`/`²`, reason `count`/`zzz`, `other` without note, product id `²` and other store's product → right error key, nothing saved.
  - `test_over_stock_line_reported_on_that_line`: `errors['lines-1-quantity'] == ['Only 3 in stock.']`.
  - `test_lookup_includes_inactive_with_stock_only`.
  - `test_list_totals_and_filters`: lost/found shown separately; `?reason=count`, `?product=`, date filters narrow rows.
  - `test_manager_voids_stockman_cannot`: manager POST void → stock back, row shows Voided; stockman sees no void form and POST redirects without change.
  - `test_void_blocked_message`: contains `Can&#x27;t void: Rice: only 2 in stock, needs 5.` and `Fix the stock by hand instead.`
  - `test_other_stores_adjustment_void_is_404`.
- [ ] **Step 2: Run** `manage.py test stock.tests.test_loss_views --noinput` → FAIL.
- [ ] **Step 3: Implement.** `_tabs.html`: Losses · Log loss · Counts (Counts URL added in Task 6 — include the tab only once that name exists, i.e. add it in Task 6).
- [ ] **Step 4: Run** same → PASS; `node --check` the extracted inline script (see receiving Task 5 ruling).
- [ ] **Step 5: Commit** `feat: log losses and loss history`.

---

### Task 6: Counts pages

**Files:** Create `stock/views_counts.py`, `templates/stock/{count_list,count_start,count_detail,count_review}.html`, `stock/tests/test_count_views.py`. Modify `stock/urls.py`, `templates/stock/_tabs.html` (Counts tab).

**Interfaces:**
- Consumes Task 4 services.
- Produces URL names `count_list` (`counts/`), `start_count` (`counts/new/`), `count_detail` (`counts/<int:pk>/`), `record_count_line` (`counts/<int:pk>/lines/<int:line_pk>/`, POST JSON `counted` = `''` clears), `review_count` (`counts/<int:pk>/review/`: GET review, POST apply; manager), `cancel_count` (`counts/<int:pk>/cancel/`, POST; manager or creator).
- Record JSON response: `{"success": true, "line": {"id", "expected", "counted", "difference"}, "progress": {"counted", "total"}}` or `{"success": false, "errors": {...}}`; `counted` parsed with `parse_pk`-style ASCII digits (allow `0`), else `{'counted': ['Enter a whole number of 0 or more.']}`.

Pages: list (name, status badge, created by/at, progress `counted of total`, short value / over value from `count_summary`); start form (category checkboxes incl. "Uncategorized", "All products", product search to add individual items, optional name; errors shown inline); detail (open: scan/search jumps to the line and focuses its input; each line saves on Enter/blur via the record endpoint; difference red when short, green when over, "Not counted" otherwise; filter all / not counted / differences; progress; links to Review (managers) and Cancel). Applied/cancelled: read-only table plus, for applied, the adjustments created. Review: counted lines with non-zero difference and value at current cost, number not counted, totals short/over, Apply button (confirm) → redirect to detail with success message.

- [ ] **Step 1: Failing tests**:
  - `test_stockman_starts_and_counts`: POST start (category) → redirect to detail; POST record `7` → JSON line `expected 10, counted 7, difference -3`, progress `1 of 2`; record `''` clears.
  - `test_start_errors_shown`: empty selection and overlap messages appear on the re-rendered form.
  - `test_record_rejects_bad_numbers` (subTests `-1`, `x`, `²`, `1.5`) and `test_record_on_closed_count_refused` (message `This count is already applied.`).
  - `test_line_from_another_count_is_404`.
  - `test_manager_reviews_and_applies`: review page shows the short line and `Not counted: 1`; POST apply → stock changed, status Applied, detail lists the adjustment.
  - `test_stockman_cannot_apply_but_can_cancel_own`: apply POST → redirect, unchanged; cancel own count → cancelled; cancel someone else's → refused.
  - `test_other_stores_count_is_404`.
- [ ] **Step 2: Run** `manage.py test stock.tests.test_count_views --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS; `node --check` the detail and start page scripts.
- [ ] **Step 5: Commit** `feat: stock counts pages`.

---

### Task 7: Sidebar and product history

**Files:** Modify `templates/base.html`, `products/views.py` (`product_sales_history`), `templates/products/product_history.html`. Create `stock/tests/test_integration.py`.

**Interfaces:** Produces context key `adjustments` on product history: latest 20 `StockAdjustment` for the product (`select_related('recorded_by')`), voided included.

Sidebar: after Receiving, `{% if user.profile.can_access_stock %}` "Stock" (`bi-clipboard-check`) → `stock:loss_list`, active when `app_name == 'stock'`. Product history: "Adjustments" section after Deliveries (date, change, reason, note, Voided), linking to `/stock/?product=<pk>` only with the switch.

- [ ] **Step 1: Failing tests**: `test_sidebar_shows_stock_only_with_switch`; `test_product_history_lists_adjustments` (reason label, signed change, Voided marker, link); `test_link_hidden_without_switch`.
- [ ] **Step 2: Run** `manage.py test stock.tests.test_integration --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test stock products --noinput` → PASS, then the full suite `manage.py test --noinput` (from `pos_system/`) → all PASS.
- [ ] **Step 5: Commit** `feat: Stock in the sidebar and adjustments on product history`.
