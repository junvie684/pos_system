# Split Payment (cash plus one e-payment) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A sale can be paid part in cash and part by one e-payment (GCash, Maya, …). Change is worked out on the cash part only. Receipts, refunds and every money-by-method report put each part under its own method.

**Architecture:**
- **Two new fields on `Sale`:** `split_method` and `split_amount`. A split sale keeps `payment_method='cash'`.
- **One new field on `Refund`:** `split_amount`, the part of the refund that goes back to the e-payment.
- **Archive copies:** the archive models (`ArchivedSale`, `ArchivedRefund`) carry the same fields.
- **Server-side maths:** `_settle_payment` checks and settles the split on the server. Refunds are split cash first.
- **Reports:** Cash Closing and `reports/pnl._collect` move each split sale's e-payment part from cash to its method. `_collect` also feeds P&L, tiles and charts.
- **Labels:** `get_payment_method_display()` says "Cash + GCash", so templates that already show it need no change.

**Tech Stack:** Django 6, PostgreSQL in production and SQLite locally, two databases (`default` and `archive`, routed by `archive/routers.py`), Django test runner, vanilla JS in `templates/sales/create_sale.html`.

**Spec:** `docs/superpowers/specs/2026-12-22-split-payment-design.md`

## Global Constraints

- A split sale is exactly **cash + one e-payment**:
  - `payment_method == 'cash'`;
  - `split_method` is one of the `Sale.PAYMENT_METHODS` codes except `cash`;
  - `Decimal('0.01') <= split_amount < total`.
- A non-split sale has `split_method == ''` and `split_amount == 0`. Existing rows are untouched.
- **New fields:** use `db_default` so the migrations are safe while the app runs.
  - `split_method`: `CharField(max_length=20, blank=True, db_default='', default='')`.
  - `split_amount`: `DecimalField(max_digits=10, decimal_places=2, db_default=Decimal('0.00'), default=Decimal('0.00'))`.
- **Cash due** = `total − split_amount`.
  - `cash_tendered` and `change_given` refer to the cash part.
  - Blank cash received means exact cash due.
  - `reference_number` is the e-payment's reference.
- **Server messages** (exact wording):
  - Split amount missing, ≤ 0 or ≥ total: `Enter the {Label} amount; it must be less than the total.`, where Label comes from `METHOD_LABELS`, e.g. GCash.
  - Missing reference, for methods in `REFERENCE_REQUIRED_METHODS`: `Enter the reference number to continue.` (existing text).
  - Cash short: `Cash received is less than the cash due.`
  - Invalid cash: `Enter a valid cash amount.` (existing text).
  - E-payment method not accepted: the existing "isn't accepted at this store" message.
  - Unknown split method code: `Invalid sale request. Please try again.` (existing).
- **Display label:**
  - A split sale shows `"Cash + " + METHOD_LABELS[split_method]`, e.g. `Cash + GCash`.
  - Otherwise it shows the method's own label, as today.
- **Refund split, cash first:**
  - `cash_left = (sale.total − sale.split_amount) − Σ(earlier refunds' total − split_amount)`;
  - `cash_part = min(refund_total, max(cash_left, 0))`;
  - `refund.split_amount = refund_total − cash_part`.
  - Non-split sales always get 0.
- **Refund wording:** `Give back ₱{cash} cash` or `Give back ₱{cash} cash and ₱{e} by {Label}`, with pesos formatted like `floatformat:"2g"` (₱1,234.50). Leave out the zero part: e.g. `Give back ₱100.00 by GCash` when the cash part is 0.
- **Split button:** shown in the till only when the store accepts at least one non-cash method (`enabled_methods`). There is no separate setting.
- **Pending (held) sales** store no payment: split fields stay `''` and 0, as cash_tendered does today.

## Review Focus

