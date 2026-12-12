# Batch Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a product hold its stock as batches (optional expiry date and batch number) that the till sells soonest-expiry-first then oldest-first, never selling expired stock.

**Architecture:** A new `batches` app owns the `Batch`, `SaleItemBatch` and `AdjustmentBatch` models and one service module that every stock-changing path calls inside its existing transaction. `Product.stock` stays the total and is kept equal to the sum of a tracked product's batches; "sellable" stock (non-expired) is a query expression used by the till, low-stock and reorder surfaces.

**Tech Stack:** Django 6.0 (Django `TestCase`, run `python manage.py test <app>` from `C:\Webserver\POS\pos_system`), SQLite in dev, multi-tenant via `TenantModel`.

**Spec:** `C:\Webserver\POS\docs\superpowers\specs\2026-12-12-batch-tracking-design.md`

Work on a new branch `feat/batches` off `main` (the unmerged `feat/product-units` stack is unrelated).

## Global Constraints

- Every new model extends `tenants.base_model.TenantModel`; services use `Model.all_objects` with an explicit `tenant_id`, as `stock/services.py` does.
- All batch quantities are in **base units**.
- Invariant for a tracked product: `sum(Batch.quantity_remaining) == Product.stock`, kept true inside the same `transaction.atomic()` that changes stock. Lock products in pk order first (`select_for_update`), then batches.
- Sell order: dated batches soonest first, undated after; ties by oldest `received_on`, then lowest `pk`. Only `quantity_remaining > 0` and not expired.
- Expired means `expiry_date <= timezone.localdate()` (project `TIME_ZONE` is Asia/Manila). Expired stock is never sold, for anyone.
- Auto batch number format `YYYYMMDD-NN` (delivery/receive date, then a per-product-per-day sequence starting `01`). Not unique.
- Store "Expiring soon" default is **30** days; per-product override optional.
- Messages: refusal when no good stock is `Only expired stock left.`; otherwise `Only N in stock` where N counts good stock. Stock display `30 (6 expired)`.
- Products with `track_batches=False` must behave exactly as today; no batch rows are read or written for them.
- Batches are never deleted except by voiding their (untouched) delivery. Every FK to `Batch` is `PROTECT`.
- Deliveries are never edited, only voided. A hand edit of stock writes no `StockAdjustment` (as today).

## Review Focus

- Sale of a quantity spanning two batches, one of them expiring today (expired from the start of the day): takes only from the good one, refuses the rest.
- Refund of part of a line that was split across two batches, twice: first refund returns to the first-taken batch, second continues where it stopped.
- Void of a delivery whose batch was partly sold, written off, or merely had its number edited (only the first two block).
- Switching the switch off, selling, receiving, then on again: invariant holds and nothing crashes with an unexplained difference.
- A count that finds fewer than the expired-plus-good total, and a count that finds more with a blank expiry date.

Each has its test in the task that owns the code (named in the task).

---

### Task 1: Schema (fields, `batches` app models, migrations)

**Files:**
- Create: `batches/__init__.py`, `batches/apps.py`, `batches/models.py`, `batches/migrations/0001_initial.py`, `batches/tests/__init__.py`, `batches/tests/helpers.py`, `batches/tests/test_models.py`
- Modify: `pos_system/settings.py` (add `'batches'` to `INSTALLED_APPS` after `'stock'`), `products/models.py`, `tenants/models.py`, `stock/models.py`
- Migrations: `products/migrations/0009_*`, `tenants/migrations/0012_*`, `stock/migrations/000N_*` (generated)

