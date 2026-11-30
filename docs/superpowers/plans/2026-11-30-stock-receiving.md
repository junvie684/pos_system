# Stock Receiving Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Record supplier deliveries (supplier, date, receipt number, item quantities and unit costs) so stock and product costs change through a traceable record instead of hand edits.

**Architecture:** A new Django app `receiving` holds `Supplier`, `Delivery`, `DeliveryLine` (all `TenantModel`) and a `services.py` with the two state-changing operations (`receive_delivery`, `void_delivery`) plus the cost rule, each in one transaction with product rows locked. Views are thin; the receiving screen is a JS-built line list posting to a JSON endpoint, like the existing product modals. A new access switch `can_access_receiving` gates it.

**Tech Stack:** Django 6, SQLite/Postgres, server-rendered templates on `templates/base.html`, vanilla JS, Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-30-stock-receiving-design.md` (read it with this plan).

## Global Constraints

- All paths below are relative to `pos_system/` (the Django project dir) unless they start with `docs/`.
- Run tests from `pos_system/`: `& ..\.venv\Scripts\python.exe manage.py test <labels> --noinput` (PowerShell). Final task runs the whole suite.
- Every new model extends `tenants.base_model.TenantModel`. POS views query with `.objects` (store-scoped, fails closed). Services take model instances and query with `all_objects.filter(tenant_id=...)` so they work outside a request.
- Tests that call services or `.objects` directly wrap them in `tenants.middleware.tenant_context(tenant.id)`. Use fixtures from `tenants/test_utils.py` (`make_tenant`, `make_user`, `make_product`, `make_sale`, `pos_login`). Test classes touching product history declare `databases = {'default', 'archive'}`.
- Views use existing decorators from `accounts/decorators.py`: `feature_required('can_access_receiving')` for receiving pages; `manager_or_admin_required` for supplier management and void.
- `Product.stock` is a `PositiveIntegerField`; nothing may push it below 0.
- Product FK on delivery lines is `on_delete=PROTECT`; user FKs are `on_delete=SET_NULL, null=True`.
- Money: `DecimalField(max_digits=10, decimal_places=2)`, shown as `₱1,234.50` like existing pages.
- Delivery date: required, defaults to today (`timezone.localdate()`), never in the future.
- Quantity: whole number ≥ 1. Unit cost: ≥ 0, at most 2 decimals.
- "Latest" delivery line for a product = non-voided line ordered by `delivery__delivered_on` desc, then `delivery__recorded_at` desc, then `pk` desc.
- Exact copy fixed by the spec:
  - Void blocked: `Can't void: {name}: {sold} of {qty} already sold.` one line per product, where `sold = qty - product.stock`, followed by `Fix the stock by hand instead.`
  - Stale product edit: `This product's stock or cost changed since you opened it (a delivery or sale). Reload and try again.`
- Templates follow `DESIGN.md` and the patterns in `templates/products/product_list.html` / `product_history.html`.

## Review Focus

1. **Same product scanned twice on one delivery** → the screen focuses the existing line; the server rejects a payload with a duplicate product (test in Task 5).
2. **IDs from another store, or a deactivated supplier/product, posted to the save endpoint** → rejected with a field error, nothing saved (tests in Task 5).
3. **Bad numbers** (quantity 0, negative, non-numeric, cost `1.234`, cost `-1`) → error naming the line, nothing saved, stock untouched (test in Task 5).
4. **Voiding the same delivery twice** (two tabs) → second void refused, stock subtracted once (test in Task 3).
5. **Double-click on Save** → only one delivery; the JS disables the Save button while the request is in flight (manual check in Task 5; no automated test).

---

### Task 1: Receiving access switch

**Files:**
- Modify: `accounts/models.py` (add field), `accounts/decorators.py` (`FEATURE_NAMES`)
- Create: `accounts/migrations/0006_userprofile_can_access_receiving.py`
- Modify: `tenants/store_users.py` (`PERMISSION_FIELDS`), `tenants/admin_views.py` (`_permissions_from_user`), `tenants/test_utils.py` (`ROLE_ACCESS`)
- Modify: `templates/partials/store_users_modals.html`, `store_users_js.html`, `store_users_table.html`
- Test: `accounts/tests.py`

**Interfaces:**
- Produces: `UserProfile.can_access_receiving: bool`; `FEATURE_NAMES['can_access_receiving'] == 'Receiving'`; `ROLE_ACCESS['manager']` and `['admin']` include `can_access_receiving=True`.