1. **Discount changes the total at checkout.** A split amount typed against the cart total becomes ≥ the server's total after a sale discount. Expect the server to reject it with the "must be less than the total" message, never to accept a split whose cash due is 0 or negative.
2. **Refunding a split sale in several parts.** The first refund uses up the cash and a later one goes to GCash. Expect each Refund's split to follow cash-first, counting earlier refunds, and to add up exactly to the refund totals.
3. **Cash Closing for a day of mixed sales.** Cash-only sales, split sales and GCash-only sales on the same day. Expect "Expected in drawer" to include only the cash parts, and refunds of split sales to reduce the drawer only by their cash part.
4. **Archived split sales in P&L.** After a split sale is archived, P&L "by payment method" still puts its e-payment part under GCash.
5. **The store switches GCash off with a split in the till's draft.** Expect the "isn't accepted" message and the draft kept; nothing saved.

---

### Task 1: Split fields, labels and archive copy

**Files:**
- Modify: `sales/models.py` (`Sale`, `Refund`), `archive/models.py` (`ArchivedSale`, `ArchivedRefund`), `archive/services.py`.
- Create (via `makemigrations`): `sales/migrations/0013_sale_split.py`, `archive/migrations/0007_archived_split.py`.
- Test: `sales/test_split_payment.py` (model part).

**Interfaces:**
- **Produces:**
  - `Sale.split_method`, `Sale.split_amount`; `Refund.split_amount`.
  - The same three fields on `ArchivedSale` / `ArchivedRefund`.
  - `Sale.is_split` property: `bool(self.split_method)`.
  - `Sale.cash_paid` property: `total − split_amount` for a split sale, `total` for a cash sale, `0` otherwise.
  - `Sale.get_payment_method_display()` override, returning the label per Global Constraints. `ArchivedSale` gets the same `is_split` and `get_payment_method_display`.
  - `archive/services.py` copies `split_method` and `split_amount` for sales and `split_amount` for refunds.

- [ ] **Step 1: Write failing tests**
  - `test_defaults_are_not_split`: a new `Sale` has `split_method == ''`, `split_amount == 0` and `is_split` False.
  - `test_split_label`: a sale with `payment_method='cash'`, `split_method='gcash'` and `split_amount=300` → `get_payment_method_display() == 'Cash + GCash'`. A plain gcash sale → `'GCash'`.
  - `test_cash_paid`: a split sale with total 1000 and split_amount 300 → `cash_paid == 700`. A cash sale with total 1000 → 1000. A gcash sale → 0.
  - `test_archive_copies_split`: archive a completed split sale with a partial refund (use the existing archive test helpers in `archive/tests`) → the `ArchivedSale` has the same `split_method` / `split_amount`, its label is `'Cash + GCash'`, and the `ArchivedRefund.split_amount` matches.
- [ ] **Step 2: Run them and see them fail.** Run `python manage.py test sales.test_split_payment`.
- [ ] **Step 3: Implement**, then `python manage.py makemigrations sales archive`. Rename the migrations as above and check both are `AddField` only.
- [ ] **Step 4: Run** `python manage.py test sales archive` → OK. Run `python manage.py makemigrations --check --dry-run` → "No changes detected".
- [ ] **Step 5: Commit**: `feat(sales): split payment fields and labels`.

---

### Task 2: Checkout settles a split (server)

**Files:**
- Modify: `sales/views.py`: the checkout view (POST fields, `form_state`, the disabled-method check) and `_settle_payment`; `PRESERVED_KEYS`.
- Test: `sales/test_split_payment.py` (checkout part). Follow the POST idioms of `sales/test_payment_options.py`.

**Interfaces:**
- **Consumes:** Task 1's fields.
- **Produces:**
  - **New POST fields:** `split_method` (blank = no split) and `split_amount`. They are kept in `form_state` and `PRESERVED_KEYS` as `split_method` / `split_amount`, so the till can restore them.
  - **`_settle_payment` signature:** `_settle_payment(sale, status, method, tendered_raw, reference, total, split_method='', split_raw='')`.
  - **When split:** it sets `sale.split_method`, `sale.split_amount`, `cash_tendered`, `change_given` and `reference_number` per Global Constraints.
  - **Pending sales:** they get `split_method=''` and `split_amount=0`.
- **Rules:**
  - A split requires `payment_method == 'cash'`. Otherwise the request is invalid.
  - The disabled-method check also covers `split_method`.