**Interfaces:**
- Produces:
  - `Product.track_batches: BooleanField(default=False)`, `Product.expiring_soon_days: PositiveIntegerField(null=True, blank=True)`
  - `Tenant.expiring_soon_days: PositiveIntegerField(default=30)`
  - `StockCountLine.surplus_expiry: DateField(null=True, blank=True)`
  - `batches.models.Batch(TenantModel)`: `product` FK PROTECT `related_name='batches'`, `batch_number` CharField(60), `expiry_date` DateField null, `received_on` DateField, `quantity_received` PositiveIntegerField, `quantity_remaining` PositiveIntegerField, `unit_cost` Decimal(12,4) null, `source` CharField choices `delivery|opening|adjustment`, `delivery_line` OneToOne to `receiving.DeliveryLine` null PROTECT `related_name='batch'`, `created_at` auto_now_add, `edited_by` FK User null SET_NULL, `edited_at` DateTimeField null. Ordering `['pk']`. Property `is_expired` (uses `timezone.localdate()`).
  - `SaleItemBatch(TenantModel)`: `sale_item` FK `sales.SaleItem` CASCADE `related_name='batch_pieces'`, `batch` FK PROTECT, `base_quantity` PositiveIntegerField, `refunded_quantity` PositiveIntegerField default 0.
  - `AdjustmentBatch(TenantModel)`: `adjustment` FK `stock.StockAdjustment` CASCADE `related_name='batch_pieces'`, `batch` FK PROTECT, `base_quantity` IntegerField (signed, same sign as the adjustment).
  - Test helper `batches.tests.helpers.make_batch(tenant, product, remaining, expiry=None, received_on=None, number='', source='opening') -> Batch` (rows only; does not touch `product.stock`).

- [ ] **Step 1: Write failing model tests** in `batches/tests/test_models.py`: `test_batch_defaults_and_is_expired` (batch with `expiry_date=today` has `is_expired` True, tomorrow False, `None` False), `test_batch_is_tenant_scoped` (a batch made under tenant A is invisible to `Batch.objects` inside tenant B's `tenant_context`), `test_product_defaults_untracked` (`track_batches` False, `expiring_soon_days` None), `test_tenant_expiring_soon_default_is_30`.
- [ ] **Step 2: Run** `python manage.py test batches` — Expected: FAIL (no app/module).
- [ ] **Step 3: Implement** the fields and models above; `python manage.py makemigrations products tenants stock batches`; check the generated migrations only add fields/tables (existing rows untouched).
- [ ] **Step 4: Run** `python manage.py test batches products tenants stock` — Expected: PASS (existing tests unaffected).
- [ ] **Step 5: Commit** `git add -A batches products tenants stock pos_system/settings.py && git commit -m "feat(batches): schema for batch tracking"`

---

### Task 2: Batch engine (`batches/services.py`)

**Files:**
- Create: `batches/services.py`, `batches/tests/test_services.py`

**Interfaces:**
- Consumes: Task 1 models.
- Produces (all functions assume the caller already holds the product row lock and is inside `transaction.atomic()`; **they change batches only, never `Product.stock`**):
  - `class NotEnoughGoodStock(Exception)` with attrs `good: int`, `expired: int`.
  - `sell_order(qs)` → queryset ordered `F('expiry_date').asc(nulls_last=True), 'received_on', 'pk'`.
  - `good_batches(product, today=None)` → queryset: this product's batches with `quantity_remaining > 0` and (`expiry_date` null or `> today`), in `sell_order`.
  - `sellable_total(product, today=None) -> int`, `expired_total(product, today=None) -> int` (sums of remaining).
  - `generate_batch_number(product, on_date) -> str` (`YYYYMMDD-NN`).
  - `add_batch(product, quantity, *, source, received_on, expiry_date=None, batch_number='', unit_cost=None, delivery_line=None) -> Batch` (blank number → generated).
  - `take_for_sale(product, base_quantity, today=None) -> list[tuple[Batch, int]]` — decrements good batches in `sell_order`; raises `NotEnoughGoodStock(good, expired)` leaving nothing changed.
  - `take_soonest(product, quantity) -> list[tuple[Batch, int]]` — decrements from ALL batches with remaining (expired included) in `sell_order`; raises `ValueError` if the product's batches hold fewer.
  - `take_from_batch(batch, quantity) -> None` (raises `ValueError` if more than remaining).
  - `return_to_pieces(pieces: list[SaleItemBatch], base_quantity) -> None` — first-taken-first-returned: for each piece in pk order, give back `min(left_to_return, piece.base_quantity - piece.refunded_quantity)` to its batch and add to `refunded_quantity`.
  - `settle_difference(product, difference, *, expiry_date=None, received_on=None) -> list[tuple[Batch, int]]` — for `difference > 0` create an `adjustment` batch (today unless given); for `< 0` `take_soonest(product, -difference)`; returns the pieces taken (empty for a surplus).
  - `batch_total(product) -> int` (sum of remaining, for the invariant check) and `assert_in_sync(product)` raising `AssertionError` with both numbers if `batch_total(product) != product.stock`.

- [ ] **Step 1: Write failing tests** in `test_services.py` using `make_batch`. Required tests (exact assertions):
  - `test_sell_order_dated_first_undated_last`: batches (exp +10d, rec day1), (exp None, rec day0), (exp +5d, rec day2) → `list(good_batches(p))` numbers order = [+5d, +10d, None].
  - `test_ties_go_to_oldest_received_then_pk`.
  - `test_expiry_today_is_expired_tomorrow_is_good`: remaining 5 each; `sellable_total == 5`, `expired_total == 5`.
  - `test_take_for_sale_spans_batches`: remaining 3 (+5d) and 4 (+10d), take 5 → pieces `[(b1,3),(b2,2)]`, remaining now 0 and 2.
  - `test_take_for_sale_refuses_when_only_expired`: raises `NotEnoughGoodStock` with `good == 0`, `expired == 6`; no batch changed.
  - `test_take_for_sale_refuses_partial_leaves_nothing_changed`: good 3, ask 5 → raises with `good == 3`; remaining unchanged.
  - `test_take_soonest_includes_expired`.
  - `test_return_to_pieces_first_taken_first_returned_twice`: sale took (b1,3),(b2,2); return 2 → b1 +2; return 2 more → b1 +1, b2 +1; `refunded_quantity` values `[3,1]`.
  - `test_generate_batch_number_sequence`: first `20261212-01`, after one exists `20261212-02`.
  - `test_settle_difference_surplus_creates_adjustment_batch_with_expiry`, `test_settle_difference_shortage_takes_soonest`.
  - `test_assert_in_sync`.
- [ ] **Step 2: Run** `python manage.py test batches.tests.test_services` — Expected: FAIL (import error).
- [ ] **Step 3: Implement** `batches/services.py` per the signatures. Use `select_for_update()` on the batch queryset in every taker. `today` defaults to `timezone.localdate()`.
- [ ] **Step 4: Run** the same command — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): batch engine"` (after `git add batches`).

