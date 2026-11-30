# Reorder Levels and Restock List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give each product its own reorder level and quantity, make every low-stock display use it, raise quiet alerts, and add a supplier-grouped restock list that can be printed, downloaded or turned into a pre-filled delivery.

**Architecture:** Two nullable fields on `products.Product` plus one shared rule module `products/stock_levels.py` that every low-stock display calls. The restock list is a query module `receiving/restock.py` (latest delivery line per product via subquery) with a page, CSV and a pre-fill hand-off to the existing New delivery screen. Alerts are a context processor (sidebar badge) and a Dashboard panel.

**Tech Stack:** Django 6, SQLite (dev + tests) / Postgres, server-rendered templates with inline scripts, Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-30-reorder-levels-design.md` (read it with this plan).

## Global Constraints

- Paths relative to `pos_system/` unless they start with `docs/`.
- Tests from `pos_system/` (bash): `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput`; always pass labels; full suite only in Task 6. (The dev `.env` now has `DATABASE_URL` commented out, so the prefix is belt-and-braces.)
- Fixtures: `tenants/test_utils.py`, `receiving/tests/helpers.py` (`make_supplier`, `make_delivery`). Classes touching the dashboard or product history declare `databases = {'default', 'archive'}`. Wrap direct `.objects` use in `tenant_context`.
- `DEFAULT_REORDER_LEVEL = 5`. Effective level = `reorder_level` if not None else 5.
- **Needs reorder** = `is_active` and `stock <= effective level`. **Out** = `stock == 0`. **Low** = needs reorder and `stock > 0`. Bands: `'out' | 'low' | 'in'`.
- **Suggested order** = `reorder_quantity` if set, else `max(2 × level − stock, 1)`.
- **Unit cost is `Product.cost` everywhere** (column, estimates, CSV, pre-fill). Supplier and last delivery date come from the product's latest non-voided `DeliveryLine` using `receiving.services.LATEST_FIRST`.
- Copy: hint `Leave blank to use 5`; group for undelivered products `No supplier yet` (always last); level marker `(default)`; estimate note `{n} item(s) without a cost not included`; Dashboard panel title `Needs reordering`, link `See restock list ({n})`.
- Access: restock list, CSV, Start delivery, badge = `can_access_receiving`; Dashboard panel = Dashboard view **and** `can_access_receiving`; editing levels = Products modal.

## Review Focus

1. **Reorder level 0** → flagged only when out of stock (test in Task 1).
2. **Inactive product at or below its level** → never flagged, never on the restock list or badge (tests in Tasks 1 and 3).
3. **Tampered pre-fill URL** (other store's ids, inactive products, garbage or huge quantities, inactive supplier) → bad items ignored, page loads, nothing saved (test in Task 5).
4. **Supplier deactivated since its last delivery** → its group still shows, without a Start delivery button (test in Task 4).
5. **Negative, decimal or text reorder values** in the product modal → field errors, nothing saved (test in Task 2).

---

### Task 1: Fields and the shared rule

**Files:** Modify `products/models.py`; create `products/migrations/00NN_product_reorder_fields.py` (makemigrations), `products/stock_levels.py`, `products/test_stock_levels.py`.

**Interfaces — Produces:**
- `Product.reorder_level = PositiveIntegerField(null=True, blank=True)`, `Product.reorder_quantity = PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])`.
- `products.stock_levels`: `DEFAULT_REORDER_LEVEL = 5`; `effective_level(product) -> int`; `stock_band(product) -> str`; `needs_reorder(product) -> bool`; `needs_reorder_filter() -> Q` (`Q(is_active=True) & Q(stock__lte=Coalesce(F('reorder_level'), Value(5)))`); `suggested_order(product) -> int`.
- `Product` properties delegating to them: `effective_reorder_level`, `stock_band`, `needs_reorder`, `suggested_order` (for templates).

- [ ] **Step 1: Failing tests** `StockLevelTests`:
  - `test_default_level_matches_todays_rule`: no level → stock 5 `low`, 6 `in`, 0 `out`.
  - `test_own_level`: level 20 → stock 20 `low`, 21 `in`.
  - `test_level_zero_only_when_out`: level 0 → stock 1 `in`, `needs_reorder` False; stock 0 `out`, True.
  - `test_filter_matches_helper_and_skips_inactive`: mixed products under `tenant_context` → `Product.objects.filter(needs_reorder_filter())` equals those where `needs_reorder(p)`; an inactive product at stock 0 excluded.
  - `test_suggested_order`: quantity 24 → 24; no quantity, level 10, stock 3 → 17; level 0 stock 0 → 1.
- [ ] **Step 2: Run** `manage.py test products.test_stock_levels --noinput` → FAIL.
- [ ] **Step 3: Implement**, `makemigrations products`, then `manage.py migrate` (dev SQLite).
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: per-product reorder level and quantity`.

