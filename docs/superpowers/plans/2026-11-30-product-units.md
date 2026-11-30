# Product Units Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let one product be sold and received in several units (case/bottle, sack/kilo/½ kilo), each with its own price and barcode, while stock stays a whole number of the product's base unit — including a "split base unit" action that moves existing products to a smaller base without breaking their numbers.

**Architecture:** A `ProductUnit` model plus `products/units.py` (barcode checks, unit payloads, stock formatting, unit resolution, the split action). Sale, refund and delivery lines snapshot `unit_name` / `unit_factor` (and `base_quantity` where quantities are summed), so history never changes; every "units" figure in reports moves from `quantity` to `base_quantity`, money formulas stay. Costs gain 4-decimal precision.

**Tech Stack:** Django 6, SQLite (dev + tests) / Postgres, two databases (`default`, `archive`), server-rendered templates with inline scripts, Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-30-product-units-design.md` (read it with this plan).

## Global Constraints

- Paths relative to `pos_system/` unless they start with `docs/`. Tests from `pos_system/` (bash): `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput`; always pass labels; full suite only in Task 8. Run `manage.py migrate` and `manage.py migrate --database=archive` after each migration (dev DB is SQLite).
- Fixtures: `tenants/test_utils.py` (`make_sale`, `make_refund`, `sale_post`), `receiving/tests/helpers.py`, `stock/tests/helpers.py`. Dashboard/history/archive tests declare `databases = {'default', 'archive'}`.
- **Products with no extra units behave exactly as today** (same HTML for their cards, receipts and lines; existing tests must keep passing unchanged except where a task says otherwise).
- Base unit: `Product.base_unit` CharField(30), default `piece`. Unit name ≤ 30, unique per product case-insensitively, ≠ base unit (case-insensitive). Factor: whole number 2…10 000. Price ≥ 0. Barcode optional, unique across every `Product.barcode` and `ProductUnit.barcode` in the store. At most one `for_receiving` unit per product. Units are deactivated, never deleted once referenced.
- Snapshot rule: `unit_factor` = 1 for the base unit; `base_quantity = quantity × unit_factor`.
- Sold-unit money: `SaleItem.unit_price` = unit's price (base: product price); `SaleItem.unit_cost` = `round(product.cost × factor, 2)` (None if no cost).
- Cost precision: `Product.cost`, `DeliveryLine.previous_cost`, `StockAdjustment.unit_cost` → `DecimalField(max_digits=12, decimal_places=4)`; displayed with `floatformat:"2g"` / `:.2f` as today. Received cost per base = `(unit_cost / factor).quantize(Decimal('0.0001'), ROUND_HALF_UP)`.
- Plural in stock text: name + `s` when the count ≠ 1 (`format_stock` is the only place this happens).
- Copy:
  - Picker heading `Sell {product} as`; option hint `= {factor} {base}s`.
  - Checkout short: `"{name}" — requested {base_qty} {base_unit}s, only {stock} in stock. Reduce quantity or remove from cart.`
  - Inactive/foreign unit: `A unit in the sale is no longer available. Please re-add the item.`
  - Barcode taken: `That barcode is already used by {name}.`
  - Split refused (open count): `{product} is on the open count "{count}". Apply or cancel it first.`
  - Split preview warning: `This can't be undone.`

## Review Focus

1. **Same product as base and as a case in one cart** → stock checked against the combined base quantity (test in Task 3).
2. **A unit deactivated (or its factor edited) while it sits in a held sale or an open cart** → checkout refuses with the inactive-unit copy; a resumed held sale lists that line as removed; past lines keep their snapshot factor (tests in Task 3).
3. **A unit barcode equal to another product's or unit's barcode, in either direction** → refused on both forms (tests in Tasks 1 and 2).
4. **Refunding a case after its factor was edited** → restocks by the line's snapshot factor (test in Task 4).
5. **Running the split's archive step twice, or after it failed half-way** → idempotent: rows already scaled are not scaled again (test in Task 8).