---

### Task 3: Sellable stock (queries and every "can I sell / must I reorder" surface)

**Files:**
- Create: `batches/queries.py`, `batches/tests/test_sellable.py`
- Modify: `products/models.py` (properties), `products/stock_levels.py`, `products/views.py:36-51` (list filters, counts), `sales/views.py` (`_product_payload`, the `short` pre-check at ~line 700), `price_checker/` view, `receiving/context_processors.py` and `receiving/restock.py` (they use `needs_reorder_filter` / `stock=0`), `reports/tiles.py:289` (price-checker-style band if it uses stock band)

**Interfaces:**
- Consumes: Task 1/2.
- Produces:
  - `batches.queries.sellable_expression(today=None)` → a query expression: for `track_batches=True` products the sum of non-expired `quantity_remaining` (0 if none), else `F('stock')`. Implemented as `Case(When(track_batches=True, then=Coalesce(Subquery(...), 0)), default=F('stock'))` with an output `PositiveIntegerField`.
  - `Product.sellable_stock` property (same rule in Python; one query for tracked products), `Product.expired_stock` property (0 for untracked).
  - `stock_levels.stock_band`, `needs_reorder`, `needs_reorder_filter` compare **sellable** stock to the level instead of `stock`.

- [ ] **Step 1: Write failing tests** in `test_sellable.py`:
  - `test_untracked_product_sellable_is_stock`.
  - `test_tracked_sellable_excludes_expired`: batches 4 good + 6 expired → `product.sellable_stock == 4`, `expired_stock == 6`, `product.stock == 10`.
  - `test_expression_matches_property` (annotate and compare for a tracked and an untracked product).
  - `test_band_and_reorder_use_sellable`: tracked product stock 10, all expired → `stock_band == 'out'`, `needs_reorder` True, and `Product.objects.filter(needs_reorder_filter())` contains it.
  - `test_product_list_out_filter_includes_all_expired_product` (GET `products:product_list?stock=out` as a manager shows it) and `test_price_checker_band_out_when_all_expired`.
  - `test_till_payload_shows_sellable` (POST/GET to the sales product lookup returns `stock == sellable`).