- [ ] **Step 1: Write failing tests.** Each sale totals ₱1,000: one product at 1000, no discount.
  - `test_split_cash_and_gcash`:
    - POST `payment_method=cash`, `split_method=gcash`, `split_amount=300`, `reference_number=1234`, `cash_tendered=1000`.
    - Expect a completed sale with `split_amount == 300`, `cash_tendered == 1000`, `change_given == 300` and `reference_number == '1234'`.
  - `test_split_blank_cash_is_exact`: blank `cash_tendered` → `cash_tendered == 700` and `change_given == 0`.
  - `test_split_amount_must_be_below_total`:
    - `split_amount` of 1000, 0, blank or `abc` gives the message `Enter the GCash amount; it must be less than the total.`
    - No sale is saved, and the preserved session holds `split_method` / `split_amount`.
  - `test_split_needs_reference`: GCash with no reference → `Enter the reference number to continue.`
  - `test_split_cash_short`: `cash_tendered=600` → `Cash received is less than the cash due.`
  - `test_split_after_discount_rejected` (Review Focus 1): a sale discount making the total ₱300, with `split_amount=300` → rejected with the "less than the total" message.
  - `test_split_method_disabled` (Review Focus 5): the tenant disables gcash → the "isn't accepted" message, no sale saved, and the cart preserved.
  - `test_split_requires_cash_method`: `payment_method=maya`, `split_method=gcash` → `Invalid sale request. Please try again.`
  - `test_pending_ignores_split`: `status=pending` with split fields → the saved sale has `split_method == ''` and `split_amount == 0`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Parse `split_amount` with `Decimal(...).quantize(CENT)`, rejecting non-finite values and values over `MAX_AMOUNT`, the same way `cash_tendered` is parsed.
- [ ] **Step 4: Run** `python manage.py test sales` → OK.
- [ ] **Step 5: Commit**: `feat(sales): take a split payment at checkout`.

---

### Task 3: Split in the till

**Files:**
- Modify: `templates/sales/create_sale.html`, and `sales/views.py` (`create_sale` context: the list of non-cash methods the store accepts; restoring the preserved split fields).
- Test: `sales/test_split_payment.py` (till page part).

**Interfaces:**
- **Consumes:** Task 2's POST fields and preserved keys.
- **Produces:** the till UI. When the store accepts any e-payment, a **Split** payment button (`data-pm="split"`) shows. Choosing it opens a panel `#split-panel` with:
  - the e-payment method select `#split-method`, listing the enabled non-cash methods;
  - the amount `#split-amount`;
  - the reference `#reference-number`, the existing field reused;
  - a live **Cash due** `#split-cash-due`;
  - the existing Cash received input with its Change line, which now works on the cash due.
- **Submit:** posts `payment_method=cash`, `split_method`, `split_amount` and the reference.
- **Client checks** mirror the server's messages: amount must be > 0 and < total; reference required for `EWALLET_METHODS`; cash received ≥ cash due.
- **Restore:** the draft and the preserved state restore the split panel.

