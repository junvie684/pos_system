# Purchase Orders — Stage C (Returns to supplier) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** From a received PO, staff can return items to the supplier by one of two methods:
- **Deduct**: Deducting → Deducted. The PO shows **Amount to pay**.
- **Replacement**: For replacement → Replaced. Replacement units come back into stock, usually confirmed while receiving the supplier's next PO ("Replacements owed").

Every step is logged on the PO.

**Architecture:**
- New models in `receiving`:
  - `SupplierReturn`: one return, numbered per store as RET-0001.
  - `ReturnLine`: the base units taken from one PO line, with their value.
  - `Replacement`: units that came back for a return line, with their new batch.
- Return services live in a new `receiving/returns.py`. They follow the existing pattern in `receiving/services.py`: one transaction, rows locked in a fixed order, raising `ReceivingError`.
- Return events reuse `PurchaseEvent`, which gets new kinds and a nullable `supplier_return` FK, so the PO page shows one log covering the PO and its returns.
- New views go in `receiving/views_returns.py`.

**Tech Stack:** Django, PostgreSQL in production and SQLite locally, Django test runner (`python manage.py test`), vanilla JS inline in templates.

**Spec:** `docs/superpowers/specs/2026-12-17-purchase-orders-design.md`.
- This stage covers the spec's sections *Returns to supplier* and *Tracking log*.
- From *Receiving screen*: the "Replacements owed" bullet.
- From *Correcting a received PO*: revaluing Deducting returns.
- The void rule "blocked while it has any return that isn't cancelled".
- From *Restock list*: replacements owed count as "On order".
- Stages A and B are merged to main. Stage B's plan is `docs/superpowers/plans/2026-12-18-purchase-orders-stage-b.md`.

## Global Constraints