---

### Task 2: Use the rule everywhere, and edit it in the product modal

**Files:** Modify `products/forms.py` (fields), `products/views.py` (list chips/filters, add/edit JSON payload), `templates/products/product_list.html` (modal inputs, `data-level` on rows, JS `stockClass`), `templates/sales/create_sale.html` (grid badge), `price_checker/views.py` (`stock_status`), `templates/products/product_history.html` (header band), `reports/tiles.py` (`product_rows` adds `'band'`), `templates/sales/_dashboard_product_row.html`. Test `products/tests.py`, `accounts/test_security.py`.

**Interfaces:** Consumes Task 1. Produces add/edit JSON `product` payload gaining `reorder_level` / `reorder_quantity` (`''` when None); rows carry `data-level="{{ p.effective_reorder_level }}"`; JS `stockClass(n, level)`.

Product list chips: `low_count` = needs-reorder and stock > 0; `out` = stock 0; `attention` = needs reorder; `low` filter = needs reorder and stock > 0 (all via `needs_reorder_filter()`, keeping the active/inactive view rules). Price checker: `stock_status(product)` takes the product and returns `stock_band(product)`. Modal: two optional number inputs after Stock, labels `Reorder level` / `Reorder quantity`, hint `Leave blank to use 5`; posted as `reorder_level` / `reorder_quantity`.

- [ ] **Step 1: Failing tests**:
  - `ReorderFieldTests.test_add_and_edit_save_levels`: add with `reorder_level='12'`, `reorder_quantity='24'` → saved and echoed; edit to `''` → None.
  - `ReorderFieldTests.test_bad_values_refused` (subTests `-1`, `1.5`, `x` for both; `0` for quantity) → `success False`, error on that field, nothing changed.
  - `ReorderFieldTests.test_low_chip_uses_each_products_level`: Soap stock 8 level 10, Rice stock 4 no level, Salt stock 4 level 2 → `/products/?stock=low` lists Soap and Rice only; `low_count == 2`.
  - `ReorderFieldTests.test_sale_grid_and_history_use_level`: Soap stock 8 level 10 → New Sale page shows `8 left`; history page shows the low band.
  - In `accounts/test_security.py` price-checker class: `test_stock_band_uses_reorder_level`: level 10, stock 8 → `low`; stock 11 → `in`; existing exact-stock-not-disclosed test still passes.
- [ ] **Step 2: Run** `manage.py test products.tests.ReorderFieldTests accounts.test_security --noinput` → FAIL.
- [ ] **Step 3: Implement.** Keep the stale-edit guard (`original_stock`, `original_cost`) untouched.
- [ ] **Step 4: Run** `manage.py test products accounts.test_security sales.tests reports --noinput` → PASS; `node --check` the product list script.
- [ ] **Step 5: Commit** `feat: low stock follows each product's reorder level`.

---

### Task 3: Restock query

**Files:** Create `receiving/restock.py`, `receiving/tests/test_restock.py`.

**Interfaces — Produces:** `restock_groups(*, supplier_id: int | None = None, out_only: bool = False) -> list[dict]` (store-scoped via `.objects`). Each group: `{'supplier': Supplier | None, 'rows': [row], 'estimate': Decimal, 'uncosted': int}`; each row: `{'product', 'stock', 'level', 'level_is_default', 'suggested', 'unit_cost' (Decimal|None), 'last_delivered_on' (date|None)}`. Groups by supplier name, `No supplier yet` (`supplier None`) last; rows by product name. `supplier_id` keeps only that group; `out_only` keeps stock 0. One query for products (annotate latest supplier id / delivered_on with `Subquery(... .order_by(*LATEST_FIRST).values(...)[:1])`) plus one for suppliers.