- [ ] **Step 1: Write failing tests**
  - `test_split_button_when_ewallet_enabled`: the till page contains `data-pm="split"` and `id="split-panel"`, and `#split-method` lists GCash and Maya when both are enabled.
  - `test_no_split_button_cash_only`: a tenant with every non-cash method disabled → no `data-pm="split"`.
  - `test_preserved_split_restored`: after a failed split checkout (Task 2's below-total case), the till page's context or HTML carries the preserved `split_method` `gcash` and `split_amount` `1000`.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.** Use the till's existing payment-button and `calcChange` code.
  - The "pay" guard (around `paymentMethod === 'cash'`) and the hidden form fields must handle `split`.
  - On phones the panel must fit the existing payment area.
- [ ] **Step 4: Run** `python manage.py test sales` → OK. Then run a headless-Chrome check of the till for JS errors: choosing Split, typing 300 shows cash due ₱700.00, and cash received 1000 shows change ₱300.00. If you can't run Chrome, say so; the controller will.
- [ ] **Step 5: Commit**: `feat(sales): split payment in the till`.

---

### Task 4: Receipt and refunds

**Files:**
- Modify: `templates/sales/receipt.html`, `sales/views.py` (`refund_sale`), `templates/sales/refund_confirm.html`.
- Test: `sales/test_split_payment.py` (receipt and refund part).

**Interfaces:**
- **Consumes:** Tasks 1 and 2.
- **Produces:**
  - **Receipt payment block:** for a split sale, the rows `Payment Cash + GCash`, `GCash ₱300.00`, `Ref # 1234`, `Cash due ₱700.00`, `Cash ₱1,000.00` and `Change ₱300.00`, in the existing row style. Non-split receipts are unchanged.
  - **Refunds:** `refund_sale` stores `Refund.split_amount` per Global Constraints, computing the refund total from the same figures as `amount`.
  - **Refund page:** for a split sale, the confirmation page states the rule: "Money goes back in cash first (₱{cash_left} cash left on this sale), then by {Label}."
  - **Success message:** gains the "Give back …" sentence from Global Constraints for every refund. For a non-split sale paid with an e-payment, it is `Give back ₱X by GCash`; for cash, `Give back ₱X cash`.

- [ ] **Step 1: Write failing tests**
  - `test_receipt_shows_split`: the receipt for the Task 2 example contains `Cash + GCash`, `₱300.00`, `Cash due` and `₱700.00`.
  - `test_refund_cash_first_then_ewallet` (Review Focus 2):
    - A split sale of ₱1,000 (₱700 cash, ₱300 GCash) with two items at 500.
    - Refund item 1 → `split_amount == 0` (₱500 cash).
    - Refund item 2 → `split_amount == 300` (₱200 cash, ₱300 GCash).
    - The success messages contain `Give back ₱500.00 cash` and `Give back ₱200.00 cash and ₱300.00 by GCash`.
  - `test_refund_non_split_zero`: refunding a cash sale or a GCash sale → `split_amount == 0`, and the message names the method.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python manage.py test sales archive` → OK.
- [ ] **Step 5: Commit**: `feat(sales): split payment on receipts and refunds`.

---

### Task 5: Reports put each part under its method

**Files:**
- Modify: `reports/views.py` (`shift_report`) and `reports/pnl.py` (`_collect`, for main and archive rows).
- Test: `reports/test_split_payment.py`.

**Interfaces:**
- **Consumes:** Tasks 1, 2 and 4 (`split_method`, `split_amount`, `Refund.split_amount`).
- **Produces:**
  - **`shift_report`:**
    - A split sale adds `total − split_amount` to `by_method['cash']` and `split_amount` to `by_method[split_method]`.
    - The split sale counts once in `transaction_count`, and once in `method_counts` for each of its two methods.
    - `cash_refunds` = Σ over refunds of cash-method sales of `(refund total − refund.split_amount)`.
  - **`_collect`:**
    - In each bucket, after the existing per-method line sums, subtract Σ `split_amount` of the bucket's split sales from `by_method['cash']` and add it to `by_method[split_method]`.
    - Do the same for archived sales (`ArchivedSale.split_amount` / `split_method`).
    - Group the query by bucket and `split_method`, so the number of queries doesn't depend on how many sales there are.

- [ ] **Step 1: Write failing tests**
  - `test_cash_closing_mixed_day` (Review Focus 3):
    - Starting cash 500. Sales: ₱1,000 cash; ₱1,000 split (₱300 GCash); ₱400 GCash-only. A refund of ₱500 on the split sale, which goes back all in cash.
    - Expected values:
      - cash sales = 1700;
      - `method_rows` has Cash ₱1,700 from 2 sales and GCash ₱700 from 2 sales;
      - `transaction_count == 3`;
      - cash refunds = 500;
      - `net_amount == 500 + 1700 − 500 = 1700`.
  - `test_pnl_by_method_split`: the month's by-method figures for the split sale → cash 700 and gcash 300, with the month's sales total 1000.
  - `test_pnl_by_method_split_archived` (Review Focus 4): the same sale after archiving gives the same by-method figures.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite, `python manage.py test --parallel auto` → OK.
- [ ] **Step 5: Commit**: `feat(reports): split sales count under each method`.

---

## Deploy note

Two migrations, both adding columns with database defaults:
- `sales 0013`, applied with `python manage.py migrate`;
- `archive 0007`, applied with `python manage.py migrate --database=archive`.