- [ ] **Step 1: Write failing tests** in `accounts/tests.py`, class `ReceivingSwitchTests`:
  - `test_manager_and_admin_get_receiving_by_default`: `make_user(tenant, 'm', role='manager').profile.can_access_receiving` is `True`; same for admin; cashier `False`.
  - `test_store_user_form_saves_the_switch`: as an admin, create a cashier through the User management endpoint with `can_access_receiving='1'` (copy the POST shape from the existing create-user test in `accounts/tests.py`/`accounts/test_security.py`); the new profile has `can_access_receiving=True`, and the JSON row payload includes `'can_access_receiving': True`.
  - `test_new_store_owner_gets_receiving`: `_permissions_from_user(owner, is_owner=True)['can_access_receiving']` is `True` for a superuser.
- [ ] **Step 2: Run** `manage.py test accounts.tests.ReceivingSwitchTests --noinput`. Expected: FAIL (no field).
- [ ] **Step 3: Implement.** `can_access_receiving = models.BooleanField(default=False)` on `UserProfile`. Migration 0006 mirrors `0005_userprofile_can_access_dashboard.py`: `AddField` then `RunPython` granting it to `is_staff` or `is_superuser` profiles. Add to `PERMISSION_FIELDS`, `FEATURE_NAMES`, `_permissions_from_user` (`user.is_staff or user.is_superuser`), `ROLE_ACCESS` admin/manager. User form: add a "Receiving" checkbox (`add-perm-receiving`, `edit-perm-receiving`) beside "Cash closing report"; in `store_users_js.html` add `'receiving'` to the `fields` array and role default rows (manager/admin `true`, cashier `false`), to the payload builder, to the access label list, and as a new trailing `openEditModal` argument (update both callers: `store_users_js.html:95` and `store_users_table.html:41`); show a `<span>Receiving</span>` in the access column.
- [ ] **Step 4: Run** the Step 2 command plus `manage.py test accounts tenants --noinput`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Receiving access switch for store users`.

---

### Task 2: Receiving app and models

**Files:**
- Create: `receiving/__init__.py`, `receiving/apps.py`, `receiving/models.py`, `receiving/admin.py` (register the three models read-only-friendly, like `products/admin.py`), `receiving/migrations/0001_initial.py` (via `makemigrations`)
- Modify: `pos_system/settings.py` (`INSTALLED_APPS` add `'receiving'` after `'products'`), `tenants/admin_views.py` (`delete_store`)
- Test: `receiving/tests/__init__.py`, `receiving/tests/test_models.py`

**Interfaces:**
- Produces:
  - `Supplier(TenantModel)`: `name CharField(120)`, `contact_person CharField(120, blank=True)`, `phone CharField(40, blank=True)`, `note TextField(blank=True)`, `is_active BooleanField(default=True)`, `created_at DateTimeField(auto_now_add=True)`. `Meta.constraints = [UniqueConstraint(Lower('name'), 'tenant_id', name='receiving_supplier_name_per_store')]`, `ordering = ['name']`. `__str__` → name.
  - `Delivery(TenantModel)`: `supplier FK(Supplier, PROTECT, related_name='deliveries')`, `delivered_on DateField`, `receipt_number CharField(60, blank=True)`, `notes TextField(blank=True)`, `recorded_by FK(User, SET_NULL, null=True, related_name='+')`, `recorded_at DateTimeField(auto_now_add=True)`, `voided_at DateTimeField(null=True, blank=True)`, `voided_by FK(User, SET_NULL, null=True, blank=True, related_name='+')`, `void_reason CharField(200, blank=True)`. Properties: `is_voided -> bool`, `total_cost -> Decimal` (Σ line totals). `ordering = ['-delivered_on', '-recorded_at', '-pk']`.
  - `DeliveryLine(TenantModel)`: `delivery FK(Delivery, CASCADE, related_name='lines')`, `product FK(Product, PROTECT, related_name='delivery_lines')`, `quantity PositiveIntegerField(validators=[MinValueValidator(1)])`, `unit_cost DecimalField(10,2, validators=[MinValueValidator(0)])`, `previous_cost DecimalField(10,2, null=True, blank=True)`. Property `line_total -> Decimal`. Constraint `UniqueConstraint('delivery', 'product', name='receiving_one_line_per_product')`.

- [ ] **Step 1: Write failing tests** `SupplierModelTests` / `DeliveryModelTests`:
  - `test_supplier_names_unique_per_store_ignoring_case`: creating `'ACME'` after `'Acme'` in store A raises `IntegrityError`; `'Acme'` in store B is fine.
  - `test_store_only_sees_its_own_suppliers`: under `tenant_context(a.id)`, `Supplier.objects.count() == 1` with one supplier in each of two stores.
  - `test_total_cost_and_voided_flag`: delivery with lines (3 × 10.00) and (2 × 2.50) → `total_cost == Decimal('35.00')`; `is_voided` False until `voided_at` set.
  - `test_product_with_deliveries_cannot_be_deleted`: `product.delete()` raises `ProtectedError`.
  - `test_delete_store_removes_receiving_data`: platform admin POSTs to the delete-store URL (copy from `tenants/tests.py`'s delete test) for a store with a supplier, delivery and line → all gone, no `ProtectedError`.
- [ ] **Step 2: Run** `manage.py test receiving --noinput`. Expected: FAIL (no app).
- [ ] **Step 3: Implement** models, `makemigrations receiving`, settings entry. In `delete_store`, before `Product.all_objects...delete()`: `Delivery.all_objects.filter(tenant_id=tenant.id).delete()` (cascades lines), then `Supplier.all_objects.filter(tenant_id=tenant.id).delete()`. Note: `Sale` deletion must stay before `Product` as today.
- [ ] **Step 4: Run** `manage.py test receiving tenants --noinput`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: suppliers, deliveries and delivery lines`.