- **Quantities:**
  - Return, replacement and owed quantities are in the product's **base units** (pieces), never in the line's unit.
  - A line received as 10 × Case(24) can return at most 240 pieces.
  - *(Plan's call: damaged items are usually a few pieces out of a case.)*
- **Returnable** for a PO line = `line.quantity × line.unit_factor − Σ quantity of its ReturnLines whose return is not Cancelled`. Replacements don't restore it.
- **Value:**
  - `ReturnLine.unit_cost` = the line's `cost_per_base` (the discounted cost, 4 dp) when the return is created.
  - `ReturnLine.value` = `(quantity × unit_cost)` quantized to 0.01, ROUND_HALF_UP.
  - The return's total value is the sum of its lines' values.
- **Statuses and methods (stored value → label):**
  - Methods: `deduct` → Deduct, `replacement` → Replacement.
  - Return statuses: `deducting` → Deducting, `deducted` → Deducted, `for_replacement` → For replacement, `replaced` → Replaced, `cancelled` → Cancelled.
  - Reasons: `damaged` → Damaged, `lacking` → Lacking / short delivery, `defective` → Defective, `other` → Other.
  - Note: up to 200 characters. It is required when the reason is Other.
- **Return numbers:** per store, in sequence, never reused. Shown as `RET-0001`. Assigned under a lock on the store row, the same way as `next_po_number`.
- **Stock:** creating a return takes the units off `Product.stock` at once, for both methods.
  - **Batch source:**
    - If the PO line has a batch (`line.batch`), the units come out of that batch.
    - If the line has no batch but the product tracks batches, the return is blocked.
    - Otherwise only `Product.stock` changes.
  - **When it is blocked:**
    - The line's batch holds fewer than asked: blocked.
    - `Product.stock` is less than asked: blocked.
  - The batch taken from is stored on the `ReturnLine`.
- **Replacement:**
  - Confirming a replacement adds the units to `Product.stock`.
  - For a product that tracks batches, it also creates a **new batch**: `source='replacement'`, expiry and number as entered, `unit_cost` = the return line's `unit_cost`, `delivery_line=None`.
  - The batch is linked through `Replacement.batch`.
  - Product cost **never** changes.
  - Partial replacement is allowed. The return becomes `replaced` when every line's `replaced_quantity == quantity`.
- **Deduct:**
  - Mark Deducted applies to the whole return. It takes a date (today by default, not in the future) and an optional reference of up to 60 characters.
  - **Amount to pay** of a received PO = `Σ line_total − discount_total − Σ value of its returns in deducting or deducted`.
- **Cancel:**
  - Only `deducting` and `for_replacement` returns can be cancelled, and a reason is required (up to 200 characters).
  - Each line's unreplaced units (`quantity − replaced_quantity`) go back to `Product.stock`, and into the batch they came from if there was one.
  - `deducted` and `replaced` returns can't be cancelled.
- **Void:** a received PO with any return that isn't `cancelled` can't be voided.
- **Correction:**
  - `correct_order` also recalculates `unit_cost` and `value` on the lines of this PO's returns that are `deducting` or `for_replacement`, from the corrected `cost_per_base`.
  - Deducted and Replaced returns keep their values. Replacements already recorded keep their batch cost.
- **Locks:** take row locks in this order and skip the ones you don't need: `Delivery` → `SupplierReturn` → `Product` → `Batch`. All are `select_for_update` inside `transaction.atomic()`.
- **Permissions:**
  - With `feature_required('can_access_receiving')`: creating a return, recording a replacement, the Returns list and the return page.
  - With `manager_or_admin_required`: Mark Deducted and Cancel return.
  - Every record is per store; another store's PO or return gives a 404.
- **Logging:**
  - Each action writes a `PurchaseEvent` on the return's PO, with `supplier_return` set.
  - | Action | Kind | Label |
    |---|---|---|
    | Create | `return_created` | Returned to supplier |
    | Mark Deducted | `return_deducted` | Return deducted |
    | Replacement recorded | `return_replaced` | Replacement received |
    | Cancel | `return_cancelled` | Return cancelled |
  - `note` is a readable summary of up to 200 characters, starting with the return number (`RET-0002 · Damaged · …`).
  - `data` holds the figures: lines as `[return line pk, product pk, quantity, unit_cost, value]`, plus reference, came_with PO pk and reason.
  - A replacement received with a later PO also adds `replacements: [[return line pk, quantity]]` to that PO's `received` event data.
- **Copy:** user-facing words are "Return to supplier", "Returns", "Amount to pay", "Replacements owed", "Mark deducted", "Record replacement" and "Cancel return".

## Review Focus

1. **A batch line where some units already sold.** Take the return from a line whose batch has partly sold. The return may take only what is left in that batch. If it asks for more, it is blocked with the message from Task 2, and nothing changes.
2. **Cancelling a partly replaced return.** Return 12, have 5 replaced, then cancel. Only 7 units go back to stock and to the batch they came from. The 5 replaced units and their new batch stay.
3. **Correcting a PO that has both a Deducting and a Deducted return.** Only the Deducting return is revalued. Amount to pay uses the new Deducting value and the old Deducted value.
4. **Splitting a product's base unit after a return.** For example kilo becomes ½ kilo. Returnable quantity, owed quantity and return values stay consistent. Quantities double, the per-base cost halves, and the value is unchanged.
5. **A replacement that came with a later PO, which is then voided.** The replacement's units and its batch stay. The original return stays Replaced.

---

## File Structure

| File | Change |
|---|---|
| `receiving/models.py` | **Add:** `SupplierReturn`, `ReturnLine`, `Replacement`, `next_return_number`, `returnable(line)`, `amount_to_pay(order)`. **Extend:** `PurchaseEvent` (kinds and the `supplier_return` FK), `log_event` (takes `supplier_return=None`). |
| `receiving/migrations/0009_supplier_returns.py` | Schema only. |
| `batches/models.py` | `Batch.SOURCES` gains `('replacement', 'Replacement')`. |
| `batches/migrations/0002_replacement_source.py` | Choices only. |
| `receiving/returns.py` (new) | `create_return`, `mark_deducted`, `cancel_return`, `record_replacement`, `_apply_replacements` (shared with `receive_order`), `open_replacement_lines(supplier)`. |
| `receiving/services.py` | `void_delivery` block; `receive_order(..., replacements=None)`; `correct_order` revaluation and `seen_event`. |
| `receiving/restock.py` | On order counts replacements owed. |
| `products/split.py` | Rescale `ReturnLine` and `Replacement`. |
| `receiving/forms.py` | `parse_return_lines`, `parse_replacements`. |
| `receiving/views_returns.py` (new), `receiving/urls.py`, `receiving/views.py` | New views and wiring: receive page, PO detail, correction `seen_event`. |
| `receiving/admin.py` | Read-only admin for returns. |
| Templates | **New:** `receiving/return_form.html`, `return_detail.html`, `return_list.html`, `_replacement_rows.html`. **Modified:** `delivery_detail.html`, `receive_order.html`, `correct_order.html`, `partials/inventory_tabs.html`. |
| Tests in `receiving/tests/` | `test_return_models.py`, `test_returns.py`, `test_replacements.py`, `test_return_correct.py`, `test_return_views.py`, `test_return_receive_views.py`. |

---

### Task 1: Return models, numbers and migration

**Files:**
- Modify: `receiving/models.py`, `receiving/admin.py`, `batches/models.py`
- Create: `receiving/migrations/0009_supplier_returns.py`, `batches/migrations/0002_replacement_source.py` (both via `makemigrations`)
- Test: `receiving/tests/test_return_models.py`

**Interfaces:**
- Produces, in `receiving/models.py`:
  - `class SupplierReturn(TenantModel)`
    - Constants: `DEDUCT, REPLACEMENT`, `DEDUCTING, DEDUCTED, FOR_REPLACEMENT, REPLACED, CANCELLED`, `OPEN = (DEDUCTING, FOR_REPLACEMENT)`, `METHOD_CHOICES`, `STATUS_CHOICES`, `REASON_CHOICES`.
    - Fields:
      - `number` PositiveIntegerField(null=True); unique with tenant via constraint `receiving_return_number_per_store`.
      - `order` FK `Delivery` PROTECT `related_name='returns'`.
      - `method`, `status` (db_index), `reason` CharField(12), `note` CharField(200, blank).
      - `created_at` auto_now_add, `created_by` FK User SET_NULL null.
      - `deducted_on` DateField null, `deduct_reference` CharField(60, blank), `deducted_by`, `deducted_at`.
      - `cancelled_at`, `cancelled_by`, `cancel_reason` CharField(200, blank).
    - `Meta.ordering = ['-created_at', '-pk']`.
    - Properties: `label` → `'RET-0001'`; `total` → sum of its lines' values (Decimal 0.00 when there are none).
    - `save()` assigns `number` with `next_return_number(tenant_id)` inside `transaction.atomic()` when it is None, mirroring `Delivery.save`.
  - `class ReturnLine(TenantModel)`
    - Fields:
      - `supplier_return` FK CASCADE `related_name='lines'`.
      - `delivery_line` FK `DeliveryLine` PROTECT `related_name='return_lines'`.
      - `product` FK `Product` PROTECT `related_name='+'`.
      - `batch` FK `batches.Batch` PROTECT null blank `related_name='+'`.
      - `quantity` PositiveIntegerField: base units.
      - `unit_cost` Decimal(12,4); `value` Decimal(12,2).
      - `replaced_quantity` PositiveIntegerField default 0.
    - `ordering=['pk']`. Property `remaining` = `quantity − replaced_quantity`.
  - `class Replacement(TenantModel)`
    - Fields:
      - `return_line` FK CASCADE `related_name='replacements'`.
      - `quantity` PositiveIntegerField: base units.
      - `received_on` DateField.
      - `came_with` FK `Delivery` SET_NULL null blank `related_name='+'`.
      - `batch` OneToOne `batches.Batch` PROTECT null blank `related_name='replacement'`.
      - `recorded_by` FK User SET_NULL null; `recorded_at` auto_now_add.
  - `next_return_number(tenant_id) -> int`: locks the Tenant row, then returns the store's highest `SupplierReturn.number` + 1.
  - `returnable(line) -> int`: as defined in Global Constraints. Counts every non-cancelled return of the line, in any store manager (use `all_objects`).
  - `amount_to_pay(order) -> Decimal`: as defined in Global Constraints.
  - `PurchaseEvent`:
    - `KIND_CHOICES` gains the four return kinds with the labels from Global Constraints.
    - New field `supplier_return` FK SET_NULL null blank `related_name='events'`.
  - `log_event(order, kind, user, note='', supplier_return=None, **data)`.
- In `batches/models.py`: `Batch.SOURCES` gains `('replacement', 'Replacement')`.

- [ ] **Step 1: Write the failing tests** (`test_return_models.py`; set up with `make_tenant`, `make_supplier`, `make_product`, and `create_order`/`receive_order` the way `test_po_correct.CorrectSetup` does)
  - `test_numbers_per_store`
    - Two returns in store A → `label` is `'RET-0001'`, then `'RET-0002'`.
    - The first return in store B → `'RET-0001'`.
  - `test_value_and_total`
    - A line with `unit_cost=D('50.6250')` and `quantity=3` saved with `value=D('151.88')`. Lines of `151.88` and `20.00` → `total == D('171.88')`.
    - Value rounding is the service's job; this test only checks that `total` sums the lines.
  - `test_returnable_ignores_cancelled`
    - The line received 10 × Case(24), so 240 base units.
    - Returns: a deducting return of 12, a cancelled return of 30, and a replaced return of 5 (`replaced_quantity=5`).
    - → `returnable(line) == 223`.
  - `test_amount_to_pay`
    - A PO with subtotal 13,500.00 and discount_total 1,350.00.
    - Returns: deducting value 100.00, deducted 50.00, for_replacement 70.00, cancelled 999.00.
    - → `amount_to_pay(po) == D('12000.00')`.
  - `test_event_links_return`
    - `log_event(po, 'return_created', user, supplier_return=r, lines=[])`, then `po.events.get().supplier_return == r` and `get_kind_display() == 'Returned to supplier'`.
  - `test_replacement_batch_source`
    - `Batch(source='replacement').get_source_display() == 'Replacement'`.
- [ ] **Step 2: Run them and see them fail.** Run `python manage.py test receiving.tests.test_return_models`. Expected: ImportError / FAIL.
- [ ] **Step 3: Implement the models and helpers above.**
  - Then run `python manage.py makemigrations receiving batches` and rename the files to the names above. Both migrations are schema/choices only.
  - Admin: register `SupplierReturn` with read-only `ReturnLine` and `Replacement` inlines. Every field is read-only and there is no add/delete permission, the way `InvoiceDiscountInline` is done.
- [ ] **Step 4: Run them and see them pass.**
  - `python manage.py test receiving.tests.test_return_models` → OK.
  - `python manage.py makemigrations --check --dry-run` → "No changes detected".
- [ ] **Step 5: Commit**: `feat(returns): return models, numbers and migration`.

---

### Task 2: Create, mark deducted and cancel returns; void block

**Files:**
- Create: `receiving/returns.py`
- Modify: `receiving/services.py` (`void_delivery`)
- Test: `receiving/tests/test_returns.py`

**Interfaces:**
- Consumes everything Task 1 produces, plus `ReceivingError`, `_locked_products` and `CENT` from `services.py`, and `take_from_batch` from `batches.services`.
- Produces in `receiving/returns.py`:
  - `create_return(order, *, method, reason, note, quantities, user) -> SupplierReturn`
    - `quantities` is `{delivery_line pk: base quantity}`. Zero entries are skipped.
    - Lock order: Delivery → Product → Batch.
    - Checks, in this order:
      1. The order is Received.
      2. Every key is a line of this order with `quantity > 0`.
      3. At least one quantity is above 0.
      4. Reason and method are valid.
      5. Each quantity ≤ `returnable(line)`.
      6. Batch and stock rules.
    - Then it creates the return:
      - status is `deducting` or `for_replacement`, from the method;
      - lines get `unit_cost=line.cost_per_base` and the value rounded to the centavo;
      - stock decreases;
      - units are taken out of the batch;
      - a `return_created` event is logged.
  - `mark_deducted(ret, *, deducted_on, reference, user) -> SupplierReturn`
    - Allowed only on a `deducting` return.
    - Locks the SupplierReturn.
    - Logs `return_deducted` with the reference.
  - `cancel_return(ret, *, reason, user) -> SupplierReturn`
    - Lock order: SupplierReturn → Product → Batch.
    - Puts each line's `remaining` units back.
    - Logs `return_cancelled` with the reason as its note.
- **Error copy** (`ReceivingError` keys in brackets):
  - [`'__all__'`] `'Only a received purchase order can have returns.'`
  - [`'__all__'`] `'Enter a quantity to return.'`
  - [`line-<pk>-quantity`] `'Only {n} {base_unit} of this line can still be returned.'`
  - [`line-<pk>-quantity`] `'{product}: only {n} left in this purchase order\'s batch.'`
  - [`line-<pk>-quantity`] `'{product}: this purchase order\'s batch is gone, so it can\'t be returned from here.'`
  - [`line-<pk>-quantity`] `'{product}: only {n} in stock.'`
  - [`note`] `'Say what was wrong.'` (reason Other with a blank note)
  - [`reason`] `'Give a reason.'` (cancelling with a blank reason)
  - [`'__all__'`] `'Only a return that is still Deducting can be marked deducted.'`
  - [`'__all__'`] `'Only a return still Deducting or For replacement can be cancelled.'`
  - [`deducted_on`] `"The date can't be in the future."`
  - [`reference`] `'Use 60 characters or fewer.'`
  - [`'__all__'`] in `void_delivery`: `"Can't void: this purchase order has returns. Cancel them first."`

- [ ] **Step 1: Write the failing tests** (`test_returns.py`)
  - **Fixture:** use `CorrectSetup` from `test_po_correct` (10 × Case(24) Cola at 1,350 less 10%, which gives cost_per_base 50.6250). Add a plain product with no batches, Soap, received 20 at 12.50.
  - `test_deduct_return_takes_stock_and_batch`
    - Returning 12 Cola (deduct, damaged) → status `deducting`, label `RET-0001`.
    - The line has `unit_cost == D('50.6250')` and `value == D('607.50')`.
    - Cola stock 5+240−12 = 233; the PO's batch `quantity_remaining == 228`.
    - `ReturnLine.batch` is that batch.
    - One `return_created` event on the PO, with `supplier_return` set and a note starting `'RET-0001 · Damaged'`.
  - `test_replacement_return_status`: method replacement → `for_replacement`; stock still drops.
  - `test_plain_product_return`: Soap 5 → stock 15; `batch is None`; `value == D('62.50')`.
  - `test_over_returnable_blocked`
    - 230 then 11 → the second raises with key `line-<pk>-quantity` and `'Only 10 bottle'` in the message.
    - Stock is unchanged by the failed call.
  - `test_batch_short_blocked` (Review Focus 1)
    - Set the batch's `quantity_remaining` to 4 and Product.stock to match, then return 5.
    - It raises with the "only 4 left in this purchase order's batch" message.
    - Batch and stock are unchanged, and no `SupplierReturn` exists.
  - `test_batch_gone_blocked`
    - Delete the line's batch; product.track_batches stays True.
    - Returning raises the "batch is gone" message.
  - `test_stock_short_blocked`: Soap stock set to 3; returning 5 → "only 3 in stock".
  - `test_nothing_entered`: all zeros → `'Enter a quantity to return.'`
  - `test_other_needs_note`: reason `other` with a blank note → key `note`.
  - `test_not_received`: an Ordered PO → the "Only a received purchase order" message.
  - `test_mark_deducted`
    - Status becomes `deducted`; `deducted_on`, `deduct_reference='CM-881'` and `deducted_by` are set.
    - A `return_deducted` event is logged with `data['reference'] == 'CM-881'`.
    - Marking it again → error.
    - A future date → key `deducted_on`.
  - `test_cancel_puts_units_back`
    - Cancel a deducting return of 12 → stock and batch are back to their original values, and the status is `cancelled`.
    - `returnable(line) == 240` again.
    - A `return_cancelled` event is logged.
  - `test_cancel_partly_replaced` (Review Focus 2)
    - A replacement return of 12. Set `replaced_quantity=5` directly on the line, and add 5 to stock to stand in for the replacement.
    - Cancel → only 7 units go back to stock and the batch.
  - `test_cannot_cancel_deducted`: cancelling a deducted return raises; so does a blank reason.
  - `test_void_blocked_by_open_return`: voiding raises with the message above. After the return is cancelled, voiding succeeds.
- [ ] **Step 2: Run them and see them fail.** Run `python manage.py test receiving.tests.test_returns`.
- [ ] **Step 3: Implement `receiving/returns.py` and the void check.**
  - The void check runs right after the status check, before any stock is read.
  - Put the event note together as `f'{ret.label} · {reason label} · ' + ', '.join(f'{qty} {base_unit} {product}')`, cut to 200 characters.
- [ ] **Step 4: Run** `python manage.py test receiving` → OK.
- [ ] **Step 5: Commit**: `feat(returns): create, deduct and cancel returns to supplier`.

---

### Task 3: Replacements: on their own, with a later PO, and on the restock list

**Files:**
- Modify: `receiving/returns.py`, `receiving/services.py` (`receive_order`), `receiving/restock.py`
- Test: `receiving/tests/test_replacements.py`

**Interfaces:**
- Consumes `BatchDetails(expiry_date, batch_number)` from `receiving.forms` and `add_batch` from `batches.services`.
- Produces:
  - `open_replacement_lines(supplier) -> QuerySet[ReturnLine]`
    - Lines with `remaining > 0` of this supplier's `for_replacement` returns.
    - Filter on `supplier_return__order__supplier`.
    - `select_related('supplier_return', 'product', 'delivery_line')`, ordered by return number, then pk.
  - `_apply_replacements(lines_by_pk, entries, *, received_on, user, came_with) -> list`
    - Assumes the return rows and products are already locked.
    - `entries`: `{return line pk: (quantity, BatchDetails | None)}`. Entries with quantity 0 are skipped.
    - Raises `ReceivingError({f'owed-{pk}-quantity': [f'Only {n} still owed.']})` when the quantity is more than `remaining`.
    - For each entry it:
      - creates a `Replacement`;
      - adds the quantity to `Product.stock`;
      - creates a batch per Global Constraints for products that track batches;
      - raises `replaced_quantity`;
      - sets the return to `replaced` once it is fully replaced;
      - logs `return_replaced` on the return's PO, with `data` holding the lines, `came_with` (PO pk or None), `full` (bool) and `supplier_return`.
    - Returns `[[return line pk, quantity], ...]`.
  - `record_replacement(ret, *, entries, received_on, user) -> SupplierReturn`
    - For when the replacement came on its own.
    - Locks SupplierReturn → Product.
    - Requires status `for_replacement` (`'__all__'`: `'This return is not waiting for a replacement.'`).
    - Requires at least one quantity above 0 (`'__all__'`: `'Enter how many came.'`).
    - `received_on` must not be in the future.
  - `receive_order(order, *, ..., replacements=None)`: the new keyword holds `entries` as above, for lines from `open_replacement_lines(order.supplier)`.
    - Lock order: Delivery → the SupplierReturns of the given lines → Products (this PO's and the replacements' together, in one `_locked_products` call).
    - If a given line is no longer open, or belongs to another supplier: `'__all__'` `'A replacement on this page was already recorded or cancelled. Open the page again.'`
    - Replacement batches use `received_on=delivered_on`.
    - The `received` event data gains `replacements`.
    - The replacement units don't add to this PO's lines or cost.
  - `restock_groups`: a product's `on_order` = units on Ordered POs (as today) + Σ `remaining` of its open replacement lines in this store. The suggested quantity subtracts both.

- [ ] **Step 1: Write the failing tests** (`test_replacements.py`; same Cola/Soap fixture as Task 2)
  - `test_record_on_its_own_partial_then_full`
    - Replacement return of 12 Cola. Record 5 with expiry 2027-06-30 and number `'R1'`:
      - stock +5;
      - a new batch with `source='replacement'`, quantity 5, `unit_cost == D('50.6250')`, `delivery_line is None`, linked through `Replacement.batch`;
      - status still `for_replacement`; `replaced_quantity == 5`; the event has `data['full'] is False`.
    - Record 7 → status `replaced`; the event has `full` True.
    - Cola's product cost is unchanged throughout.
  - `test_plain_product_replacement_no_batch`: Soap → `Replacement.batch is None`; stock goes up.
  - `test_over_owed`: 13 against 12 owed → key `owed-<pk>-quantity`; nothing changes.
  - `test_not_waiting`: a deduct return → `'This return is not waiting for a replacement.'`
  - `test_with_next_po`
    - A second PO from the same supplier for Soap is received with `replacements={cola_return_line.pk: (12, BatchDetails(None, ''))}`.
    - The return becomes `replaced`; `Replacement.came_with` is the second PO; the replacement batch's `received_on` is the second PO's `delivered_on`.
    - The second PO's received event has `data['replacements'] == [[pk, 12]]`.
    - The second PO's lines and `discount_total` are as if there were no replacements.
  - `test_with_next_po_other_supplier_rejected`: a PO from another supplier passing that line → the "already recorded or cancelled" error; nothing is received.
  - `test_void_later_po_keeps_replacement` (Review Focus 5)
    - After `test_with_next_po`, void the second PO (its Soap is unsold).
    - The replacement batch still exists, Cola stock is unchanged by the void, and the return stays `replaced`.
  - `test_open_replacement_lines`: lists only lines with `remaining > 0` from this supplier's `for_replacement` returns (not deduct returns, not cancelled ones, not other suppliers).
  - `test_restock_on_order_counts_owed` (in this file, using `restock_groups`): a product below its reorder level with 12 owed → its row's `on_order` includes 12 and `suggested` drops by 12.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test receiving` → OK.
- [ ] **Step 5: Commit**: `feat(returns): record replacements on their own or with the next PO`.

---

### Task 4: Corrections revalue open returns; stale-page check; unit splits

**Files:**
- Modify: `receiving/services.py` (`correct_order`), `products/split.py`
- Test: `receiving/tests/test_return_correct.py`; extend `products/tests` only if the split test fits better there (keep it in `test_return_correct.py` otherwise)

**Interfaces:**
- `correct_order(order, *, prices, discounts, reason, user, seen_event=None)`
  - `seen_event` is the pk of the order's latest `PurchaseEvent` when the correction page was opened.
  - When it is given and the order now has a newer event, raise `'__all__'`: `'This purchase order changed while you were correcting it. Open it again.'` (the existing message).
  - Lock order: Delivery → this order's `SupplierReturn`s in `OPEN` → Product → Batch.
  - After the lines are re-priced, each `ReturnLine` of an `OPEN` return of this order gets:
    - `unit_cost = its delivery_line.cost_per_base`;
    - `value` recomputed.
  - The `corrected` event's `before`/`after` gain `returns: [[return line pk, unit_cost, value], ...]` for those lines.
- `split_base_unit`: for the product's `ReturnLine`s:
  - `quantity` and `replaced_quantity` × n;
  - `unit_cost` ÷ n at 4 dp ROUND_HALF_UP (with `_divide_each`);
  - `value` unchanged.
  - Its `Replacement`s get `quantity` × n.

- [ ] **Step 1: Write the failing tests**
  - `test_correction_revalues_deducting_only` (Review Focus 3)
    - Cola PO; a deducting return of 12 and a deducted return of 24 (deducted with `mark_deducted`).
    - Correct the price to 1,296.00 with the same less 10%, so cost_per_base is 48.6000.
    - The deducting line → `unit_cost == D('48.6000')`, `value == D('583.20')`.
    - The deducted line still has `unit_cost == D('50.6250')` and `value == D('1215.00')`.
    - `amount_to_pay(po) == D('11664.00') - D('583.20') - D('1215.00')`.
    - The event's `after['returns']` lists only the deducting line.
  - `test_correction_revalues_for_replacement`: a for_replacement line is revalued too, and a later `record_replacement` batch uses the new cost.
  - `test_stale_page_rejected`
    - Take the latest event pk, then create a return (which logs an event).
    - `correct_order(..., seen_event=old_pk)` raises the changed message; nothing is saved.
    - With `seen_event` set to the current latest pk, it succeeds.
  - `test_split_rescales_returns` (Review Focus 4)
    - Soap received 20 at 12.50; a replacement return of 6 with 2 replaced.
    - Split Soap's base unit by 2 using `products.split.split_base_unit`.
    - The line has `quantity == 12`, `replaced_quantity == 4`, `unit_cost == D('6.2500')`, and `value == D('75.00')` (unchanged).
    - `returnable(delivery_line) == 28`.
    - The Replacement has `quantity == 4`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test receiving products` → OK.
- [ ] **Step 5: Commit**: `feat(returns): corrections revalue open returns and refuse stale pages`.

---

### Task 5: Return screens: new return, return page, Returns list and tab

**Files:**
- Create: `receiving/views_returns.py`, `templates/receiving/return_form.html`, `return_detail.html`, `return_list.html`, `_replacement_rows.html`
- Modify: `receiving/urls.py`, `receiving/forms.py`, `templates/partials/inventory_tabs.html`
- Test: `receiving/tests/test_return_views.py`

**Interfaces:**
- **URLs** (in `receiving/urls.py`):

  | Path | View | Name |
  |---|---|---|
  | `<int:pk>/return/` | `views_returns.new_return` | `new_return` |
  | `returns/` | `views_returns.return_list` | `return_list` |
  | `returns/<int:pk>/` | `views_returns.return_detail` | `return_detail` |
  | `returns/<int:pk>/deducted/` | `views_returns.deducted` | `mark_deducted` (POST, manager) |
  | `returns/<int:pk>/replacement/` | `views_returns.replacement` | `record_replacement` (POST) |
  | `returns/<int:pk>/cancel/` | `views_returns.cancel` | `cancel_return` (POST, manager) |

- **Forms** (`receiving/forms.py`):
  - `parse_return_lines(data, lines) -> (quantities, errors)`
    - Reads `line-<pk>-quantity` for each of the given PO lines. A blank field means 0.
    - A field that isn't a whole number ≥ 0 gets the error `'Enter a whole number.'` under that key.
  - `parse_replacements(data, lines, prefix) -> (entries, errors)`
    - Reads `<prefix>-<pk>-quantity`, `<prefix>-<pk>-expiry` (YYYY-MM-DD or blank) and `<prefix>-<pk>-batch_number` (≤60 characters).
    - Builds `BatchDetails`.
    - The prefix is `owed` on the receive page and `rline` on the return page.
- **`new_return`**
  - GET shows the PO's lines with `quantity > 0` and `returnable > 0`. Columns: product, "Received" (base units, with the line unit shown as `10 Case · 240 bottle`), "Already returned", "Can return", and a quantity input in base units.
  - The form also has a method radio (Deduct, the default / Replacement), a reason select and a note.
  - A PO that isn't Received → redirect to the PO with an error message.
  - POST calls `create_return`.
    - On `ReceivingError` the form re-renders with the errors beside their fields and the typed values kept.
    - On success it redirects to `return_detail` with the message `'Return RET-0001 recorded. Its items were taken off stock.'`
- **`return_detail`**
  - Header: return label, PO link (`PO-0001`), supplier, method, status badge, reason, note, created by/at.
  - Lines table: product, quantity (base unit), unit cost, value, and for Replacement returns "Replaced" and "Still owed". A total row.
  - If deducted: date and reference.
  - Replacements list: date, quantity, "came with PO-0003" link or "on its own", batch number.
  - Its events: `PurchaseEvent` rows where `supplier_return` is this return.
  - **Actions:**
    - For a for_replacement return: a "Record replacement" form for receiving users, built from `_replacement_rows.html` with prefix `rline`, plus a received-on date.
    - For a deducting return: "Mark deducted" for managers, as a modal with the date (today) and the reference.
    - For deducting / for_replacement returns: "Cancel return" for managers, as a modal with the reason.
    - Errors from these POSTs come back as messages on the redirect to the return page (the pattern `void` uses).
- **`return_list`**
  - The store's returns, newest first, paginated 25 at a time as the PO list is.
  - Columns: Date / time (`M d, Y · g:i A`), Return #, PO #, Supplier, Method, Total value, Status.
  - A status filter `?status=open|deducting|deducted|for_replacement|replaced|cancelled`; the default `all`; `open` means `OPEN`.
- **`_replacement_rows.html`**
  - One row per return line: product, "Owed" (`remaining` base units), and a quantity input (default 0).
  - For products that track batches, also an expiry date input and a batch number input.
  - It takes `lines` and `prefix` from context.
- **Tab:** add "Returns" (icon `bi-arrow-return-left`) after "Restock list", inside the `can_access_receiving` block. It is active for `return_list`, `return_detail` and `new_return`.
- Use the existing `rx-` list classes and modals; copy the markup from `delivery_list.html` and `delivery_detail.html`.

- [ ] **Step 1: Write the failing tests** (`test_return_views.py`; a receiving user and a manager, both via `pos_login`)
  - `test_new_return_form_lists_returnable_lines`: GET shows "Can return" with 240, and a line whose returnable is 0 is left out.
  - `test_create_return_post`: a POST with `method=deduct`, `reason=damaged` and `line-<pk>-quantity=12` → redirect to `/receiving/returns/<id>/`, and stock drops by 12.
  - `test_create_return_error_keeps_input`: 999 → 200, the "can still be returned" text, and the typed `999` value still in the input.
  - `test_other_store_404`: the other store's PO and return → 404 for `new_return` and `return_detail`.
  - `test_cashier_without_receiving_403`: a user without `can_access_receiving` → refused, as the existing receiving views refuse.
  - `test_mark_deducted_manager_only`
    - The receiving user's POST → refused, as `cancel_po` refuses non-managers.
    - The manager's POST → status `deducted`.
  - `test_cancel_return_manager_only_and_reason`: a blank reason → error message, status unchanged; with a reason → `cancelled`.
  - `test_record_replacement_post`: `rline-<pk>-quantity=5` with an expiry → a replacement is recorded and the page shows "Still owed" 7.
  - `test_return_list_filter`: `?status=open` shows deducting and for_replacement returns and hides deducted ones. The list shows `RET-0001`, `PO-0001` and the value.
  - `test_tab_present`: `/receiving/returns/` contains `aria-current="page"` on the Returns tab.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test receiving` → OK.
- [ ] **Step 5: Commit**: `feat(returns): return screens and Returns tab`.

---

### Task 6: Returns on the PO page, "Replacements owed" when receiving, stale-page check on the correction page

**Files:**
- Modify: `receiving/views.py` (`delivery_detail`, `receive_po`, `correct_po`), `templates/receiving/delivery_detail.html`, `receive_order.html`, `correct_order.html`
- Test: `receiving/tests/test_return_receive_views.py`

**Interfaces:**
- **`delivery_detail` adds to the context:**
  - `returns`: this PO's returns with their lines.
  - `amount_to_pay`: from `amount_to_pay(order)`, only when the PO is received and has a deduct return that isn't cancelled; None otherwise.
  - `can_return`: user has receiving, PO is Received, and any line has `returnable > 0`.
  - The events list now includes return events; they are already on the PO.
- **The PO page shows:**
  - A "Return to supplier" button (`can_return`) next to the existing actions.
  - An "Amount to pay" row under Total, shown as `Total − deductions`, with each counted return listed as "Less RET-0001 (Deducting) −₱607.50".
  - A "Returns" section listing each return (label link, method, status, total value).
  - Log rows for return events: their note links to the return.
- **`receive_po`:**
  - GET adds `owed_lines = open_replacement_lines(order.supplier)` and renders the section "Replacements owed by {supplier}" with `_replacement_rows.html`, prefix `owed`, below the invoice discounts.
  - The section is hidden when there is nothing owed.
  - POST parses with `parse_replacements(..., prefix='owed')` and passes `replacements=` to `receive_order`. Errors re-render beside their rows, with the typed values kept.
  - The "Receive now" shortcut gets no replacements section. *(Plan's call: replacements can still be recorded from the return page.)*
- **`correct_po`:**
  - GET puts a hidden `seen_event` (the latest event pk, or empty) in the form.
  - POST passes it as an int, or None when blank.

- [ ] **Step 1: Write the failing tests** (`test_return_receive_views.py`)
  - `test_po_page_shows_returns_and_amount_to_pay`
    - Cola PO with a deducting return of 12 (607.50) → the page shows "Amount to pay", "₱11,542.50", "RET-0001" and "Deducting".
    - A log row "Returned to supplier" is shown.
  - `test_no_amount_to_pay_for_replacement_only`: only a for_replacement return → no "Amount to pay".
  - `test_return_button_hidden_when_nothing_returnable`: all 240 returned → no link to `/receiving/<pk>/return/`.
  - `test_receive_page_lists_owed`: a second Ordered PO from the same supplier → its receive page shows "Replacements owed" with `owed-<pk>-quantity`. A PO from another supplier doesn't.
  - `test_receive_with_owed_post`: receiving the second PO with `owed-<pk>-quantity=12` → the return becomes `replaced`; `Replacement.came_with` is the second PO.
  - `test_receive_owed_over_error_keeps_input`: 13 → 200, "Only 12 still owed.", and nothing is received (the PO is still Ordered).
  - `test_correction_page_stale`
    - Open the correction page and read `seen_event` from the context.
    - Create a return, then POST the correction with the old `seen_event` → the changed message, and the prices are unchanged.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite, `python manage.py test --parallel auto` → OK. Also check the receive page, return page and PO page in headless Chrome for JS errors, as Stage B did.
- [ ] **Step 5: Commit**: `feat(returns): returns and amount to pay on the PO page; replacements owed when receiving`.