- [ ] **Step 1: Failing tests** (Acme delivered Soap last week and Rice yesterday, Bolt delivered Soap today ⇒ Soap → Bolt; Salt never delivered; a voided Bolt delivery of Rice is ignored):
  - `test_groups_by_latest_non_voided_supplier`: groups `['Acme', 'Bolt', None]` with Rice, Soap, Salt.
  - `test_rows_values`: Soap stock 3 level 10 no qty cost 12.50 → `suggested 17`, `unit_cost 12.50`, `level_is_default False`, `last_delivered_on` today.
  - `test_estimate_skips_uncosted`: Bolt estimate `Decimal('212.50')`, Acme `uncosted 1`.
  - `test_excludes_ok_and_inactive`: a product above level and an inactive one at 0 never appear.
  - `test_filters`: `supplier_id=acme.pk` → only Acme; `out_only=True` → only stock-0 rows.
  - `test_query_count_flat`: `assertNumQueries` same for 3 and 15 products.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_restock --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: restock list query`.

---

### Task 4: Restock page, CSV, print

**Files:** Modify `receiving/views.py` (`restock_list`), `receiving/urls.py`, `templates/receiving/_tabs.html`. Create `templates/receiving/restock_list.html`, `receiving/tests/test_restock_views.py`.

**Interfaces:** Consumes `restock_groups`. Produces URL `receiving:restock_list` (`restock/`), `?supplier=<id>` (via `parse_pk`), `?out=1`, `?format=csv`.

Page: tab "Restock list" (after New delivery) for anyone with the switch; filters (supplier select, "Out of stock only"); per group a header (supplier name, estimate, uncosted note), table (product, stock, level with `(default)`, suggested, unit cost, last delivery), and a **Start delivery** link to `receiving:new_delivery` with the pre-fill query (Task 5 format) only when the supplier is active; a Print button (`window.print()`) and Download CSV link keeping filters; `@media print` hides sidebar, topbar, filters and buttons. CSV columns exactly: `Supplier, Product, Barcode, Stock, Reorder level, Suggested order, Unit cost, Last delivery`, filename `restock-YYYY-MM-DD.csv`, supplier blank for `No supplier yet`.

- [ ] **Step 1: Failing tests**: `test_stockman_sees_grouped_list` (supplier names, `No supplier yet`, `(default)`); `test_without_switch_refused` (302, CSV 302); `test_filters_and_bad_values_ignored` (`?supplier=²`, `?supplier=999999`, `?out=1`); `test_csv` (header row exactly, one row per product, filename); `test_start_delivery_only_for_active_suppliers` (link for Acme; none for an inactive Bolt; none for `No supplier yet`); `test_empty_state` (`Nothing needs reordering`).
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_restock_views --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS.
- [ ] **Step 5: Commit** `feat: restock list page with print and CSV`.

---

### Task 5: Start delivery pre-fill

**Files:** Modify `receiving/views.py` (`new_delivery` GET), `templates/receiving/new_delivery.html`. Test `receiving/tests/test_new_delivery.py`.

**Interfaces:** Produces GET `receiving:new_delivery?supplier=<id>&items=<pid>:<qty>,<pid>:<qty>` (Task 4 builds it with `suggested`). `new_delivery` parses with `parse_pk`; keeps at most 200 items; drops unknown, inactive, other-store or duplicate products and quantities that aren't 1..MAX_INT; preselects the supplier only if active and in this store; passes `initial_lines` (list of the receiving `_product_payload` plus `quantity`) via `json_script`. The page's JS adds each as a line on load (quantity set, cost pre-filled as today). Saving is unchanged.

- [ ] **Step 1: Failing tests** in `NewDeliveryTests`: `test_prefill_from_restock_list` (two items → `initial_lines` with quantities, supplier selected in HTML, no Delivery rows); `test_prefill_ignores_bad_items` (other store's product, inactive product, `²`, `0`, `99999999999`, `garbage`, duplicate, inactive supplier → only the valid item remains, supplier not selected, 200 OK, nothing saved).
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_new_delivery --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** same → PASS; `node --check` the page script.
- [ ] **Step 5: Commit** `feat: start a delivery from the restock list`.

---

### Task 6: Alerts (sidebar badge, Dashboard panel)

**Files:** Create `receiving/context_processors.py`, `templates/sales/_reorder_panel.html`, `receiving/tests/test_alerts.py`. Modify `pos_system/settings.py` (context processor), `templates/base.html` (badge), `sales/views.py` (`dashboard` context), `templates/sales/dashboard.html`.

**Interfaces:** Produces template variable `reorder_count` (int; 0 when not applicable) from `receiving.context_processors.reorder_alerts(request)` — computed only for authenticated users in a POS session whose profile has `can_access_receiving`, with one `COUNT` using `needs_reorder_filter()`. Dashboard context `reorder_items` (≤ 5 products: out first, then `stock / max(level, 1)` ascending, then name) and `reorder_total`, only when the user has the Receiving switch.

Badge: `<span class="nav-badge fig" aria-label="{n} items need reordering">{n}</span>` inside the Receiving nav item when `reorder_count`. Panel on the Dashboard: title `Needs reordering`, rows (name, stock, level), link `See restock list ({n})` to `receiving:restock_list`; hidden when empty.

- [ ] **Step 1: Failing tests**: `test_badge_counts_for_receiving_users_only` (stockman sees `aria-label="2 items need reordering"`; cashier without switch sees no badge and the processor runs no query — `assertNumQueries` equal with and without low products); `test_badge_hidden_when_nothing_low`; `test_dashboard_panel_order_and_link` (out item first, link text with total); `test_dashboard_panel_hidden_without_receiving` (manager with Receiving off).
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_alerts --noinput` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test receiving products --noinput` → PASS, then the full suite `manage.py test --noinput` → all PASS.
- [ ] **Step 5: Commit** `feat: reorder alerts in the sidebar and on the Dashboard`.