- [ ] **Step 2: Run** `python manage.py test batches.tests.test_sellable` — Expected: FAIL.
- [ ] **Step 3: Implement** `sellable_expression`, the two properties, and switch the listed surfaces to it. In `sales/views.py` the pre-check must compare `base_totals[pid]` with `product.sellable_stock` (still `product.stock` for untracked, which `sellable_stock` already returns). `products/views.py` counts/filters use `Product.objects.annotate(sellable=sellable_expression())` with `Q(sellable__lte=...)`/`sellable=0`. `max_stock` stays on `stock`.
- [ ] **Step 4: Run** `python manage.py test batches products receiving price_checker reports` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): sellable stock drives till, low-stock and reorder"`

---

### Task 4: Receiving creates batches; voiding respects them

**Files:**
- Modify: `receiving/forms.py` (add `parse_batch_details`), `receiving/services.py` (`receive_delivery`, `void_delivery`), `receiving/views.py:125-155` (`new_delivery`), `templates/receiving/new_delivery.html` (line row fields), `templates/receiving/delivery_detail.html` (show batch no./expiry), `receiving/views.py` product payloads (`_product_payloads`) add `track_batches`
- Test: `receiving/tests/test_batches.py`

**Interfaces:**
- Consumes: `batches.services.add_batch`, `Batch`.
- Produces:
  - `class BatchDetails(NamedTuple): expiry_date: date | None; batch_number: str` in `receiving/forms.py`.
  - `parse_batch_details(data, lines) -> tuple[dict[int, BatchDetails], dict[str, list[str]]]` reading `lines-<i>-expiry` (`YYYY-MM-DD`, blank ok; invalid → error `Enter a valid date.`) and `lines-<i>-batch_number` (max 60 chars), keyed by product pk, only for lines whose product has `track_batches`.
  - `receive_delivery(*, supplier, delivered_on, receipt_number, notes, lines, user, batch_details=None)` — for each line whose product is tracked, after stock is added call `add_batch(product, quantity*factor, source='delivery', received_on=delivered_on, expiry_date=…, batch_number=…, unit_cost=cost_per_base, delivery_line=line)`.
  - `void_delivery` for a tracked line: blocked unless `batch.quantity_remaining == batch.quantity_received`, else add a `VoidBlocked` message `Can't void: {name}: {sold} of {received} already sold or written off.` Success deletes the batch **before** the delivery line is left voided (the line stays; only the batch row is deleted), and stock falls as today.

- [ ] **Step 1: Write failing tests** in `test_batches.py`:
  - `test_tracked_line_creates_batch_with_expiry_and_number` (stock +qty×factor, `Batch.source == 'delivery'`, `quantity_received == quantity_remaining`, `unit_cost` per base).
  - `test_blank_number_is_generated` (`20260101-01` for `delivered_on=2026-01-01`).
  - `test_untracked_line_creates_no_batch`.
  - `test_case_unit_creates_batch_in_base_units` (2 cases × 12 → 24).
  - `test_void_untouched_delivery_removes_batch_and_stock`.
  - `test_void_blocked_when_batch_partly_sold` and `test_void_blocked_when_batch_partly_written_off` (message text as above).
  - `test_void_allowed_after_batch_number_edited`.
  - `test_view_rejects_bad_expiry_date` (POST returns `success False` with `lines-0-expiry` error).
- [ ] **Step 2: Run** `python manage.py test receiving.tests.test_batches` — Expected: FAIL.
- [ ] **Step 3: Implement** the parser, service changes and view wiring; in `new_delivery.html` show the two optional inputs (`rcv-expiry` date input, `rcv-batch` text) in the line row only when the product payload says `track_batches`, and post them as `lines-<i>-expiry` / `lines-<i>-batch_number`; show them on `delivery_detail.html` lines when a batch exists.
- [ ] **Step 4: Run** `python manage.py test receiving` — Expected: PASS (all existing receiving tests too).
- [ ] **Step 5: Commit** `git commit -am "feat(batches): deliveries create batches; void checks them"`

---

### Task 5: Checkout allocates batches; refunds return to them

**Files:**
- Modify: `sales/views.py` (`_checkout` stock decrement at ~line 777 and SaleItem creation ~line 792; `refund_sale` restock at ~line 1186), `sales/tests`-style new file `sales/test_batches.py`
- Test: `sales/test_batches.py`