---

### Task 1: Data model, migrations, unit helpers

**Files:** Modify `products/models.py`, `sales/models.py`, `receiving/models.py`, `stock/models.py`, `archive/models.py`. Create `products/units.py`, migrations (`makemigrations products sales receiving stock archive`, backfills in RunPython), `products/test_units.py`.

**Interfaces — Produces:**
- `Product.base_unit`; `ProductUnit(TenantModel)`: `product FK(Product, CASCADE, related_name='units')`, `name`, `factor PositiveIntegerField`, `price Decimal(10,2)`, `barcode CharField(100, null, blank)`, `is_active` (default True), `for_receiving` (default False), `created_at`; ordering `['factor', 'pk']`.
- `BaseUnitChange(TenantModel)` (products): `product FK(PROTECT, related_name='base_unit_changes')`, `old_base`, `new_base`, `factor`, `changed_by` (SET_NULL), `changed_at` auto, `archive_done` bool default False.
- `SaleItem`: `unit FK(ProductUnit, SET_NULL, null)`, `unit_name CharField(30, blank)`, `unit_factor PositiveIntegerField(default=1)`, `base_quantity PositiveIntegerField(default=0)`. `RefundItem.base_quantity PositiveIntegerField(default=0)`. `DeliveryLine`: `unit FK(SET_NULL, null)`, `unit_name`, `unit_factor(default=1)`. `ArchivedSaleItem`: `unit_name`, `unit_factor`, `base_quantity`; `ArchivedRefundItem.base_quantity`. Backfills: `unit_name` = product's `base_unit` (or `piece`), `unit_factor` 1, `base_quantity` = `quantity`.
- Cost fields to 4 dp (see Global Constraints).
- `products/units.py`: `class UnitError(Exception)` (`.errors: dict`); `barcode_in_use(tenant_id, code, *, exclude_product_id=None, exclude_unit_id=None) -> str | None` (returns the owning product's name, else None; blank code → None); `unit_payloads(product) -> list[dict]` (`id, name, factor, price` as `"12.00"`, `barcode`) for active units; `resolve_unit(product, unit_id: int | None) -> ProductUnit | None` (None = base; raises `UnitError({'__all__': [inactive copy]})` if not an active unit of that product); `format_stock(product, stock: int | None = None) -> str` (`"307 kilos · 12 sacks + 7 kilos"`, `"24 sacks"` when no remainder, just `"5 kilos"` when below the largest active unit or no units).
- `ProductForm.clean_barcode` and the unit form (Task 2) both use `barcode_in_use`.

- [ ] **Step 1: Failing tests** `products/test_units.py`: `test_backfilled_lines_read_as_base_unit` (a `make_sale` line has `unit_factor 1`, `base_quantity == quantity` after save — set by `SaleItem.save()` when 0); `test_barcode_in_use_checks_products_and_units_both_ways` and per store; `test_product_form_refuses_a_unit_barcode` (`That barcode is already used by Soap.`); `test_format_stock` (no units `"5 pieces"`; 307 with Sack 25 → `"307 kilos · 12 sacks + 7 kilos"`; 300 → `"300 kilos · 12 sacks"`; 1 → `"1 kilo"`); `test_resolve_unit` (None → None; other product's unit / inactive → `UnitError`); `test_cost_keeps_four_decimals` (save 10.4167, read back exactly).
- [ ] **Step 2: Run** `manage.py test products.test_units --noinput` → FAIL.
- [ ] **Step 3: Implement**, make and apply migrations on both databases. `SaleItem.save()` / `RefundItem.save()` fill `base_quantity` when 0 (refund: from `sale_item.unit_factor`).
- [ ] **Step 4: Run** `manage.py test products sales receiving stock archive --noinput` → PASS (existing suites unchanged).
- [ ] **Step 5: Commit** `feat: product units data model`.

---

### Task 2: Units page, base unit field, stock text

**Files:** Create `products/views_units.py`, `templates/products/units.html`, `products/test_units_views.py`. Modify `products/urls.py`, `products/forms.py` (`ProductForm` + `base_unit`; new `ProductUnitForm`), `templates/products/product_list.html` (base unit input; "Units" link per row; stock cell `title` = `format_stock`), `templates/receiving/restock_list.html`, `templates/products/product_history.html`, `templates/stock/count_detail.html` (show `format_stock` text).

**Interfaces:** URL names `products:units` (`<int:pk>/units/`, GET list + POST add), `products:edit_unit` (`units/<int:unit_pk>/edit/`), `products:toggle_unit` (`units/<int:unit_pk>/toggle/`, POST). Products switch. Template filter `{% load units %}{{ product|stock_text }}` in `products/templatetags/units.py` wrapping `format_stock`. Product JSON payloads gain `base_unit`.

- [ ] **Step 1: Failing tests**: add/edit/deactivate a unit (`1 Case = 24 pieces` hint shown); validation (subTests: factor `1`, `0`, `10001`, `x`; name equal to base unit; duplicate name any case; barcode taken by a product and by another unit → `That barcode is already used by …`); second `for_receiving` unit unsets the first; other store's product/unit → 404; cashier without Products switch → redirect; base unit saved from the product modal and echoed; product list, restock list, product history and count screen contain `12 sacks + 7 kilos` for a product with stock 307 and a Sack of 25.
- [ ] **Step 2: Run** `manage.py test products.test_units_views --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test products receiving stock --noinput` → PASS; `node --check` the product list script.
- [ ] **Step 5: Commit** `feat: manage product units`.

---

### Task 3: Selling in units (till, held sales, receipt)

**Files:** Modify `sales/views.py` (`_product_payload`, `_pos_screen_context`, `_parse_lines`, `_checkout`, `resume_sale`), `templates/sales/create_sale.html` (cards' `data-units`, picker, scan map incl. unit barcodes, cart lines keyed by product+unit, `items-N-unit`), `templates/sales/receipt.html`. Test `sales/test_units.py`.

**Interfaces:** POST `items-N-unit` (`''` = base). `_parse_lines(post) -> list[tuple[int, int | None, int]]` merging repeats per `(product_id, unit_id)`. Product payloads gain `base_unit` and `units` (from `unit_payloads`). Cart line key `"{pid}:{unit_id or 'base'}"`. Receipt shows `unit_name` only when `unit_factor > 1` or the product has units.

- [ ] **Step 1: Failing tests** (Soap stock 50, Case factor 24 price 500.00 cost per piece 10.4167):
  - `test_sell_a_case`: one Case → stock 26; line `quantity 1, unit_name 'Case', unit_factor 24, base_quantity 24, unit_price 500.00, unit_cost 250.00`; total 500.00.
  - `test_base_and_case_share_stock`: 1 Case + 30 pieces with stock 50 → refused with the short copy (`requested 54 pieces, only 50`); nothing saved.
  - `test_foreign_or_inactive_unit_refused`: other product's unit id / inactive unit → inactive-unit copy, nothing saved.
  - `test_unit_barcode_in_payload_and_lookup`: `/api/products/?barcode=<case barcode>` returns Soap with `units` and a `scan_unit` id.
  - `test_held_sale_keeps_unit`: hold 1 Case → resume shows the Case line; deactivate the Case → resume lists it under removed.
  - `test_receipt_shows_unit_only_when_needed`: Case line shows `Case`; a plain product's receipt line is unchanged.
  - `test_best_sellers_rank_by_base_quantity`: 2 Cases outrank 30 pieces of another product.
- [ ] **Step 2: Run** `manage.py test sales.test_units --noinput` → FAIL.
- [ ] **Step 3: Implement.** Stock pre-check and locked update use summed base quantity per product; `select_for_update` products in pk order.
- [ ] **Step 4: Run** `manage.py test sales --noinput` → PASS; `node --check` the New Sale script.
- [ ] **Step 5: Commit** `feat: sell products in units`.

---

### Task 4: Refunds in units

**Files:** Modify `sales/views.py` (`refund_sale`), `templates/sales/refund_confirm.html`. Test `sales/test_units.py`.

**Interfaces:** `RefundItem.base_quantity` set to `qty × sale_item.unit_factor`; restock adds that.

- [ ] **Step 1: Failing tests**: `test_refund_a_case_restocks_24`; `test_refund_uses_snapshot_factor` (edit the Case factor to 12 after the sale → refund still restocks 24); `test_refund_page_shows_unit` (`2 Case`).
- [ ] **Step 2: Run** `manage.py test sales.test_units --noinput` → FAIL (new tests).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test sales --noinput` → PASS.
- [ ] **Step 5: Commit** `feat: refunds in units`.

---

### Task 5: Receiving in units

**Files:** Modify `receiving/forms.py` (`parse_lines` reads `lines-N-unit`, returns `(product, unit, quantity, unit_cost)`), `receiving/services.py` (`receive_delivery` lines are 4-tuples; `void_delivery`), `receiving/views.py` (`_product_payload` gains `units`, `base_unit`, `receiving_unit`; `_restock_lines` converts), `templates/receiving/new_delivery.html` (unit select per line, default `receiving_unit`; "= 77 bottles"; old → new cost per base), `templates/receiving/delivery_detail.html`, `receiving/restock.py` (row gains `order_unit`, `order_quantity`). Update existing receiving tests for the 4-tuple. Test `receiving/tests/test_units.py`.

**Interfaces:** `receive_delivery(*, supplier, delivered_on, receipt_number, notes, lines: list[tuple[Product, ProductUnit | None, int, Decimal]], user)`. Stock += `quantity × factor`; cost per base as in Global Constraints; void subtracts `quantity × unit_factor` and compares costs at 4 dp. Restock row: `order_unit` = product's `for_receiving` unit (or None), `order_quantity = ceil(suggested / factor)`; pre-fill uses them.

- [ ] **Step 1: Failing tests**: `test_receive_cases` (3 Case @ 540.00 → stock +72, cost 22.5000, line `unit_name 'Case', unit_factor 24`); `test_cost_rounds_to_four_places` (1 Case @ 250.00 → 10.4167); `test_void_cases` (stock back, cost restored); `test_unit_must_belong_to_product` (error `lines-0-unit`); `test_restock_converts_to_receiving_unit` (need 30, Case 24 → `order_quantity 2`, pre-fill line unit Case qty 2); `test_detail_shows_units`.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_units --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test receiving --noinput` → PASS; `node --check` the New delivery script.
- [ ] **Step 5: Commit** `feat: receive deliveries in units`.

---

### Task 6: Reports and archive in base units

**Files:** Modify `products/views.py` (history units), `products/figures.py`, `reports/tiles.py`, `reports/pnl.py`, `reports/performance.py`, `reports/charts.py` (units only), `archive/services.py` (copy the new fields), `archive/history.py` if it sums units. Test `reports/test_units.py`.

Rule: every `Sum('quantity')` (and `Sum('sale_item__quantity')` / refund units) that means **units** becomes `Sum('base_quantity')`; every money expression (`quantity × unit_price`, `quantity × unit_cost`) is unchanged. Archived sale/refund items copy `unit_name`, `unit_factor`, `base_quantity`.

- [ ] **Step 1: Failing tests**: one sale of 1 Case (24) + one sale of 6 pieces of Soap → product history total units 30, revenue right; dashboard products table units 30 and refunded units in base after refunding the Case; P&L units 30; archiving the sale keeps units 30 in history; COGS of the case sale equals 250.00.
- [ ] **Step 2: Run** `manage.py test reports.test_units --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test reports products archive sales --noinput` → PASS.
- [ ] **Step 5: Commit** `feat: reports count units sold in base units`.

---

### Task 7: Price checker

**Files:** Modify `price_checker/views.py`, `templates/price_checker/kiosk.html`. Test `accounts/test_security.py` (price checker class).

**Interfaces:** lookup by product barcode **or** an active unit's barcode (store from URL, as today); response gains `base_unit` and `units: [{name, price}]`; still no exact stock.

- [ ] **Step 1: Failing tests**: unit barcode finds the product and lists unit prices; inactive unit's barcode → 404; `stock` still absent.
- [ ] **Step 2: Run** `manage.py test accounts.test_security --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: price checker shows unit prices`.

---

### Task 8: Split base unit

**Files:** Create `products/split.py`, `templates/products/split_base_unit.html`, `products/test_split.py`. Modify `products/urls.py`, `products/views_units.py` (link + view), `templates/products/units.html`, `templates/products/product_history.html` (base unit changes list).

**Interfaces:** `split_base_unit(product, *, new_base: str, factor: int, user) -> BaseUnitChange` (main DB, one transaction, product row locked); `apply_split_to_archive(change) -> int` (rows updated; sets `archive_done`; no-op when already done). URL `products:split_base_unit` (`<int:pk>/units/split/`; GET preview, POST apply), managers/admins **and** Products switch. View calls `apply_split_to_archive` after the main transaction; on failure shows `Archived sales weren't updated yet.` with a Retry button (POST `retry=1`).

Split effects (spec "Splitting the base unit"): stock, `reorder_level`, `reorder_quantity` × n; price ÷ n (2 dp, half up); cost ÷ n (4 dp); each unit's factor × n; new unit from old base (name, factor n, old price, the product's barcode moved to it, product barcode cleared); `SaleItem.unit_factor` and `base_quantity` × n; `RefundItem.base_quantity` × n; `DeliveryLine.unit_factor` × n; `StockAdjustment.quantity_change` × n; `StockCountLine.expected` / `counted` × n; `BaseUnitChange` row. Archive: `BaseUnitChange` gains `archived_item_ids JSONField(default=list)` and `archived_refund_item_ids JSONField(default=list)`, filled by `split_base_unit` (read from the archive DB, before the main transaction commits) with the ids of that product's `ArchivedSaleItem` / `ArchivedRefundItem` rows existing at split time. `apply_split_to_archive` scales exactly those rows (`unit_factor`, `base_quantity` × n) in one archive-DB transaction and sets `archive_done`; it does nothing when `archive_done` is already True. Rows archived after the split are copied from the already-scaled main rows, so they are never in the list.

- [ ] **Step 1: Failing tests** (Rice: base `kilo`, stock 100, price 55.00, cost 50.0000, level 10, qty 40, barcode `4801`, unit Sack factor 25; one past sale of 3 kilo; one delivery; one loss −2; one archived sale of 4 kilo):
  - `test_split_scales_everything`: split into `½ kilo` × 2 → stock 200, price 27.50, cost 25.0000, level 20, qty 80, Sack factor 50, new unit `kilo` factor 2 price 55.00 barcode `4801`, product barcode None; past sale line `unit_factor 2, base_quantity 6`, money unchanged; loss −4; delivery line factor 2; product history units sold unchanged in meaning (6 half-kilos).
  - `test_archive_step_scales_once`: after split, archived line `base_quantity 8`; calling `apply_split_to_archive` again leaves 8.
  - `test_refused_on_open_count`: copy as in Global Constraints; nothing changed.
  - `test_managers_only`: stockman/cashier with Products switch → refused.
  - `test_preview_warns`: GET shows the before/after numbers and `This can't be undone.`
- [ ] **Step 2: Run** `manage.py test products.test_split --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test products --noinput` → PASS, then full suite `manage.py test --noinput` → all PASS.
- [ ] **Step 5: Commit** `feat: split a product's base unit`.
