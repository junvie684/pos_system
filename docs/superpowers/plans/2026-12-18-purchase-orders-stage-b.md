# Purchase Orders — Stage B (Invoice discounts and corrections) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a PO is received, the user can enter the supplier invoice's whole-order discounts as "Less" lines (each a % or a ₱ amount, applied top to bottom). Product and batch costs then use the discounted price. A manager can later correct a received PO's actual prices and discounts with a logged **Correct prices / discount** action.

**Architecture:**
- Pure discount maths go in a new `receiving/discounts.py`.
- A received PO keeps its discount steps as `InvoiceDiscount` rows plus a `Delivery.discount_total`.
- Each line keeps its share of the discount in pesos (`DeliveryLine.discount_amount`).
- `DeliveryLine.cost_per_base` becomes the **discounted** cost. Everything that already reads it then uses the discounted figure without further changes: setting product cost, batch cost, void's "did this line set the cost?" check, and the "Cost went up" box.
- `unit_cost` stays the undiscounted actual price.

**Tech Stack:** Django, PostgreSQL in production and SQLite locally, Django test runner (`python manage.py test`), vanilla JS inline in templates.

**Spec:** `docs/superpowers/specs/2026-12-17-purchase-orders-design.md`.
- This stage covers the spec's **Invoice discounts** and **Discounts lower product costs** bullets (under *Receiving screen*), the whole of *Correcting a received PO*, and the PO total after discounts in *PO list*.
- Returns, Deduct, Replacement, "Replacements owed", "Amount to pay" and the revaluing of Deducting returns on correction are **Stage C**.
- Stage A is merged to main (`42d1ec9`). Plan file: `docs/superpowers/plans/2026-12-17-purchase-orders-stage-a.md`.

## Global Constraints

- **Discount steps:**
  - A PO has 0..10 "Less" steps (`MAX_DISCOUNT_LINES = 10`), applied **top to bottom in entry order**.
  - A % step takes that share of what is left after the steps above it, rounded to the centavo ROUND_HALF_UP.
  - A ₱ step subtracts its amount.
  - The total can't go below zero: a step larger than what is left is an error, not clamped.
- **Spec examples (must hold):**
  - ₱35,400 less 10% less 5% → steps ₱3,540.00 and ₱1,593.00, total ₱30,267.00.
  - ₱35,400 less 10% less ₱500 → steps ₱3,540.00 and ₱500.00, total ₱31,360.00.
- **Valid step values:**
  - %: above 0 and at most 100.
  - ₱: above 0.
  - Both are stored at 2 decimal places.
- **Spreading across lines:**
  - The total discount is spread over the lines in proportion to their actual line totals (received qty × actual price).
  - Shares round to the centavo and add up **exactly** to the total discount, using the largest-remainder method with ties going to the earlier line (the same algorithm as `sales.discounts._spread`).
  - A line received as 0 gets ₱0.00.