---

### Task 3: Receive and void services (the cost rule)

**Files:**
- Create: `receiving/services.py`
- Test: `receiving/tests/test_services.py`

**Interfaces:**
- Consumes: Task 2 models.
- Produces:
  - `class ReceivingError(Exception)` with `.errors: dict[str, list[str]]` (keys: field names, `'lines-<i>-<field>'`, or `'__all__'`).
  - `class VoidBlocked(Exception)` with `.messages: list[str]` (the exact void copy lines from Global Constraints).
  - `receive_delivery(*, supplier: Supplier, delivered_on: date, receipt_number: str, notes: str, lines: list[tuple[Product, int, Decimal]], user: User) -> Delivery`
  - `void_delivery(delivery: Delivery, *, user: User, reason: str) -> None` (raises `ReceivingError({'__all__': ['This delivery is already voided.']})` if voided; `ReceivingError({'reason': ['Give a reason.']})` if blank).
  - `latest_line(product: Product) -> DeliveryLine | None` (non-voided, ordering from Global Constraints).

Rules (from the spec):
- `receive_delivery`, inside `transaction.atomic()`: lock the products (`Product.all_objects.select_for_update().filter(pk__in=...)`), create delivery and lines, set each line's `previous_cost` to the product's cost at that moment, `stock += quantity`. Set `product.cost = unit_cost` **unless** the product has a non-voided line on another delivery with `delivered_on` later than this one. Save products with `update_fields=['stock', 'cost']`.
- `void_delivery`, inside `transaction.atomic()`: re-fetch the delivery with `select_for_update()` and re-check `voided_at` (handles two tabs); lock products; if any `product.stock < line.quantity`, raise `VoidBlocked` listing every short product and change nothing. Otherwise subtract quantities, set `voided_at/by/reason`, then for each product whose current `cost == line.unit_cost`: set cost to `latest_line(product).unit_cost`, or if none remain, to the `previous_cost` of the product's **first-recorded** line (lowest `pk`, voided or not). Leave cost alone when it differs from the voided line's cost.

