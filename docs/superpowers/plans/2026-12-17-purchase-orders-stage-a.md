# Purchase Orders — Stage A Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn Deliveries into Purchase Orders that are created before goods arrive (Ordered), edited, cancelled or received later, with a one-step "receive without an order" shortcut, received-vs-ordered figures kept, the supplier's payment term shown when receiving, and every PO step logged.

**Architecture:** Keep the `Delivery` / `DeliveryLine` models and tables (other apps reference them: `batches.Batch.delivery_line`, `products/split.py`, `products/views.py`, `tenants/admin_views.py`); add a `status`, a per-store `po_number`, ordered figures on lines and a `PurchaseEvent` log. Everything that means "stock really arrived" switches from `delivery__voided_at__isnull=True` to one helper, `received_lines()`. User-facing words change to "Purchase order"; URLs stay under `/receiving/`.

**Tech Stack:** Django, PostgreSQL in production / SQLite locally, Django test runner (`python manage.py test`), vanilla JS in templates.

**Spec:** `docs/superpowers/specs/2026-12-17-purchase-orders-design.md`. Stage A covers its sections: PO lifecycle, PO list, PO numbers, Receiving screen (all but invoice discounts and Replacements owed), Restock list, and the PO events of the Tracking log. Stage B (invoice discounts, correction) and Stage C (returns, return events) get their own plans after this lands.

## Global Constraints

- Every new model is a `TenantModel`; views use `Model.objects` (store-scoped); another store's PO is a 404.
- Stock changes run in `transaction.atomic()` with product rows locked via `_locked_products` (`receiving/services.py`).
- Statuses (stored values / labels): `ordered` Ordered, `received` Received, `cancelled` Cancelled, `voided` Voided.
- PO number shown as `PO-` + 4-digit zero-padded per-store sequence (`PO-0001`; `PO-12345` past 9999). Assigned on create, never reused, not editable.
- List date column: PO creation time, formatted `M d, Y · g:i A` (e.g. "Dec 17, 2026 · 2:35 PM"), header "Date / time".
- Received quantity: whole number 0..ordered. Actual price: ≥ 0, 2 decimals (same rules as `_unit_cost` in `receiving/forms.py`).
- Received-on date: not in the future (as `DeliveryForm.clean_delivered_on`).
- Permissions: create, edit, receive, receive-without-order = `feature_required('can_access_receiving')`; cancel and void = `manager_or_admin_required`.
- Nothing is deleted; cancel and void need a reason (max 200 chars, as `void_reason`).
- Total units = sum of line quantities as entered (cases count 1 each): ordered quantities for an Ordered/Cancelled PO, received quantities for Received/Voided.

## Review Focus