**Interfaces:**
- Consumes: `batches.services.take_for_sale`, `return_to_pieces`, `NotEnoughGoodStock`, `SaleItemBatch`.
- Behaviour: in `_checkout`, for `status == 'completed'`, after locking products, for each **tracked** product call `take_for_sale(product, base_totals[pid])` (inside the existing `transaction.atomic()`); on `NotEnoughGoodStock` raise `CheckoutError` with `Only expired stock left.` (good == 0 and expired > 0) else `Only {good} in stock.`, prefixed by the product name as the existing short message does. After `SaleItem`s are created, create one `SaleItemBatch` per (item, batch) piece: pieces for a product are divided across that product's sale items in cart order (a case line and a loose line share a product). The `F('stock')` decrement stays for all products (total), unchanged. In `refund_sale`, when `restock` is ticked and the product is tracked, call `return_to_pieces(list(item.batch_pieces.order_by('pk')), qty * unit_factor)`; if the item has no pieces (sold before tracking) create an `adjustment` batch of that quantity (today, no date) instead.

- [ ] **Step 1: Write failing tests** in `sales/test_batches.py` (use the existing sale-test client setup from `sales/test_discount_checkout.py`):
  - `test_sale_takes_from_soonest_batch` (two batches; stock and batches both fall; one `SaleItemBatch` row with the right batch).
  - `test_sale_spans_two_batches_records_both_pieces`.
  - `test_sale_never_takes_expired_batch` (batch expiring today ignored; good 2, ask 3 → refused with `Only 2 in stock.`; nothing changed).
  - `test_all_expired_refused_with_only_expired_message`.
  - `test_refused_line_refuses_whole_sale` (cart of a tracked-expired product plus a normal one: no Sale completed, normal product's stock unchanged).
  - `test_held_sale_takes_no_batches`; `test_completing_held_sale_allocates`.
  - `test_untracked_product_sale_unchanged_no_pieces`.
  - `test_case_sale_allocates_base_units` (1 case × 12).
  - `test_restocked_refund_returns_to_original_batch_even_if_expired`.
  - `test_partial_refund_twice_continues_from_first_taken` (Review Focus).
  - `test_unrestocked_refund_returns_nothing_to_batches`.
  - `test_restocked_refund_of_pre_tracking_sale_makes_adjustment_batch`.
- [ ] **Step 2: Run** `python manage.py test sales.test_batches` — Expected: FAIL.
- [ ] **Step 3: Implement** as described; keep error text assembly in one helper `_good_stock_message(product, exc)` in `sales/views.py`.
- [ ] **Step 4: Run** `python manage.py test sales batches` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): till allocates batches, refunds return to them"`

---

### Task 6: Losses pick a batch; voiding returns to it

**Files:**
- Modify: `stock/forms.py` (`parse_loss_batches`), `stock/services.py` (`log_losses`, `void_adjustment`), `stock/views_losses.py` (`log_loss`, `product_lookup` payload), `templates/stock/log_loss.html`, `templates/stock/loss_list.html` (show batch no.)
- Test: `stock/tests/test_loss_batches.py`

**Interfaces:**
- Consumes: Task 2 `take_from_batch`, `take_soonest`, `AdjustmentBatch`.
- Produces:
  - `parse_loss_batches(data, lines) -> tuple[dict[int, Batch], dict[str, list[str]]]` reading `lines-<i>-batch` (a batch pk of that product with remaining > 0); blank means "default".
  - `log_losses(*, lines, user, batches=None)` — for a tracked product: if a batch was chosen, quantity must be ≤ that batch's remaining (error `Only {n} in this batch.` on `lines-i-quantity`) and the loss is taken from it; otherwise taken by `take_soonest`. Each adjustment gets `AdjustmentBatch` rows with **negative** `base_quantity`. For an untracked product behaviour is unchanged.
  - `void_adjustment` for adjustments that have `batch_pieces`: add each piece's quantity back (negated) to its batch; a positive adjustment's void takes it back and is blocked (`VoidBlocked`, text like the existing one but naming the batch) if the batch has less than needed.
  - `product_lookup` JSON gets `track_batches` and `batches: [{id, number, expiry, remaining, expired}]` (soonest first) for tracked products.