- [ ] **Step 1: Write failing tests** (one store, one manager, product Soap stock 10 cost 10.00 unless stated):
  - `test_receive_adds_stock_and_sets_cost`: receive 24 @ 12.00 → stock 34, cost 12.00, line `previous_cost == 10.00`, `recorded_by == manager`.
  - `test_receive_product_without_cost_records_none_previous`: product cost None → `previous_cost is None`, cost becomes unit cost.
  - `test_backdated_delivery_keeps_newer_cost`: receive @ 12.00 dated today; then receive @ 9.00 dated yesterday → cost stays 12.00, stock increased by both.
  - `test_failure_midway_saves_nothing`: two lines, with `DeliveryLine.save` patched to raise on the 2nd call → exception, no `Delivery` rows, first product's stock unchanged.
  - `test_void_subtracts_stock_and_restores_cost`: receive 24 @ 12.00, void → stock 10, cost 10.00, `voided_by`, `void_reason` set.
  - `test_void_keeps_hand_edited_cost`: receive @ 12.00, set cost 13.00 by hand, void → cost 13.00.
  - `test_voids_in_any_order_never_land_on_voided_cost`: A (10→12), B (12→15); void A → cost 15; void B → cost 10.00 (not 12).
  - `test_void_falls_back_to_latest_remaining`: A (@12, yesterday), B (@15, today); void B → cost 12.00.
  - `test_void_blocked_when_units_sold`: receive 24 into a product with stock 0, then set stock to 12 (sold) → `VoidBlocked` with `messages == ["Can't void: Soap: 12 of 24 already sold."]`, stock still 12, delivery not voided.
  - `test_void_twice_refused`: second `void_delivery` raises `ReceivingError`; stock subtracted once.
  - `test_void_needs_reason`: `reason='  '` → `ReceivingError` with `'reason'`.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_services --noinput`. Expected: FAIL (no module).
- [ ] **Step 3: Implement** `receiving/services.py` per the signatures and rules above. (The view composes the final message with `Fix the stock by hand instead.`; `VoidBlocked.messages` holds only the per-product lines.)
- [ ] **Step 4: Run** Step 2 command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: receive and void deliveries with the latest-cost rule`.

---

### Task 4: Supplier management pages

**Files:**
- Create: `receiving/urls.py`, `receiving/forms.py` (`SupplierForm`), `receiving/views_suppliers.py`, `templates/receiving/supplier_list.html`, `templates/receiving/supplier_form.html`
- Modify: `pos_system/urls.py` (`path('receiving/', include('receiving.urls'))`)
- Test: `receiving/tests/test_suppliers.py`

**Interfaces:**
- Produces: `app_name = 'receiving'`; URL names `supplier_list` (`suppliers/`), `add_supplier` (`suppliers/add/`), `edit_supplier` (`suppliers/<int:pk>/edit/`), `toggle_supplier` (`suppliers/<int:pk>/toggle/`, POST only). `SupplierForm(ModelForm)` fields `name, contact_person, phone, note`; `clean_name` strips and rejects a case-insensitive duplicate in the current store (excluding self) with `A supplier with this name already exists.`

- [ ] **Step 1: Write failing tests**:
  - `test_manager_adds_edits_and_deactivates`: POST add → row exists; POST edit changes phone; POST toggle → `is_active False`; toggle again → `True`.
  - `test_duplicate_name_shows_error`: add `'acme '` when `'Acme'` exists → 200 with the error text, still one supplier.
  - `test_stockman_cannot_manage_suppliers`: cashier with `can_access_receiving=True` → GET list and POST add both redirect, nothing created.
  - `test_other_stores_supplier_is_404`: edit URL with store B's supplier pk → 404.
  - `test_list_shows_inactive_marked`: an inactive supplier is listed with "Inactive".
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_suppliers --noinput`. Expected: FAIL.
- [ ] **Step 3: Implement** with `manager_or_admin_required`; plain server-rendered pages (list with Add button; form page for add/edit; toggle button per row posting with CSRF). Success messages via `messages.success`, matching existing toasts.
- [ ] **Step 4: Run** Step 2 command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: supplier list for managers`.

---

### Task 5: Receiving screen (record a delivery)

**Files:**
- Create: `receiving/views.py` (`new_delivery`, `product_lookup`), `templates/receiving/new_delivery.html`, `static/receiving/new_delivery.js`
- Modify: `receiving/forms.py` (add `DeliveryForm`, `parse_lines`), `receiving/urls.py`
- Test: `receiving/tests/test_new_delivery.py`

**Interfaces:**
- Consumes: `receive_delivery`, `ReceivingError` (Task 3); `Supplier` (Task 2).
- Produces:
  - URL `new_delivery` (`new/`): GET renders the screen; POST (AJAX) returns `{"success": true, "redirect": "/receiving/<pk>/"}` or `{"success": false, "errors": {...}}` (status 200, same shape as product modals).
  - URL `product_lookup` (`api/products/`): `?barcode=` exact or `?q=` (name/barcode icontains, max 20, ordered by name), active products only → `{"products": [{"id", "name", "barcode", "price", "cost", "stock"}]}`; `price`/`cost` as `"12.00"` strings, `cost` `""` when None. Both views `feature_required('can_access_receiving')`.
  - `DeliveryForm(forms.Form)`: `supplier` (ModelChoiceField, queryset `Supplier.objects.filter(is_active=True)` set in `__init__`), `delivered_on` (DateField, initial today, `clean` rejects > `timezone.localdate()` with `The delivery date can't be in the future.`), `receipt_number` (max 60, optional), `notes` (optional).
  - `parse_lines(data: QueryDict) -> tuple[list[tuple[Product, int, Decimal]], dict[str, list[str]]]` reading `lines-TOTAL_FORMS`, `lines-<i>-product`, `lines-<i>-quantity`, `lines-<i>-unit_cost`; products via `Product.objects.filter(is_active=True)`. Errors: `__all__` `Add at least one item.` when empty; `lines-<i>-product` `Unknown product.` / `This product is already on the delivery.`; `lines-<i>-quantity` `Enter a whole number of 1 or more.`; `lines-<i>-unit_cost` `Enter a cost of 0 or more, with at most 2 decimals.`