1. **Ordered PO leaking into "arrived" logic** — a product whose only PO is Ordered or Cancelled must keep its cost, stock, restock "last supplier" and product-history rows unchanged. Test in Task 2.
2. **Two people receive the same PO at once** — second receive must fail cleanly ("already received"), not double the stock. Test in Task 3 (`receive_order` re-reads the PO under `select_for_update`).
3. **Line received as 0** — no stock, no batch, does not set product cost, and isn't the "latest line" for cost or last supplier. Test in Task 3.
4. **Product's base unit split while a PO is Ordered** — receiving must refuse that line with `BASE_CHANGED`, as `receive_delivery` does today. Test in Task 3.
5. **Two POs created at the same moment in one store** — numbers must not collide. Test in Task 1 (lock the store's `Tenant` row while assigning).

## File Structure

- Modify `receiving/models.py` — `Delivery` status/number/ordered/received/cancel fields, `DeliveryLine.ordered_*`, `PurchaseEvent`, `received_lines()`.
- Create `receiving/migrations/0006_purchase_orders.py` (schema + data for existing deliveries).
- Modify `receiving/services.py` — `create_order`, `edit_order`, `receive_order`, `cancel_order`; `receive_delivery` becomes the shortcut; `void_delivery` and `latest_line` use status.
- Modify `receiving/restock.py`, `products/views.py` (history query) — received-only lines; restock "On order".
- Modify `receiving/forms.py` — `parse_received_lines`.
- Modify `receiving/views.py`, `receiving/urls.py` — edit, receive, cancel views; list columns/status filter; shortcut.
- Templates: `delivery_list.html`, `delivery_detail.html`, `_new_delivery_form.html`, new `receive_order.html`, `restock_list.html`, `partials/inventory_tabs.html`, `products/product_history.html`.
- Tests: `receiving/tests/test_po_models.py`, `test_po_migration.py`, `test_po_services.py`, `test_po_views.py`; update `receiving/tests/helpers.py`.

---

### Task 1: PO fields, numbering and event log

**Files:**
- Modify: `receiving/models.py`
- Create: `receiving/migrations/0006_purchase_orders.py`
- Modify: `receiving/tests/helpers.py`
- Test: `receiving/tests/test_po_models.py`, `receiving/tests/test_po_migration.py`

**Interfaces:**
- Produces on `Delivery`:
  `ORDERED, RECEIVED, CANCELLED, VOIDED = 'ordered', 'received', 'cancelled', 'voided'`;
  `status = CharField(max_length=10, choices=..., default=ORDERED, db_index=True)`;
  `po_number = PositiveIntegerField(null=True)` + `UniqueConstraint('tenant_id', 'po_number', name='receiving_po_number_per_store')`;
  `ordered_at = DateTimeField(default=timezone.now)`; `ordered_by = FK User SET_NULL null`;
  `received_at = DateTimeField(null)`; `received_by = FK User SET_NULL null`;
  `cancelled_at = DateTimeField(null)`; `cancelled_by = FK User SET_NULL null`; `cancel_reason = CharField(200, blank)`;
  `delivered_on` becomes `null=True, blank=True` (it is the received-on date);
  property `po_label -> str` (`'PO-0042'`, `''` if no number);
  `save()` assigns `po_number` when `None` via `next_po_number(tenant_id)`.
  `Meta.ordering = ['-ordered_at', '-pk']`.
- Produces on `DeliveryLine`: `ordered_quantity = PositiveIntegerField(default=0)`, `ordered_unit_cost = DecimalField(10, 2, null=True)`, `base_unit_at_order = CharField(30, blank=True)` (the product's `base_unit` when the line was ordered; migration copies the product's current `base_unit` for existing lines); `quantity` validator becomes `MinValueValidator(0)` (received; 0 while Ordered).
- Produces `next_po_number(tenant_id) -> int` (locks `tenants.Tenant` row with `select_for_update`, returns `max(po_number) + 1` over `Delivery.all_objects` for that store, 1 if none; must run inside a transaction — `save()` wraps it in `transaction.atomic()`).
- Produces `received_lines()` → `DeliveryLine.objects.filter(delivery__status=Delivery.RECEIVED, quantity__gt=0)`; also `received_lines(all_stores=True)` using `all_objects` (services work across the tenant middleware).
- Produces `PurchaseEvent(TenantModel)`: `order = FK Delivery CASCADE related_name='events'`; `kind = CharField(20, choices)` with `created, edited, received, created_received, cancelled, voided` (Stage B/C add more); `user = FK User SET_NULL null`; `at = DateTimeField(auto_now_add)`; `note = CharField(200, blank)`; `data = JSONField(default=dict)`; `Meta.ordering = ['at', 'pk']`.
  Helper `log_event(order, kind, user, note='', **data) -> PurchaseEvent`.

- [ ] **Step 1: Write failing tests** in `test_po_models.py`:
  - `test_po_numbers_count_up_per_store`: two POs in store A get 1, 2; first PO in store B gets 1; `po_label` is `'PO-0001'`.
  - `test_cancelled_number_not_reused`: create PO 1, set status cancelled, next PO is 2.
  - `test_received_lines_skips_ordered_cancelled_voided_and_zero`: lines on POs of each status plus a received line with quantity 0; `received_lines()` returns only the received line with quantity > 0.
  - `test_log_event_records_user_and_data`: `log_event(po, 'created', user, note='x', lines=2)` → `po.events.get().data == {'lines': 2}`.
- [ ] **Step 2: Write failing migration test** `test_po_migration.py` (pattern: `receiving/tests/test_payment_term_migration.py`): migrate to `0005_payment_term_text`, create in one store a delivery (delivered_on 2026-12-01) and a voided one (2026-11-01) with lines; migrate to `0006_purchase_orders`; assert the November one is `po_number=1, status='voided'`, December `po_number=2, status='received'`, `ordered_at == received_at == recorded_at`, `received_by == recorded_by`, and each line's `ordered_quantity == quantity`, `ordered_unit_cost == unit_cost`.
- [ ] **Step 3: Run** `python manage.py test receiving.tests.test_po_models receiving.tests.test_po_migration` — expect errors (fields missing).
- [ ] **Step 4: Implement the fields above**, `makemigrations receiving -n purchase_orders`, then add a `RunPython` (reverse: noop) to that migration that, per store, numbers deliveries by `(delivered_on, recorded_at, pk)` ascending, sets status `voided` if `voided_at` else `received`, copies `recorded_at`→`ordered_at`,`received_at` and `recorded_by`→`ordered_by`,`received_by`, and copies line `quantity`/`unit_cost` into `ordered_quantity`/`ordered_unit_cost`. Add the unique constraint in an operation **after** the data step. Update `helpers.make_delivery` to create with `status=Delivery.RECEIVED` and lines with `ordered_quantity=qty, ordered_unit_cost=cost`.
- [ ] **Step 5: Run** the two test modules, then `python manage.py test receiving` — expect PASS (existing tests still pass: helpers create received POs).
- [ ] **Step 6: Commit** `feat(po): purchase order status, numbering and event log`.

### Task 2: "Arrived" means received

**Files:**
- Modify: `receiving/services.py` (`latest_line`, `newer_exists` query in `receive_delivery`, the first-line fallback in `void_delivery`), `receiving/restock.py` (`latest` subquery), `products/views.py:440` (history query), `receiving/views.py` (`delivery_list` product filter is fine — it lists POs)
- Test: `receiving/tests/test_po_models.py`

**Interfaces:**
- Consumes: `received_lines(all_stores=...)` from Task 1.
- Produces: no new names; behavior only. `void_delivery` sets `status=VOIDED` in addition to `voided_at/by/reason`, logs a `voided` event with `note=reason`, and refuses any PO whose status isn't `received` with `ReceivingError({'__all__': ['Only a received purchase order can be voided.']})`.

- [ ] **Step 1: Write failing tests**:
  - `test_ordered_po_does_not_count_as_last_supplier`: product received from Acme, then an Ordered PO from Bolt (later date) → `restock_groups()` groups it under Acme.
  - `test_latest_line_ignores_ordered_and_zero_lines`: `latest_line(product)` returns the received line, not a newer Ordered line nor a received line with quantity 0.
  - `test_product_history_lists_only_received`: product history page context `deliveries` excludes Ordered/Cancelled POs.
  - `test_void_sets_status_and_refuses_ordered`.
- [ ] **Step 2: Run** them — FAIL.
- [ ] **Step 3: Replace** each `delivery__voided_at__isnull=True` line filter with `received_lines(...)`; void sets `status`.
- [ ] **Step 4: Run** `python manage.py test receiving products batches` — PASS.
- [ ] **Step 5: Commit** `refactor(po): only received lines count as arrived stock`.

### Task 3: Order services

**Files:**
- Modify: `receiving/services.py`
- Test: `receiving/tests/test_po_services.py`

**Interfaces:**
- Consumes: Task 1 fields and `log_event`.
- Produces:
  - `create_order(*, supplier, lines, notes, user) -> Delivery` — lines `[(product, unit, quantity, unit_cost)]` exactly as `receive_delivery` takes; saves status `ordered`, line `ordered_quantity=quantity`, `ordered_unit_cost=unit_cost`, `quantity=0`, `unit_cost=unit_cost`, frozen `unit_name`/`unit_factor`; logs `created` with `data={'lines': [[product_id, unit_name, qty, str(cost)], ...]}`. No stock/cost change.
  - `edit_order(order, *, supplier, lines, notes, user) -> Delivery` — only while `ordered` (else `ReceivingError({'__all__': ['Only an ordered purchase order can be edited.']})`); replaces lines; logs `edited` with `data={'before': {...}, 'after': {...}}` (supplier id, notes, lines in the `created` shape).
  - `receive_order(order, *, received, delivered_on, receipt_number, notes, user, batch_details=None) -> Delivery` — `received`: `{line_pk: (quantity, unit_cost)}` covering every line. Re-reads `order` with `select_for_update`; not `ordered` → `ReceivingError({'__all__': ['This purchase order was already received or cancelled.']})`; quantity > `ordered_quantity` → `ReceivingError({f'line-{pk}-quantity': ['Received more than ordered. Put extra items on a new purchase order.']})`; a base-unit line (`unit_id is None`) whose product's `base_unit` ≠ `line.base_unit_at_order` (the product was split since ordering) → `ReceivingError({f'line-{pk}-quantity': [BASE_CHANGED]})`. `create_order`/`edit_order` set `base_unit_at_order = product.base_unit`. Then applies stock, batch and cost exactly as `receive_delivery` does today, skipping lines with quantity 0; sets `status=received`, `delivered_on`, `receipt_number`, `received_at=now`, `received_by`; logs `received` with each line's ordered vs received qty and price.
  - `cancel_order(order, *, reason, user)` — only while `ordered`; reason required (`ReceivingError({'reason': ['Give a reason.']})`); sets `cancelled_*`, status; logs `cancelled` with `note=reason`.
  - `receive_delivery(...)` keeps its signature and becomes the shortcut: `create_order` + `receive_order` with received = ordered, in one transaction; logs a single `created_received` event (delete/skip the two inner events by passing `log=False` to both).
  - Extract today's per-line stock/batch/cost body into `_apply_received_line(product, line, delivered_on, batch_details, tenant_id)` used by `receive_order`.

- [ ] **Step 1: Write failing tests** in `test_po_services.py`:
  - `test_create_order_changes_no_stock_or_cost` (stock, cost, batches unchanged; status ordered; event `created`).
  - `test_edit_order_logs_before_and_after`; `test_edit_received_order_refused`.
  - `test_receive_order_with_fewer_and_new_price`: ordered 24 @ 1350.00, received 20 @ 1380.00 → stock +20×factor, product cost 1380/factor, line keeps `ordered_quantity=24`, `ordered_unit_cost=1350.00`; event `received`.
  - `test_receive_zero_line_adds_nothing` (Review Focus 3).
  - `test_receive_more_than_ordered_refused`.
  - `test_receive_twice_refused` (Review Focus 2: second call raises, stock added once).
  - `test_receive_after_base_unit_split_refused` (Review Focus 4; use `products/split.py` as `test_units.py` does).
  - `test_batch_tracked_line_creates_batch_on_receive_only`.
  - `test_cancel_needs_reason_and_only_ordered`.
  - `test_receive_delivery_shortcut_logs_one_event` (status received, one `created_received` event, stock added).
- [ ] **Step 2: Run** `python manage.py test receiving.tests.test_po_services` — FAIL.
- [ ] **Step 3: Implement** the functions above.
- [ ] **Step 4: Run** `python manage.py test receiving` — PASS (existing `receive_delivery` tests unchanged).
- [ ] **Step 5: Commit** `feat(po): create, edit, receive and cancel purchase orders`.

### Task 4: Restock "On order"

**Files:**
- Modify: `receiving/restock.py`, `templates/receiving/restock_list.html`
- Test: `receiving/tests/test_restock.py`

**Interfaces:**
- Produces: each restock row gains `'on_order': int` (base units = Σ `ordered_quantity × unit_factor` over this product's lines on `ordered` POs); `'suggested'` becomes `max(0, suggested_order(p, default) − on_order)`; a row whose suggestion drops to 0 stays listed (it's still low) with order quantity 0. Stage C will add units owed as replacements to `on_order`.

- [ ] **Step 1: Write failing tests**: `test_on_order_lowers_suggestion` (suggested 30, Ordered PO for 2 cases of 12 → on_order 24, suggested 6); `test_cancelled_and_received_not_on_order`.
- [ ] **Step 2: Run** — FAIL. **Step 3:** one annotated `Subquery` (`Sum`) for `on_order`, keeping the query count fixed. Template: "On order" column (show `—` for 0). **Step 4: Run** `python manage.py test receiving.tests.test_restock receiving.tests.test_restock_views` — PASS. **Step 5: Commit** `feat(po): restock list shows units on order`.

### Task 5: Screens

**Files:**
- Modify: `receiving/views.py`, `receiving/urls.py`, `receiving/forms.py`
- Modify: `templates/receiving/delivery_list.html`, `delivery_detail.html`, `_new_delivery_form.html`
- Create: `templates/receiving/receive_order.html`
- Test: `receiving/tests/test_po_views.py`

**Interfaces:**
- Consumes: Task 3 services.
- URLs (all under `receiving:`): `new_delivery` (POST; adds `action` = `order` | `receive`, default `order`), `edit_order` `<int:pk>/edit/` (GET opens the modal prefilled from the PO's lines; POST same payload as new), `receive_order` `<int:pk>/receive/` (GET page, POST form), `cancel_order` `<int:pk>/cancel/` (POST, manager/admin), existing `void_delivery`, `delivery_list`, `delivery_detail`.
- `parse_received_lines(data, order) -> (received: dict, errors: dict)` in `forms.py`: reads `line-<pk>-quantity` (0..MAX_INT whole) and `line-<pk>-unit_cost` (via `_unit_cost`) for every line of `order`; errors keyed `line-<pk>-quantity` / `line-<pk>-unit_cost`.
- `parse_batch_details` is reused on the receive page with keys `lines-<i>-expiry` mapped by line order.

- [ ] **Step 1: Write failing tests** in `test_po_views.py`:
  - `test_list_columns_and_status`: page shows headers `Date / time`, `Supplier`, `PO #`, `Total units`, `Total cost`, `Status`; an Ordered PO row shows `PO-0001`, its ordered units and expected cost; created at 14:35 shows `2:35 PM`.
  - `test_status_filter` (`?status=ordered` lists only ordered).
  - `test_new_po_saves_as_ordered` (POST with `action=order` → status ordered, JSON redirect to detail).
  - `test_new_po_receive_now_shortcut` (`action=receive` → received, stock added; `delivered_on`/`receipt_number` required only for this action).
  - `test_receive_page_shows_payment_term` (supplier `payment_term='PDC 30 days'` appears on `/receiving/<pk>/receive/`).
  - `test_receive_post_with_differences` (fewer + new price → detail page shows ordered 24 / received 20 and both prices).
  - `test_edit_ordered_po`; `test_edit_received_po_404_or_error`.
  - `test_cancel_requires_manager`; `test_cancel_ordered_po`.
  - `test_other_store_po_404` for detail, edit, receive, cancel.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement views and templates.**
  - List: columns per Global Constraints; Total units / Total cost annotate `Sum('lines__ordered_quantity')` and `Sum(ordered_quantity × ordered_unit_cost)` for ordered/cancelled rows and `Sum('lines__quantity')` / `Sum(quantity × unit_cost)` for received/voided rows (two annotations each, picked in the template by status); status badge; status filter `<select>` next to existing filters; "New purchase order" button.
  - Modal (`_new_delivery_form.html`): title "New purchase order"; two submit buttons: **Save as ordered** (`action=order`) and **Receive now** (`action=receive`, reveals received-on date, invoice / DR # and batch fields; these stay hidden for `order`). In edit mode the title is "Edit PO-0042" and only "Save changes" shows.
  - Detail page by status: Ordered → buttons Receive, Edit, Cancel (manager); Received → as today plus ordered vs received columns, payment term, invoice / DR #; Cancelled/Voided → reason, who, when. Bottom: **History** table from `order.events` (when, who, what, note).
  - Receive page: header with supplier, PO #, ordered date/time, **Payment term** (`supplier.payment_term` or "Not set"), invoice / DR #, received-on date; lines table Ordered qty | Received (input, prefilled) | Ordered price | Actual price (input, prefilled) | Line total; inputs that differ get class `is-diff`; batch expiry/number inputs for batch-tracked products; "Confirm received".
- [ ] **Step 4: Run** `python manage.py test receiving` — PASS.
- [ ] **Step 5: Commit** `feat(po): purchase order list, detail, edit, receive and cancel screens`.

### Task 6: Wording sweep

**Files:**
- Modify: `templates/partials/inventory_tabs.html` (tab label "Purchase orders", icon unchanged `bi-truck`), `templates/products/product_history.html` (heading "Purchase orders", link text uses `po_label`), messages in `receiving/views.py` ("Delivery voided" → "Purchase order voided"), page titles in receiving templates, `receiving/admin.py` list display adds `po_number`, `status`.
- Test: extend `test_po_views.py`

- [ ] **Step 1: Write failing test** `test_no_delivery_wording_left`: GET list, detail, receive, restock pages → response doesn't contain `"Deliveries"` or `"New delivery"`.
- [ ] **Step 2: Run** — FAIL. **Step 3:** change the wording. **Step 4: Run** full suite `python manage.py test --parallel auto` — PASS. **Step 5: Commit** `feat(po): call deliveries purchase orders`.