- [ ] **Step 1: Write failing tests**: `test_loss_default_takes_soonest_including_expired`, `test_loss_from_chosen_batch`, `test_loss_over_batch_remaining_refused_nothing_saved`, `test_void_loss_returns_to_same_batch`, `test_untracked_loss_unchanged`, `test_lookup_lists_batches_for_tracked`, `test_log_as_expired_prefill_url` (GET `stock:log_loss?product=<id>&batch=<id>&reason=expired` renders the form with those pre-selected — assert the context/response contains the product name and batch number).
- [ ] **Step 2: Run** `python manage.py test stock.tests.test_loss_batches` — Expected: FAIL.
- [ ] **Step 3: Implement.** `log_loss` view GET reads optional `product`, `batch`, `reason` query params to pre-fill (quantity defaults to the batch's remaining).
- [ ] **Step 4: Run** `python manage.py test stock` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): losses pick a batch"`

---

### Task 7: Product switch, opening batch, hand edits

**Files:**
- Modify: `products/forms.py` (`ProductForm` fields + `clean`), `products/views.py` (`add_product`, `edit_product`, JSON payloads), `templates/products/product_list.html` (add/edit modal fields and JS payload handling), new `batches/switching.py`
- Test: `products/test_batches.py`

**Interfaces:**
- Consumes: Task 2 services.
- Produces:
  - `ProductForm` gains `track_batches` (bool), `expiring_soon_days` (optional int ≥ 1, only meaningful when tracked), and non-model fields `opening_expiry` (optional date) and `opening_batch_number` (optional, ≤ 60).
  - `batches.switching.sync_after_save(product, *, was_tracked: bool, old_stock: int, expiry_date=None, batch_number='') -> None` called by the views after `form.save()` inside one `transaction.atomic()` with the product row locked, deciding:
    - untracked → tracked: if `product.stock > 0` create one `opening` batch holding all stock (`add_batch(..., source='opening')`); if batches already exist (switched back on) call `settle_difference(product, product.stock - batch_total(product), expiry_date=…)` instead.
    - stays tracked and stock changed by hand: `settle_difference(product, product.stock - old_stock, expiry_date=…)` (surplus → adjustment batch with the optional date; shortage → soonest).
    - tracked → untracked: nothing (batches go dormant).
    - A new product created with `track_batches` and `stock > 0` gets the opening batch.
  - JSON product payload adds `track_batches`, `expired_stock`, `sellable_stock`.

- [ ] **Step 1: Write failing tests**: `test_turning_on_with_stock_creates_opening_batch_with_optional_date`, `test_turning_on_with_no_date_is_allowed`, `test_turning_on_with_zero_stock_creates_nothing`, `test_new_tracked_product_with_starting_stock_gets_opening_batch`, `test_hand_increase_makes_adjustment_batch_with_date`, `test_hand_decrease_takes_soonest`, `test_turning_off_keeps_batches_and_stops_touching_them` (then a sale of the untracked product leaves batch rows unchanged), `test_back_on_settles_difference_and_invariant_holds` (Review Focus: off, sell 2, receive 5 as untracked, on → `assert_in_sync` passes), `test_untracked_edit_unchanged`, `test_stale_edit_guard_still_works`.
- [ ] **Step 2: Run** `python manage.py test products.test_batches` — Expected: FAIL.
- [ ] **Step 3: Implement.** Product modal shows "Track batches" checkbox (hint "Sell oldest/soonest-expiring first"), the per-product "Expiring soon (days)" input when ticked, and when the box is newly ticked on a product with stock, two extra inputs "Expiry date of stock on the shelf (optional)" and "Batch no. (optional)". When stock is raised by hand on a tracked product, show the optional "Expiry date of the added stock" input.
- [ ] **Step 4: Run** `python manage.py test products batches` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): product switch, opening batch, hand edits"`

---

### Task 8: Counts

**Files:**
- Modify: `stock/services.py` (`record_count`, `apply_count`), `stock/views_counts.py` (`record_line`), `templates/stock/count_detail.html`, `templates/stock/count_review.html`
- Test: `stock/tests/test_count_batches.py`

**Interfaces:**
- `record_count(line, *, counted, user, surplus_expiry=None)` stores `line.surplus_expiry` when `counted` > expected on a tracked product (cleared otherwise).
- `apply_count`: for a tracked product, after computing `applied`, call `settle_difference(product, applied, expiry_date=line.surplus_expiry)` and write `AdjustmentBatch` rows for the pieces taken (negative) or the created batch (positive). Clipping (`max(difference, -product.stock)`) stays. Product `stock` change is unchanged.