Screen behaviour (spec "Receiving screen"): header fields; scan box (Enter with a barcode → `?barcode=`) and name search (`?q=`, debounced) adding lines; adding a product already listed focuses that line's quantity; each line shows name, quantity input, unit cost input pre-filled with current cost, `old → new` cost text, remove button; line gets class `is-loss` (red) when cost ≥ selling price, with text `cost ₱X, sells for ₱Y`; running total; Save disabled while a request is in flight; errors shown next to fields. Managers (`user.is_staff or user.is_superuser`) see a "New product" link to `products:product_list` with `target="_blank" rel="noopener"`; others see a hint to list missing items in Notes.

- [ ] **Step 1: Write failing tests** (stockman = cashier with `can_access_receiving=True`):
  - `test_stockman_records_a_delivery`: POST supplier, today, receipt `'DR-1001'`, two lines → `success`, redirect to the new delivery, stock and cost updated.
  - `test_cashier_without_switch_is_refused`: AJAX POST → 403 JSON, nothing saved; GET → redirect.
  - `test_lookup_returns_cost_only_with_switch`: with switch, `?barcode=` returns `cost "10.00"`; without switch → 403.
  - `test_rejects_bad_lines` (subTests): quantity `0`, `-1`, `abc`; cost `-1`, `1.234`; each → `success False`, error key `lines-0-quantity` / `lines-0-unit_cost`, no `Delivery` rows, stock unchanged.
  - `test_rejects_duplicate_product`: same product twice → error on `lines-1-product`.
  - `test_rejects_other_store_and_inactive`: store B's product → `lines-0-product`; store B's supplier or an inactive supplier → `supplier` error.
  - `test_rejects_future_date_and_empty_delivery`: tomorrow → `delivered_on` error; zero lines → `__all__` `Add at least one item.`
  - `test_new_product_link_only_for_managers`: manager GET contains `New product`; stockman GET doesn't.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_new_delivery --noinput`. Expected: FAIL.
- [ ] **Step 3: Implement** views, forms, template and JS. Reuse the scan/search input styling from `templates/sales/create_sale.html`; JS posts `FormData` with the CSRF header the way `product_list.html`'s `postForm` does.
- [ ] **Step 4: Run** Step 2 command. Expected: PASS.
- [ ] **Step 5: Manual check** with `manage.py runserver`: scan the same barcode twice (focuses existing line), a cost above price turns red, double-click Save creates one delivery.
- [ ] **Step 6: Commit** `feat: record a supplier delivery`.

---

### Task 6: Delivery history, detail and void

**Files:**
- Modify: `receiving/views.py` (`delivery_list`, `delivery_detail`, `void`), `receiving/urls.py`
- Create: `templates/receiving/delivery_list.html`, `templates/receiving/delivery_detail.html`
- Test: `receiving/tests/test_history.py`

**Interfaces:**
- Consumes: `void_delivery`, `VoidBlocked`, `ReceivingError` (Task 3).
- Produces: URL names `delivery_list` (`''`), `delivery_detail` (`<int:pk>/`), `void_delivery` (`<int:pk>/void/`, POST, `manager_or_admin_required`, field `reason`; redirects to detail with a success or error message).

Behaviour (spec "Delivery history", "After saving", "Voiding"): list newest first (model ordering), 25 per page, columns date, supplier, receipt no., items, total cost, received by, `Voided` badge; filters `supplier`, `product`, `date_from`, `date_to` (bad dates ignored, as in `product_sales_history`); annotate item count and total in the query (no per-row queries). Detail: header, lines (product, qty, unit cost, previous cost, line total), notes, void info; a "Cost went up" box listing lines with `previous_cost is not None and unit_cost > previous_cost`, each linking to `{% url 'products:product_list' %}?q=<name>` only if `user.profile.can_access_products`; void form (reason input) only for managers/admins on non-voided deliveries. Void blocked message = `VoidBlocked.messages` joined with newline, then `Fix the stock by hand instead.`