- **Cost:**
  - Product and batch cost per base unit = (line total − line's discount share) ÷ (received qty × unit factor), at 4 decimal places ROUND_HALF_UP.
  - With no discount it is exactly today's `cost_per_base(unit_cost, factor)`.
- **What is kept:** the undiscounted actual price (`DeliveryLine.unit_cost`) and the ordered figures are kept unchanged.
- **Permissions:**
  - Entering discounts while receiving (receive page and "Receive now") uses `feature_required('can_access_receiving')`.
  - Correct prices / discount uses `manager_or_admin_required`, and a reason is required (max 200 characters).
- **What a correction may change:**
  - It changes actual prices and discounts only, never quantities.
  - It is allowed only on a **Received** PO.
  - It updates the lines, the discount rows, `discount_total` and each line's batch `unit_cost`.
  - It updates the product cost only where this PO's line is still the product's `latest_line` **and** the product's cost still equals the line's old `cost_per_base`.
  - Past sales are never touched.
- **Logging:**
  - Every receive and every correction writes a `PurchaseEvent`.
  - A correction is kind `corrected`, labelled "Prices / discount corrected", with the reason as its note and `before`/`after` data.
- **Labels:**
  - A step is labelled "Less 10%" or "Less ₱500.00" (pesos with thousands separators, as `floatformat:"2g"`).
  - The discount section is headed "Invoice discounts".

## Review Focus

1. **Centavo drift.** With 3 lines of ₱100.00 and a ₱100 discount, the shares must be ₱33.34, ₱33.33 and ₱33.33, and the PO's net total must equal the sum of the line net totals. Test in Task 1 and Task 3.
2. **Void after a discounted receive.** The product's cost must go back to what it was before. This works only if void compares the product's cost against the discounted `cost_per_base`. Test in Task 3.
3. **A ₱ step bigger than what is left.** The user gets a clear error on the `discounts` field, and nothing is saved: the PO stays Ordered and stock is unchanged. Test in Task 3 (service) and Task 4 (page).
4. **Correcting a PO when a newer PO has since set the cost.** The product cost must stay at the newer PO's cost, while this PO's batch cost is still corrected. Test in Task 7.
5. **Lines received as 0.** A PO with a 0-quantity line and a % discount must not divide by zero; that line gets no share. A PO received entirely as 0 with a ₱ step is an error. Test in Task 1 and Task 3.

## File Structure

- **Create** `receiving/discounts.py`: `apply_discounts`, `spread`, `DiscountStep`, `DiscountError` and the constants. Pure maths, no database access.
- **Modify** `sales/discounts.py`: add the public alias `spread_by_share = _spread`, so receiving reuses the algorithm instead of copying it.
- **Modify** `receiving/models.py`:
  - `Delivery.discount_total`
  - `DeliveryLine.discount_amount`, `net_total`, and the new `cost_per_base`
  - the `InvoiceDiscount` model
  - the `corrected` event kind
- **Create** `receiving/migrations/0008_invoice_discounts.py`.
- **Modify** `receiving/services.py`:
  - `_set_discounts`
  - `receive_order` and `receive_delivery` gain `discounts`
  - the new `correct_order`
- **Modify** `receiving/forms.py`: `parse_discounts` and `parse_prices`.
- **Create** `templates/receiving/_discount_lines.html`: the "Invoice discounts" editor with its JS, shared by three screens.
- **Modify the views and templates:**
  - `receiving/views.py` and `receiving/urls.py`
  - `templates/receiving/receive_order.html`, `_new_delivery_form.html`, `delivery_detail.html` and `delivery_list.html`
  - `templates/products/product_history.html`
- **Create** `templates/receiving/correct_order.html`.
- **Modify** `receiving/admin.py`: show the discount rows read-only.
- **Tests:**
  - `receiving/tests/test_discounts.py` (maths)
  - `test_po_discounts.py` (models and services)
  - `test_po_discount_views.py` (screens)
  - `test_po_correct.py` (correction)

---

### Task 1: Discount maths

**Files:**
- Create: `receiving/discounts.py`
- Modify: `sales/discounts.py` (one-line alias after `_spread`)
- Test: `receiving/tests/test_discounts.py`

**Interfaces:**
- Produces:
  - `PERCENT = 'percent'`, `AMOUNT = 'amount'` and `KIND_CHOICES = [(PERCENT, '%'), (AMOUNT, '₱')]`.
  - `MAX_DISCOUNT_LINES = 10`.
  - `DiscountStep(NamedTuple)`, with `kind: str` and `value: Decimal`.
  - `class DiscountError(Exception)`: its message is shown to the user.
  - `apply_discounts(subtotal: Decimal, steps: list[DiscountStep]) -> list[Decimal]`: the peso amount of each step, in order. It raises `DiscountError('The discounts are more than the total.')` when a ₱ step exceeds what is left.
  - `spread(total_discount: Decimal, line_totals: list[Decimal]) -> list[Decimal]`: each line's share. It returns all `Decimal('0.00')` when `total_discount` is 0 or the line totals sum to 0. Otherwise it delegates to `sales.discounts.spread_by_share(total_discount, line_totals, sum(line_totals))`.
  - `step_label(kind, value) -> str`: "Less 10%" or "Less ₱1,500.00". Percentages drop trailing zeros: 10.00 → "10", 2.50 → "2.5".

- [ ] **Step 1: Write the failing tests** in `receiving/tests/test_discounts.py` (plain `SimpleTestCase`):

```python
D = Decimal
def test_spec_percent_then_percent(self):
    self.assertEqual(apply_discounts(D('35400.00'), [DiscountStep(PERCENT, D('10')), DiscountStep(PERCENT, D('5'))]),
                     [D('3540.00'), D('1593.00')])
def test_spec_percent_then_amount(self):
    self.assertEqual(apply_discounts(D('35400.00'), [DiscountStep(PERCENT, D('10')), DiscountStep(AMOUNT, D('500'))]),
                     [D('3540.00'), D('500.00')])
def test_percent_rounds_half_up(self):
    self.assertEqual(apply_discounts(D('33.35'), [DiscountStep(PERCENT, D('10'))]), [D('3.34')])  # 3.335
def test_amount_more_than_left_is_an_error(self):
    with self.assertRaisesMessage(DiscountError, 'The discounts are more than the total.'):
        apply_discounts(D('100.00'), [DiscountStep(PERCENT, D('50')), DiscountStep(AMOUNT, D('50.01'))])
def test_amount_equal_to_left_is_fine(self):
    self.assertEqual(apply_discounts(D('100.00'), [DiscountStep(AMOUNT, D('100'))]), [D('100.00')])
def test_no_steps(self):
    self.assertEqual(apply_discounts(D('100.00'), []), [])
def test_spread_adds_up_to_the_centavo(self):
    self.assertEqual(spread(D('100.00'), [D('100.00')] * 3), [D('33.34'), D('33.33'), D('33.33')])
def test_spread_proportional(self):
    self.assertEqual(spread(D('300.00'), [D('2700.00'), D('300.00')]), [D('270.00'), D('30.00')])
def test_spread_zero_line_gets_nothing(self):
    self.assertEqual(spread(D('10.00'), [D('0.00'), D('100.00')]), [D('0.00'), D('10.00')])
def test_spread_nothing_to_spread(self):
    self.assertEqual(spread(D('0.00'), [D('0.00'), D('0.00')]), [D('0.00'), D('0.00')])
def test_labels(self):
    self.assertEqual(step_label(PERCENT, D('10.00')), 'Less 10%')
    self.assertEqual(step_label(PERCENT, D('2.50')), 'Less 2.5%')
    self.assertEqual(step_label(AMOUNT, D('1500.00')), 'Less ₱1,500.00')
```

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_discounts`
Expected: an ImportError (`receiving.discounts` does not exist).

- [ ] **Step 3: Implement `receiving/discounts.py`, and add `spread_by_share = _spread` in `sales/discounts.py`**

Round with `quantize(Decimal('0.01'), ROUND_HALF_UP)`. Each % step's amount is rounded before it is subtracted from what is left.

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving.tests.test_discounts sales`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/discounts.py receiving/tests/test_discounts.py sales/discounts.py
git commit -m "feat(po): invoice discount math"
```

---

### Task 2: Discount fields, discounted line cost, migration

**Files:**
- Modify: `receiving/models.py`, `receiving/admin.py`
- Create: `receiving/migrations/0008_invoice_discounts.py` (`makemigrations receiving -n invoice_discounts`)
- Test: `receiving/tests/test_po_discounts.py` (`ModelTests` class)

**Interfaces:**
- Consumes: Task 1's `KIND_CHOICES` and `step_label`.
- Produces:
  - `Delivery.discount_total = DecimalField(max_digits=12, decimal_places=2, default=0)`.
  - `DeliveryLine.discount_amount = DecimalField(max_digits=12, decimal_places=2, default=0)`: this line's share of the invoice discounts, in pesos.
  - `DeliveryLine.net_total` (property): `line_total - discount_amount`.
  - `DeliveryLine.cost_per_base` (property, changed): when `quantity` is 0 or `discount_amount` is 0, it returns `cost_per_base(unit_cost, unit_factor)` as today. Otherwise it returns `(net_total / (quantity * unit_factor)).quantize(Decimal('0.0001'), ROUND_HALF_UP)`.
  - `DeliveryLine.net_unit_cost` (property): the discounted price per line unit (`net_total / quantity`, 2 decimal places, for display). It equals `unit_cost` when `quantity` is 0.
  - `class InvoiceDiscount(TenantModel)`, with:
    - `order` (FK `Delivery`, CASCADE, `related_name='discounts'`)
    - `position` (PositiveSmallIntegerField)
    - `kind` (CharField max 10, `KIND_CHOICES`)
    - `value` (Decimal 12,2)
    - `amount` (Decimal 12,2: the peso amount this step took)
    - `Meta.ordering = ['position', 'pk']`
    - a `label` property that returns `step_label(kind, value)`
  - `PurchaseEvent.KIND_CHOICES` gains `('corrected', 'Prices / discount corrected')`.

- [ ] **Step 1: Write the failing tests**

Use `make_delivery` from `receiving/tests/helpers.py`. Make one line of 10 @ ₱1,350.00 with `unit_factor=24`, then set `discount_amount = 1500.00`:

```python
self.assertEqual(line.net_total, D('12000.00'))
self.assertEqual(line.cost_per_base, D('50.0000'))
self.assertEqual(line.net_unit_cost, D('1200.00'))
```

The same line with `discount_amount = 0` keeps `cost_per_base == D('56.2500')`. A 0-quantity line with a discount (impossible in practice, but it guards the division) returns `cost_per_base(unit_cost, factor)`.

`InvoiceDiscount(kind='percent', value=D('10'))` has `label == 'Less 10%'`. Rows come back in `position` order.

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_discounts`
Expected: they FAIL or error (the fields don't exist).

- [ ] **Step 3: Add the fields, model and kind; generate `0008_invoice_discounts`**

The migration is schema-only. Both new numeric fields default to 0, so existing received POs keep exactly their current costs.

In admin, add `InvoiceDiscount` as a read-only inline on the existing Delivery admin (fields: `position`, `kind`, `value`, `amount`), and add `discount_amount` to the line inline's `readonly_fields`.

- [ ] **Step 4: Run the receiving tests to check they pass**

Run: `python manage.py test receiving products`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/models.py receiving/admin.py receiving/migrations/0008_invoice_discounts.py receiving/tests/test_po_discounts.py
git commit -m "feat(po): discount fields and discounted line cost"
```

---

### Task 3: Receiving with discounts (services)

**Files:**
- Modify: `receiving/services.py`
- Test: `receiving/tests/test_po_discounts.py` (`ReceiveDiscountTests` class; set up as `POServiceTests` in `test_po_services.py`: Cola, case of 24, cost 20.0000, 5 in stock)

**Interfaces:**
- Consumes:
  - Task 1's `apply_discounts`, `spread`, `DiscountStep` and `DiscountError`.
  - Task 2's fields.
- Produces:
  - `receive_order(order, *, received, delivered_on, receipt_number, notes, user, batch_details=None, discounts=(), log=True)`, where `discounts` is a list of `DiscountStep`.
  - `receive_delivery(..., discounts=())`: passes `discounts` through to `receive_order`.
  - `_set_discounts(order, lines, steps)`:
    - Computes `apply_discounts(sum(l.line_total for l in lines), steps)`.
    - Replaces the order's `InvoiceDiscount` rows with `position` 0..n-1.
    - Sets each line's `discount_amount` from `spread` and saves it (`update_fields=['discount_amount']`).
    - Sets `order.discount_total` and saves it.
    - Turns a `DiscountError` into `ReceivingError({'discounts': [str(exc)]})`.
  - Task 7 calls `_set_discounts` again.

- [ ] **Step 1: Write the failing tests**
  - `test_receive_with_two_steps`:
    - Setup: order 10 cases at ₱1,350.00; receive 10 at ₱1,350.00 with `[DiscountStep('percent', D('10')), DiscountStep('amount', D('150'))]`.
    - Order: `discount_total == D('1500.00')`.
    - Line: `discount_amount == D('1500.00')`, and `unit_cost` stays `D('1350.00')`.
    - Product: cost `D('50.0000')`, stock 5 + 240.
    - Discount rows `[(0, 'percent', D('10.00'), D('1350.00')), (1, 'amount', D('150.00'), D('150.00'))]`.
  - `test_discount_spread_over_lines`:
    - Setup: a second product, Chips (base unit), cost 25. Order Cola 2 cases at ₱1,350.00 and Chips 10 at ₱30.00; receive both as ordered, less 10%.
    - Line shares: ₱270.00 and ₱30.00. Chips cost `D('27.0000')`. Cola cost `(2700-270)/48` = `D('50.6250')`.
    - The sum of `net_total` over the lines equals the subtotal minus `discount_total`.
  - `test_batch_cost_is_discounted`: same as the first test, with Cola `track_batches=True` → the line's `Batch.unit_cost == D('50.0000')`.
  - `test_void_after_discounted_receive_restores_cost`: receive with discounts, then `void_delivery` → Cola cost back to `D('20.0000')`, stock back to 5.
  - `test_amount_too_big_saves_nothing`:
    - Setup: order 1 case at ₱100.00; receive it with `[DiscountStep('amount', D('150'))]`.
    - `ReceivingError` with `errors == {'discounts': ['The discounts are more than the total.']}`.
    - Status still `ordered`, stock 5, cost 20, no `InvoiceDiscount` rows.
  - `test_zero_received_line_with_percent`: two lines, one received as 0, less 10% → the 0 line gets ₱0.00 and the other line takes the whole discount.
  - `test_all_zero_with_amount_is_an_error`: every line received as 0, less ₱1 → `ReceivingError` keyed `discounts`.
  - `test_shortcut_with_discounts`: `receive_delivery(..., discounts=[DiscountStep('percent', D('10'))])` → cost uses the discount; a single `created_received` event.
  - `test_receive_event_records_discounts`: the `received` event's data has `discounts == [['percent', '10.00', '1350.00'], ['amount', '150.00', '150.00']]` and `discount_total == '1500.00'`.
  - `test_no_discounts_unchanged`: a receive without `discounts` gives cost `D('56.2500')` and `discount_total == 0` (the same as Stage A).

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_discounts`
Expected: FAIL (`receive_order` doesn't accept `discounts`).

- [ ] **Step 3: Implement**

In `receive_order`, after the existing checks:
1. Set `quantity` and `unit_cost` on **every** line in memory.
2. Call `_set_discounts(order, lines, discounts)`.
3. Then call `_apply_received_line` for each line with quantity > 0.

In `_apply_received_line`:
- Use `line.cost_per_base` instead of `cost_per_base(line.unit_cost, factor)`, both for the product cost and for the batch `unit_cost`.
- Add `'discount_amount'` to the line's `update_fields`.

The `received` and `created_received` events add `discounts=[[kind, str(value), str(amount)], ...]` and `discount_total=str(order.discount_total)`.

The `DiscountError` is raised inside the transaction, so nothing is saved.

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/services.py receiving/tests/test_po_discounts.py
git commit -m "feat(po): invoice discounts lower received costs"
```

---

### Task 4: Discounts on the receive page

**Files:**
- Modify: `receiving/forms.py`, `receiving/views.py` (`receive_po`, `_receive_rows` context), `templates/receiving/receive_order.html`
- Create: `templates/receiving/_discount_lines.html`
- Test: `receiving/tests/test_po_discount_views.py` (`ReceivePageTests`; set up as `POViewTests` in `test_po_views.py`)

**Interfaces:**
- Consumes:
  - Task 1's `DiscountStep`, `KIND_CHOICES` and `MAX_DISCOUNT_LINES`.
  - Task 3's `receive_order(..., discounts=)`.
- Produces:
  - `parse_discounts(data) -> (list[DiscountStep], dict[str, list[str]])` in `forms.py`. It reads `discount-<i>-kind` and `discount-<i>-value` for `i in range(MAX_DISCOUNT_LINES)`, in index order.
  - Rows are handled as follows:
    - A row with a blank value is skipped.
    - A kind other than `percent` or `amount` gives an error on `discount-<i>-value`: "Choose % or ₱."
    - A value that isn't a finite number gives "Enter a number." It is parsed like `_unit_cost`, quantized to 2 places.
    - A % value that is ≤0 or >100 gives "Enter a percentage above 0, up to 100."
    - A ₱ value that is ≤0 gives "Enter an amount above zero."
  - The partial `_discount_lines.html` takes `discount_rows` (a list of `{'kind', 'value', 'error'}`) and `discount_error` (a string for the `discounts` key).
    - It renders:
      - a `<section class="rcv-discounts">` headed "Invoice discounts"
      - one row per step: a select (`%` / `₱`), a value input named `discount-<i>-kind`/`-value`, and a remove button
      - an "Add less line" button, hidden at 10 rows
      - an `<output>` list showing each step's peso amount and the total after discounts
    - Its inline script defines `window.rcvDiscounts = { amounts(subtotal, section) -> {steps:[cents...], total:cents, over:bool}, bind(section, onChange) }`.
    - That script uses integer centavo maths with `Math.round` (half-up for positives), so it matches the server.
    - After a row is removed, the rows are renumbered 0..n-1.
  - The partial is used by Tasks 5 and 7.

- [ ] **Step 1: Write the failing tests**
  - `test_receive_page_has_discount_section`: GET the receive page → it contains "Invoice discounts" and `name="discount-0-kind"`.
  - `test_receive_post_with_discounts`:
    - POST the existing receive fields plus `discount-0-kind=percent`, `discount-0-value=10`, `discount-1-kind=amount` and `discount-1-value=150` (10 cases at ₱1,350.00).
    - It redirects to the detail page. `discount_total == D('1500.00')`, and Cola's cost is `D('50.0000')`.
  - `test_blank_discount_rows_ignored`: `discount-0-value=''` → it receives with `discount_total == 0`.
  - `test_bad_discount_values`, one case each, re-rendering the page with the message and nothing received:
    - `percent` with `0` → "Enter a percentage above 0, up to 100."
    - `percent` with `101` → the same message.
    - `amount` with `-5` → "Enter an amount above zero."
    - `amount` with `abc` → "Enter a number."
    - kind `x` → "Choose % or ₱."
  - `test_discount_more_than_total`: 1 case at ₱100.00 with `amount` `150` → the page shows "The discounts are more than the total.", the PO stays Ordered, and the posted discount row is still filled in.
  - `parse_discounts` unit test: rows 0 and 2 filled and row 1 blank → two steps, in order 0 then 2.

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_discount_views`
Expected: FAIL.

- [ ] **Step 3: Implement**

`receive_po`:
- Call `parse_discounts(request.POST)` and merge its errors.
- Pass `discounts=` to `receive_order`.
- Add `discount_rows` (the posted rows, or none on GET) and `discount_error` (`errors.get('discounts')`) to the context.
- Add `discount-*` keys and `discounts` to the `known` set, so they don't show as general errors.

`receive_order.html`:
- Include the partial below the lines table.
- The footer shows **Subtotal**, then one row per step with its amount, then **Total**.
- The page's `refresh()` passes its subtotal to `rcvDiscounts.amounts`.
- When `over` is true, it shows "The discounts are more than the total." under the section and disables Confirm received.

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/forms.py receiving/views.py templates/receiving/receive_order.html templates/receiving/_discount_lines.html receiving/tests/test_po_discount_views.py
git commit -m "feat(po): invoice discounts on the receive page"
```

---

### Task 5: Discounts in "Receive now"

**Files:**
- Modify: `receiving/views.py` (`new_delivery`), `templates/receiving/_new_delivery_form.html`
- Test: `receiving/tests/test_po_discount_views.py` (`ReceiveNowTests`)

**Interfaces:**
- Consumes:
  - Task 4's `parse_discounts`, the partial and `window.rcvDiscounts`.
  - Task 3's `receive_delivery(..., discounts=)`.

- [ ] **Step 1: Write the failing tests**
  - `test_receive_now_with_discount`: POST `new_delivery` as Stage A's `test_new_po_receive_now_shortcut` does, plus `discount-0-kind=percent` and `discount-0-value=10` → JSON success, and the new PO has `discount_total` equal to 10% of its total.
  - `test_save_as_ordered_ignores_discounts`: `action=order` with discount fields → success, Ordered, and no `InvoiceDiscount` rows.
  - `test_receive_now_bad_discount`: `discount-0-value=abc` with `action=receive` → JSON `success: false` with an error on `discount-0-value`.
  - `test_receive_now_discount_more_than_total`: → JSON error on `discounts`.

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_discount_views`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement**

`new_delivery`:
- Only when `receiving`, call `parse_discounts` and pass `discounts=` to `receive_delivery`.
- Save as ordered never reads the discount fields.

In the modal:
- Include the partial inside an element with the class `rcv-receive-only`, so it shows only after "Receive now" is pressed, like the date and invoice fields.
- The modal's save JS appends every `discount-*` input to the `FormData`.
- Its total refresh uses `rcvDiscounts`.
- Errors keyed `discount-<i>-value` or `discounts` show under the section.
- Opening the modal fresh, or for an edit, starts with no discount rows.

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/views.py templates/receiving/_new_delivery_form.html receiving/tests/test_po_discount_views.py
git commit -m "feat(po): invoice discounts when receiving without an order"
```

---

### Task 6: Show discounts on the PO page, list and product history

**Files:**
- Modify: `receiving/views.py` (`delivery_detail`, `_render_delivery_list`), `templates/receiving/delivery_detail.html`, `templates/receiving/delivery_list.html`, `templates/products/product_history.html`
- Test: `receiving/tests/test_po_discount_views.py` (`DisplayTests`)

**Interfaces:**
- Consumes: Task 2's `discounts`, `discount_total`, `net_unit_cost` and `discount_amount`.
- Produces:
  - In the detail context: `subtotal` (the old `total`), `discounts` (the rows), and `total = subtotal - delivery.discount_total`.
  - In the list: the annotation `received_net = received_total - F('discount_total')` (this needs an `ExpressionWrapper` with the money field). The Total cost column shows it for received and voided POs.

- [ ] **Step 1: Write the failing tests**

Use a PO received at 10 cases @ ₱1,350.00, less 10% and less ₱150.
- `test_detail_shows_discounts`: the detail page contains:
  - "Subtotal" and "₱13,500.00"
  - "Less 10%" and "₱1,350.00"
  - "Less ₱150.00"
  - a Total of "₱12,000.00"
  - an "After discount" column showing "₱1,200.00"
- `test_detail_without_discounts_has_no_discount_rows`: there is no "After discount" column and no "Less " row.
- `test_list_total_is_after_discount`: the list row for that PO shows "₱12,000.00", not "₱13,500.00".
- `test_cost_went_up_uses_discounted_cost`:
  - Setup: the previous cost is 52, and a receive at ₱1,350.00/case less 10% and less ₱150 gives 50.0000.
  - Result: the "Cost went up" box is absent, because 56.25 undiscounted would have been a rise.
- `test_product_history_shows_discounted_price`: the history row shows "₱1,350.00" and "after discount ₱1,200.00".

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_discount_views products`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement**

Detail page:
- When `delivery.discount_total` is above 0, add an "After discount" column (`net_unit_cost`, "per {{ unit_name }}" as the price columns do).
- The footer shows Subtotal, one "Less …" row per discount with "−₱amount", then Total.
- The "Cost went up" check uses `line.cost_per_base`, which is already discounted, so it needs no change.

Product history:
- Append "after discount ₱x" (`net_unit_cost`) to the price cell when `line.discount_amount` is above 0.

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving products`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add receiving/views.py templates/receiving/delivery_detail.html templates/receiving/delivery_list.html templates/products/product_history.html receiving/tests/test_po_discount_views.py
git commit -m "feat(po): show invoice discounts and discounted totals"
```

---

### Task 7: Correct prices / discount

**Files:**
- Modify: `receiving/services.py`, `receiving/forms.py`, `receiving/views.py`, `receiving/urls.py`, `templates/receiving/delivery_detail.html`
- Create: `templates/receiving/correct_order.html`
- Test: `receiving/tests/test_po_correct.py` (`CorrectServiceTests`, `CorrectViewTests`)

**Interfaces:**
- Consumes:
  - Task 3's `_set_discounts`.
  - Task 4's `parse_discounts` and partial.
  - `latest_line` and `_locked_products`.
- Produces:
  - `correct_order(order, *, prices: dict[int, Decimal], discounts: list[DiscountStep], reason: str, user) -> Delivery` in `services.py`. It raises `ReceivingError`:
    - `{'reason': ['Give a reason.']}` when the reason is blank.
    - `{'__all__': ['Only a received purchase order can be corrected.']}` when the PO is not Received.
    - `{'__all__': ['This purchase order changed while you were correcting it. Open it again.']}` when `prices` doesn't cover exactly the lines with quantity > 0.
    - `{'__all__': ['Nothing changed.']}` when no price and no discount step differs.
    - `discounts` errors as raised by `_set_discounts`.
  - `parse_prices(data, lines) -> (dict[int, Decimal], errors)` in `forms.py`: reads `line-<pk>-unit_cost` with `_unit_cost`, giving a `COST_ERROR` on a bad value.
  - URL `<int:pk>/correct/`, name `correct_order`, view `correct_po`, decorated with `manager_or_admin_required`.

The algorithm, inside one `transaction.atomic()`:
1. Lock the PO with `select_for_update`.
2. Load its lines that have quantity > 0, `_locked_products` for them, and their batches with `select_for_update`.
3. Record `before`: `{'lines': [[pk, str(unit_cost), str(discount_amount), str(cost_per_base)]], 'discounts': [[kind, str(value), str(amount)]], 'discount_total': str}`.
4. Keep each line's old `cost_per_base`, set the new `unit_cost` (and save it), and run `_set_discounts(order, received_lines_of_order, discounts)`.
5. For each line:
   - If it has a batch, set `batch.unit_cost = line.cost_per_base`.
   - If `latest_line(product).pk == line.pk`, the product's cost is not None, and `product.cost.quantize(0.0001) == old cost_per_base`, set `product.cost = line.cost_per_base`.
6. Log `corrected` with `note=reason[:200]`, `before` and `after` (the same shape).

Lines received as 0 are not shown and are not changed. Their `discount_amount` stays 0, because their line total is 0.

- [ ] **Step 1: Write the failing tests**

`CorrectServiceTests`: Cola is batch-tracked. Receive 10 cases at ₱1,350.00 less 10% on Dec 1, which gives cost 50.6250.
- `test_correct_price_and_discount`:
  - Setup: `prices={line: D('1200.00')}`, `[DiscountStep('percent', D('10'))]`, reason "Invoice re-checked".
  - Line: `unit_cost == D('1200.00')`, `discount_amount == D('1200.00')`.
  - Product cost `D('45.0000')`, batch `unit_cost == D('45.0000')`, stock unchanged.
  - One `corrected` event with the reason as its note, `before` showing '1350.00' and `after` showing '1200.00'.
- `test_correct_discount_only`: same price, discounts `[]` → `discount_total == 0`, cost `D('56.2500')`.
- `test_newer_po_keeps_product_cost`:
  - Setup: a second PO received on Dec 5 at ₱1,440.00/case, giving cost 60.0000. Then correct the first PO's price to ₱1,200.00.
  - Product cost stays `D('60.0000')`, but the first PO's batch becomes `D('45.0000')`.
- `test_hand_edited_cost_kept`: set the product's cost to 99 by hand → after correcting, the cost is still 99.
- `test_refusals`, one assertion each:
  - blank reason
  - an Ordered PO
  - a Voided PO
  - nothing changed
  - a ₱ step more than the total (nothing saved: price unchanged)
- `test_void_after_correction_restores_cost`: correct, then void → cost back to the pre-PO 20.0000.

`CorrectViewTests`:
- `test_staff_without_manager_gets_403`: a receiving user who isn't a manager is refused at GET and POST (same check as `test_cancel_requires_manager`).
- `test_correct_page_prefilled`: the manager's GET shows each received line's actual price, the existing discount rows (`value="10.00"`) and a required reason field.
- `test_correct_post`: POST prices, discounts and reason → redirects to detail with the message "PO-0001 corrected.". The history shows "Prices / discount corrected" and the reason.
- `test_correct_not_received_redirects`: GET on an Ordered PO → redirect to detail with an info message.
- `test_detail_shows_correct_button_for_manager_only`: a "Correct prices / discount" link appears on a Received PO for a manager only, and never on Ordered, Cancelled or Voided POs.
- `test_other_store_404`.

- [ ] **Step 2: Run the tests to check they fail**

Run: `python manage.py test receiving.tests.test_po_correct`
Expected: FAIL.

- [ ] **Step 3: Implement the service, form helper, view, URL, page and detail button**

The page follows `receive_order.html`'s layout:
- The header shows PO #, Supplier, Received on and Invoice / DR #.
- The lines table has Product, Received qty (read-only), Actual price (an input), and Line total.
- Then the shared discount partial (prefilled from `order.discounts`), the Subtotal / Less / Total footer, a Reason input (`name="reason"`, maxlength 200, required), and the buttons "Back" and "Save correction".
- A note above the button reads: "Past sales keep the cost they were recorded with."

- [ ] **Step 4: Run the tests to check they pass**

Run: `python manage.py test receiving`
Expected: OK.

- [ ] **Step 5: Run the full suite**

Run: `python manage.py test --parallel auto`
Expected: OK (about 900 tests). If the parallel runner hides a traceback behind a pickling error, re-run that module without `--parallel`.

- [ ] **Step 6: Commit**

```bash
git add receiving/services.py receiving/forms.py receiving/views.py receiving/urls.py templates/receiving/correct_order.html templates/receiving/delivery_detail.html receiving/tests/test_po_correct.py
git commit -m "feat(po): correct a received PO's prices and discounts"
```

---

## Notes for Stage C

- `correct_order` is where Deducting returns get revalued; the spec says Deducted ones keep their value. Stage C adds that step after step 5 of the algorithm.
- A return line's value is quantity × that line's discounted cost, `cost_per_base × unit_factor`. That is already available after this stage.