- [ ] **Step 1: Write failing tests**: `test_count_shortage_takes_soonest_batch_expired_first_in_order`, `test_count_shortage_cannot_exceed_total_clipped`, `test_count_surplus_blank_date_makes_undated_batch`, `test_count_surplus_with_date`, `test_count_untracked_unchanged`, `test_void_count_adjustment_returns_to_same_batch` (void of a count-correction through `void_adjustment`), `test_record_line_view_accepts_surplus_expiry`.
- [ ] **Step 2: Run** `python manage.py test stock.tests.test_count_batches` — Expected: FAIL.
- [ ] **Step 3: Implement.** On the count line page show the optional date input only after the entered number exceeds the expected one for a tracked product (small JS toggle next to the existing counted input).
- [ ] **Step 4: Run** `python manage.py test stock` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): counts settle through batches"`

---

### Task 9: Expiring page, sidebar badge, store setting

**Files:**
- Create: `batches/views.py`, `batches/urls.py`, `batches/context_processors.py`, `templates/stock/expiring.html`, `batches/tests/test_expiring.py`
- Modify: `pos_system/urls.py` (mount under the stock prefix, e.g. `stock/expiring/` with name `stock:expiring` — add the path inside `stock/urls.py` pointing to `batches.views.expiring`), `pos_system/settings.py` (register the context processor next to `receiving.context_processors.reorder_alerts`), `templates/base.html:733-736` (badge on Stock), `templates/stock/_tabs.html` (Expiring tab), `tenants/admin_views.py` (`_parse_store_settings`, `update_store_settings`), `templates/platform_admin/store_detail.html` (new input next to `default_reorder_level`)

**Interfaces:**
- `batches.queries.expiring_batches(today=None) -> QuerySet[Batch]` — tenant-scoped batches with `quantity_remaining > 0`, a not-null `expiry_date`, whose `expiry_date <= today + window`, where window = `product.expiring_soon_days` else the store's `expiring_soon_days`; ordered by `expiry_date`, then `pk`. (Implement the per-product override with `Coalesce(F('product__expiring_soon_days'), Value(store_days))`; the store value comes from a per-request memoised lookup like `stock_levels.store_default_level`.)
- `expiring` view (`@feature_required('can_access_stock')`) groups into Expired (`expiry_date <= today`) and Expiring soon, with days left, and a **Log as expired** link on expired rows to `stock:log_loss?product=<id>&batch=<id>&reason=expired`.
- Context processor `expiring_alerts(request)` → `{'expiring_count': int}` (0 unless a POS user with `can_access_stock`; one COUNT query).
- Platform admin: `Tenant.expiring_soon_days` editable as a whole number 1–365 (error text `Enter an expiring-soon window from 1 to 365 days.`).

- [ ] **Step 1: Write failing tests**: `test_expired_and_soon_listed_soonest_first`, `test_far_future_and_undated_and_empty_batches_not_listed`, `test_product_override_narrows_window`, `test_store_setting_changes_window`, `test_page_requires_stock_access` (cashier without access gets redirected/denied like other stock pages), `test_badge_count_in_context_for_stock_user_only`, `test_log_as_expired_link_only_on_expired_rows`, `test_platform_admin_saves_expiring_days_and_rejects_bad_values`.
- [ ] **Step 2: Run** `python manage.py test batches.tests.test_expiring tenants` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test batches tenants stock` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): Expiring page, sidebar badge, store window"`

---

### Task 10: Batch table, "N expired" display, batch edit with the expired lock

**Files:**
- Modify: `products/views.py` (product detail/history context and a new `edit_batch` view), `products/urls.py`, `templates/products/product_history.html` (read-only batch table with an Edit action), `templates/products/product_list.html` + `products/units.py` (`format_stock` / the `stock_text` tag show `30 (6 expired)`), `batches/services.py` (`edit_batch`)
- Test: `batches/tests/test_edit_and_display.py`