- [ ] **Step 1: Write failing tests**:
  - `test_list_filters_by_supplier_product_and_dates`: three deliveries; each filter narrows to the expected receipt numbers.
  - `test_list_query_count_is_flat`: `assertNumQueries` same for 2 and 10 deliveries.
  - `test_detail_lists_cost_increases_with_product_link`: manager sees `Cost went up` and `/products/?q=Soap`; stockman sees the item but no link.
  - `test_manager_voids_with_reason`: POST → delivery voided, stock reduced, detail shows `Voided` and the reason.
  - `test_void_blocked_message`: units sold → message contains `Can't void: Soap: 12 of 24 already sold.` and `Fix the stock by hand instead.`; delivery not voided.
  - `test_stockman_cannot_void`: POST as stockman → redirect, not voided; detail has no void form.
  - `test_other_stores_delivery_is_404`.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_history --noinput`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** Step 2 command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: delivery history, detail and void`.

---

### Task 7: Sidebar entry and per-product Deliveries section

**Files:**
- Modify: `templates/base.html` (sidebar), `products/views.py` (`product_sales_history` context), `templates/products/product_history.html`
- Test: `receiving/tests/test_integration.py`

**Interfaces:**
- Consumes: `DeliveryLine` (Task 2), URL names from Tasks 4–6.
- Produces: context key `deliveries` on product history: up to 20 `DeliveryLine`s for the product, `select_related('delivery__supplier')`, latest first (voided included, marked).

Sidebar: under "Main" after Sales History, `{% if user.profile.can_access_receiving %}` link "Receiving" (`bi-truck`) to `receiving:delivery_list`, active when `request.resolver_match.app_name == 'receiving'`. Inside the receiving pages, a small tab row: Deliveries · New delivery · Suppliers (Suppliers only for managers/admins).

- [ ] **Step 1: Write failing tests**:
  - `test_sidebar_shows_receiving_only_with_switch`: stockman's dashboard/new-sale page contains `href="/receiving/"`; plain cashier's doesn't.
  - `test_product_history_lists_deliveries`: manager GET `/products/<pk>/history/` shows supplier name, quantity and `₱12.00`, a voided line marked `Voided`, and a link to the delivery.
  - `test_delivery_link_hidden_without_receiving`: user with Products but not Receiving sees the section without `/receiving/` links.
- [ ] **Step 2: Run** `manage.py test receiving.tests.test_integration --noinput`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** Step 2 command plus `manage.py test products --noinput`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: Receiving in the sidebar and deliveries on product history`.

---

### Task 8: Stop a stale product edit from undoing a delivery

**Files:**
- Modify: `products/views.py` (`edit_product`), `templates/products/product_list.html` (edit modal JS)
- Test: `products/tests.py`

**Interfaces:**
- Produces: `edit_product` accepts optional POST fields `original_stock` and `original_cost`. When **either is present** and differs from the product's current DB value (cost compared as Decimal; `''` means None), respond `{"success": false, "errors": {"__all__": [{"message": "<stale copy>", "code": "stale"}]}}` without saving. Absent fields → today's behaviour.

JS: when the edit modal opens, remember `row.dataset.stock` and `row.dataset.cost`; append them as `original_stock` / `original_cost`; after a successful save make sure the row's `data-stock`/`data-cost` are updated from the response so a second edit isn't refused; show the `__all__` error in the modal's existing error area.

- [ ] **Step 1: Write failing tests** in `ProductCostTests`-style class `StaleEditTests`:
  - `test_edit_refused_when_stock_changed_since_opened`: product stock 10; POST with `original_stock='8'` → `success False`, message equals the stale copy, product unchanged.
  - `test_edit_refused_when_cost_changed_since_opened`: cost 12.00, `original_cost='10.00'` → refused.
  - `test_edit_allowed_when_unchanged`: `original_stock='10'`, `original_cost=''` with cost None → saved.
  - `test_edit_without_originals_still_works`: existing behaviour.
- [ ] **Step 2: Run** `manage.py test products.tests.StaleEditTests --noinput`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `manage.py test --noinput` (whole suite). Expected: all PASS.
- [ ] **Step 5: Commit** `fix: product edit can't silently undo a delivery`.