**Interfaces:**
- `batches.services.edit_batch(batch, *, user, batch_number: str, expiry_date: date | None) -> Batch` — raises `BatchEditError(message)` (defined in `batches/services.py`) with `This batch has expired; its date can't be changed.` when `batch.is_expired` and `expiry_date != batch.expiry_date`; changing only the batch number of an expired batch is allowed; sets `edited_by`/`edited_at`. A non-expired batch may be given any date (including one that makes it expired).
- View `products:edit_batch` (`POST`, `@feature_required('can_access_stock')`) returning JSON `{success, errors}`.
- `format_stock(product)` appends ` (N expired)` when `N > 0` for tracked products.

- [ ] **Step 1: Write failing tests**: `test_edit_batch_number_and_date_records_editor`, `test_expired_batch_date_is_locked`, `test_expired_batch_number_still_editable`, `test_setting_past_date_on_good_batch_is_allowed_and_expires_it`, `test_format_stock_shows_expired_part`, `test_product_page_lists_batches_read_only_for_cashier_without_stock_access` (no edit controls), `test_edit_batch_requires_stock_access`.
- [ ] **Step 2: Run** `python manage.py test batches.tests.test_edit_and_display` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test batches products` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): batch table, expired display, locked edit"`

---

### Task 11: Base-unit split rescales batches

**Files:**
- Modify: `products/split.py` (the main-database transaction near line 100–125)
- Test: `products/test_batches_split.py`

**Interfaces:** the split (`factor n`) multiplies `Batch.quantity_received`, `Batch.quantity_remaining`, `Batch.unit_cost` (divide, 4 dp half-up like other costs), `SaleItemBatch.base_quantity` and `refunded_quantity`, and `AdjustmentBatch.base_quantity` for that product by n (cost divided), in the same transaction that rescales stock.

- [ ] **Step 1: Write failing tests**: `test_split_multiplies_batch_quantities_and_keeps_invariant`, `test_split_rescales_allocation_rows`, `test_split_untracked_product_unchanged`. Use the fixtures in `products/test_split.py`.
- [ ] **Step 2: Run** `python manage.py test products.test_batches_split` — Expected: FAIL.
- [ ] **Step 3: Implement** using `_times` / `_divide_each` already in `split.py`.
- [ ] **Step 4: Run** `python manage.py test products` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(batches): base-unit split rescales batches"`

---

### Task 12: Whole-system pass (archive, invariant sweep, regression)

**Files:**
- Modify: `archive/services.py` / `archive/history.py` only if purging sales fails on `SaleItemBatch` rows (they `CASCADE` with the sale item; confirm with a test)
- Test: `batches/tests/test_integration.py`

- [ ] **Step 1: Write the integration test** `test_full_day`: track a product; receive two batches (one expiring in 3 days, one undated); sell across both; refund part with restock; log an expired loss; apply a count with a shortage and with a surplus; void the loss; switch off and on; after **every** step call `assert_in_sync(product)`. Also `test_archive_purge_of_sale_with_batch_pieces_succeeds` (run the archive command's service on an old completed sale that has `SaleItemBatch` rows; no `ProtectedError`).
- [ ] **Step 2: Run** `python manage.py test batches.tests.test_integration` — Expected: PASS or reveal gaps; fix any gap in the owning task's module (don't patch around it in the test).
- [ ] **Step 3: Run the whole suite** `python manage.py test` — Expected: all PASS (record the count).
- [ ] **Step 4: Manual check** in a browser with `python manage.py runserver` on a dev store: turn on Track batches for a product, receive with an expiry tomorrow and a batch number, sell, check the till refuses after the expiry date is edited to today (use the batch edit), view Stock > Expiring and the badge.
- [ ] **Step 5: Commit** `git commit -am "test(batches): integration and archive coverage"`

---

## Self-review notes

- Spec coverage: switch/batches (T1, T7), sell order (T2, T5), expired rules and sellable surfaces (T3, T5), refunds (T5), deliveries and void (T4), losses and "Log as expired" (T6, T9), counts and hand changes (T7, T8), switch on/off/back-on (T7), expiring page/badge/setting (T9), product views and locked edit (T10), units/split (T11), archive (T12). Per-store switch is a non-goal; not planned.
- Names used across tasks: `take_for_sale`, `take_soonest`, `take_from_batch`, `return_to_pieces`, `settle_difference`, `add_batch`, `assert_in_sync`, `sellable_expression`, `Product.sellable_stock`, `edit_batch`, `expiring_batches` are defined once in Tasks 2, 3, 9, 10.
