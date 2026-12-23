# Customer Points and Freebies Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Customers earn points on completed sales and trade them for products the store marks as freebies, with every balance change recorded.

**Architecture:** A `PointsEntry` ledger in the `customers` app; a customer's balance is the sum of their entries. `customers/points.py` owns all points math and every write to the ledger. Checkout (`sales/views._checkout`) and refunds (`sales/views.refund_sale`) call it inside their existing transactions. Freebie lines are ordinary `SaleItem`s with `unit_price` 0 and `points_used` > 0, posted by the till with an extra `items-N-freebie` field and kept out of discount math.

**Tech Stack:** Django 6.0, SQLite locally / PostgreSQL in production, server-rendered templates with inline JS.

**Spec:** `docs/superpowers/specs/2026-12-24-customer-points-design.md`

## Global Constraints

- Run Python as `C:/Webserver/POS/.venv/Scripts/python.exe` from `pos_system/` (never source `activate` in Git Bash).
- Store-scoped models subclass `tenants.base_model.TenantModel`; `objects` is store-scoped, `all_objects` is not.
- Two databases: after adding fields to `archive` models, migrations must apply on both (`migrate` and `migrate --database archive`); `makemigrations --check` must report no changes at the end of every task.
- Django template comments `{# #}` are single-line only (`receiving.tests.test_template_comments`).
- Dates: `timezone.localdate()` (Asia/Manila).
- Manager = `user.is_staff or user.is_superuser`; settings pages use `accounts.decorators.manager_or_admin_required`.
- Points are whole numbers. Points earned = `floor(amount / peso_per_point)` on the whole sale.
- Defaults: `Tenant.points_enabled = False`, `Tenant.peso_per_point = 100` (range 1–100000), `Product.earns_points = True`, `Product.is_freebie = False`, `freebie_points` 1–1000000.
- A freebie is always one base unit (`unit` None, `unit_factor` 1).
- New pages work at 390px width with no sideways scroll.
- Commit trailer: `Co-Authored-By: <your model name> <noreply@anthropic.com>`.

## Review Focus

1. **A product saved without the points section** (bulk import, receiving quick-add, any `ProductForm` built from a dict) must keep `earns_points` True. An HTML checkbox that is not posted reads as False. Owner: Task 2 (`test_form_without_points_section_keeps_values`).
2. **Two tills spending the same points at once.** The customer row is locked with `select_for_update` before the balance is read, and before any product lock, so lock order stays the same everywhere. Owner: Task 3 (SQLite can't show the race; the reviewer checks the lock order by reading).
3. **The cashier switches the customer after claiming a freebie, or the post is hand-crafted with no customer.** The till removes freebie lines, and the server refuses freebie lines without a customer. Owner: Task 3 (`test_freebie_without_customer_refused`), Task 4.
4. **Partial refund rounding.** A ₱250 sale at ₱100/pt earns 2. Refunding a ₱50 item leaves ₱200, which is still 2, so nothing is taken back. Refunding another ₱60 leaves ₱140, which is 1, so 1 is taken back. Owner: Task 5 (`test_partial_refunds_take_back_by_floor`).
5. **A held sale whose freebie changed before it is resumed** (freebie unticked, product inactive, base unit split): the line is dropped with the existing removed notice, and never charged as a normal line. Owner: Task 3 (`test_resume_drops_stale_freebie`).

---

### Task 1: Ledger, fields and migrations

**Files:**
- Modify: `tenants/models.py` (Tenant: `points_enabled`, `peso_per_point`)
- Modify: `products/models.py` (Product: `earns_points`, `is_freebie`, `freebie_points`)
- Modify: `sales/models.py` (Sale: `points_rate`; SaleItem: `points_used`, `earns_points`)
- Modify: `archive/models.py` (ArchivedSaleItem: `points_used`, `earns_points`), `archive/services.py` (`_copy` copies both)
- Modify: `customers/models.py` (PointsEntry)
- Create: `customers/points.py`
- Modify: `tenants/admin_views.py` (`delete_store` deletes PointsEntry, next to the CashDrop line)
- Migrations in tenants, products, sales, archive, customers
- Test: `customers/test_points_ledger.py`, plus one test in `archive/tests.py`

**Interfaces:**
- Produces:
  - `Tenant.points_enabled: bool = False` and `Tenant.peso_per_point: PositiveIntegerField = 100` (validators 1..100000).
  - `Product.earns_points = BooleanField(default=True)`, `Product.is_freebie = BooleanField(default=False)`, `Product.freebie_points = PositiveIntegerField(null=True, blank=True)`.
  - `Sale.points_rate = PositiveIntegerField(null=True, blank=True)`: the rate used, or None when the sale earns nothing (points off, or no customer).
  - `SaleItem.points_used = PositiveIntegerField(default=0)` holds the total for the line, so per unit = `points_used // quantity`. `SaleItem.earns_points = BooleanField(default=False)`: a snapshot at completion, and False on freebie lines. Existing rows get False; they have no `points_rate`, so it never matters. Same two fields on `ArchivedSaleItem`, use `db_default` like `split_amount`.
  - `PointsEntry(TenantModel)` fields:
    - `customer` FK, CASCADE, `related_name='points_entries'`
    - `points` IntegerField (signed)
    - `kind` CharField(20), choices `KINDS`
    - `sale_id` PositiveIntegerField null; `or_number` PositiveIntegerField null
    - `reason` CharField(200) blank
    - `created_by` FK User, SET_NULL null; `created_by_name` CharField(150) blank
    - `created_at` auto_now_add, db_index
    - `Meta.ordering = ['-created_at', '-pk']`; index on (`tenant_id`, `customer`)
  - Kind constants in `customers/models.py`:
    - `EARNED='earned'`, label "Earned"
    - `CLAIMED='claimed'`, label "Freebie claimed"
    - `EARN_BACK='earn_back'`, label "Refund: points taken back"
    - `CLAIM_BACK='claim_back'`, label "Refund: freebie points returned"
    - `ADJUSTMENT='adjustment'`, label "Adjustment"
  - `customers/points.py`:
    - `balance(customer) -> int`: sum of entries, 0 if none.
    - `balances(customer_ids) -> dict[int, int]`: one query; missing ids map to 0.
    - `points_for(amount: Decimal, rate: int | None) -> int`: `floor(amount / rate)`; 0 when rate is None or amount ≤ 0.
    - `earning_amount(lines) -> Decimal`: sum of `unit_price*qty - discount` over lines where `earns_points` is true. `lines` are objects with `earns_points`, `unit_price`, `quantity`, `discount`.
    - `add_entry(customer, points, kind, *, user=None, sale=None, reason='') -> PointsEntry | None`: writes nothing and returns None when `points == 0`; copies `sale.pk`/`sale.or_number` and `user.get_username()`.

- [ ] **Step 1: Write failing tests** in `customers/test_points_ledger.py`. Use the store setup pattern from `sales/test_split_payment.py`.
  - `test_balance_is_sum_of_entries`: entries +10, -3 → `balance == 7`; no entries → 0.
  - `test_balances_one_query`: two customers, one without entries; `assertNumQueries(1)`; result `{a: 7, b: 0}`.
  - `test_points_for_floors`: `points_for(Decimal('299.99'), 100) == 2`, `points_for(Decimal('99.99'), 100) == 0`, `points_for(Decimal('500'), None) == 0`.
  - `test_earning_amount_skips_non_earning`: lines (100×2, discount 10, earns) and (50×1, not earning) → `Decimal('190')`.
  - `test_add_entry_zero_writes_nothing` and `test_add_entry_copies_sale_and_user` (or_number, created_by_name).
  - `test_delete_store_deletes_points`: follow the CashDrop case in tenants tests.
  - In `archive/tests.py`: `test_archive_copies_points_fields`: a sale item with `points_used=50, earns_points=True` is archived with both values.
- [ ] **Step 2:** Run `C:/Webserver/POS/.venv/Scripts/python.exe manage.py test customers.test_points_ledger`. Expected: errors (model or module missing).
- [ ] **Step 3:** Add the fields, model, constants, `points.py`, the `_copy` lines and the `delete_store` line. Run `makemigrations`, then `migrate` and `migrate --database archive`.
- [ ] **Step 4:** Run the new tests plus `archive tenants`. Expected: PASS. Then run `makemigrations --check`. Expected: "No changes detected".
- [ ] **Step 5:** Commit `feat(points): points ledger and the fields for earning and freebies`.

### Task 2: Settings page, product form, unit split

**Files:**
- Create: `customers/views_points.py` (settings view; Task 6 adds more here)
- Modify: `customers/urls.py` (`points/settings/` → name `points_settings`)
- Create: `templates/customers/points_settings.html` (styled like `templates/sales/discount_settings.html`)
- Modify: `templates/customers/customer_list.html` (managers see a "Points settings" link in the header)
- Modify: `products/forms.py` (ProductForm fields and clean), the product add/edit template(s) used by `products/views.py` (a **Customer points** section with the hidden marker `points_section=1`)
- Modify: `products/split.py` (`split_base_unit` sets `is_freebie=False`) and the split confirmation template (notice when `product.is_freebie`)
- Test: `customers/test_points_settings.py`, `products/test_points_fields.py`

**Interfaces:**
- Consumes: Task 1 fields.
- Produces:
  - URL `customers:points_settings`.
  - Form field names `points_enabled` (checkbox) and `peso_per_point`.
  - ProductForm includes `earns_points`, `is_freebie`, `freebie_points`.

Copy (exact):
- Saved: `Customer points settings saved.`
- Bad rate: `Pesos per point: enter a whole number from 1 to 100000.`
- Freebie with no points: `Enter the points needed (1 to 1000000).`
- Split notice: `Customer freebie will be turned off. Set Points needed again for the new unit size.`

Form rule: when the bound data has no `points_section`, `ProductForm.clean()` resets the three points fields in `cleaned_data` to the instance's values (on Add: `True`, `False`, `None`). Import and receiving quick-add never post the section, so they keep the defaults.

- [ ] **Step 1: Write failing tests.**
  - `test_settings_manager_only`: a cashier is redirected or refused, the same way as discount settings.
  - `test_settings_saves`: post `points_enabled=on, peso_per_point=50` → the tenant has both values and the message appears.
  - `test_settings_rejects_bad_rate`: `0`, `100001`, `2.5`, `abc` are each refused with the exact message, and the tenant is unchanged.
  - `test_product_freebie_needs_points`: `is_freebie` on with blank points → the form error has the exact message.
  - `test_product_saves_points_fields`: the edit form with marker posts `earns_points` unticked, `is_freebie` ticked, `freebie_points=50` → saved.
  - `test_form_without_points_section_keeps_values`: a ProductForm on dict data without the marker, for a new product → `earns_points` True. For an existing product with `is_freebie=True, freebie_points=40` → unchanged.
  - `test_import_keeps_earns_points`: run a one-row import through `products.import_save.import_rows` (as in `products/tests_import/test_save.py`); the product has `earns_points` True.
  - `test_split_turns_freebie_off`: split a freebie product → `is_freebie` False; the preview page for a freebie shows the notice text.
- [ ] **Step 2:** Run the two test modules. Expected: FAIL.
- [ ] **Step 3:** Implement. Validate the rate as a whole number with `str.isdigit` and the range check; don't use `_decimal`.
- [ ] **Step 4:** Run `customers.test_points_settings products.test_points_fields products` (the whole products app, for the import and split tests). Expected: PASS.
- [ ] **Step 5:** Commit `feat(points): store points settings, product points fields, split turns freebie off`.

### Task 3: Checkout earns points and takes freebies (server)

**Files:**
- Modify: `sales/views.py`:
  - `_posted_line` / `_parse_lines` / `_line_discounts` skip freebie lines.
  - New `_parse_freebies(post)`.
  - `_checkout` validates, locks, creates freebie lines and writes entries.
  - `resume_sale` rebuilds freebie lines.
- Modify: `customers/points.py` (`record_sale_points`)
- Test: `sales/test_points_checkout.py`

**Interfaces:**
- Consumes:
  - From Task 1: `balance`, `points_for`, `earning_amount`, `add_entry`, and the kinds.
  - From Task 2: `Tenant.points_enabled` / `peso_per_point`.
- Produces:
  - **Posted freebie line:** `items-N-product`, `items-N-quantity`, `items-N-freebie=1`, `items-N-base`. No unit, no discount fields.
  - **`_parse_freebies(post) -> dict[int, tuple[int, str]]`:** `{product_id: (qty summed, base shown)}`, for lines with `items-N-freebie == '1'`. `_parse_lines` and `_line_discounts` ignore those lines.
  - **`record_sale_points(sale, items, customer, rate, user) -> tuple[int, int]`:**
    - returns `(earned, used)`
    - writes one EARNED entry `points_for(earning_amount(items), rate)`, then one CLAIMED entry `-sum(points_used)`
    - zero entries are skipped
  - **Cart lines in the preserved or failed cart** carry `'freebie': True, 'points': <per unit>` and `unit_price` 0.
  - **Resumed freebie lines** carry `'freebie': True, 'points': <per unit>` and `unit_price` 0.

Copy (exact):
- `FREEBIE_NO_CUSTOMER = 'Choose the customer before claiming a freebie.'`
- `FREEBIE_POINTS_OFF = 'Customer points are turned off for this store.'`
- `FREEBIE_GONE = '{name} is no longer a customer freebie. Remove it from the cart.'`
- `FREEBIE_SHORT = '{customer} has {balance} points; these freebies need {needed}.'`

Checkout rules:
- **No valid lines:** "No valid items in the sale." applies only when there are neither regular nor freebie lines.
- **Freebie pre-checks**, held and completed alike:
  - freebie lines but no customer → `FREEBIE_NO_CUSTOMER`
  - points off → `FREEBIE_POINTS_OFF`
  - a product that is not active or not `is_freebie`, or whose posted base differs from `base_unit` → `FREEBIE_GONE`
- **Stock:** freebie quantity adds to `base_totals` for the stock pre-check, deduction and `take_for_sale`. All lines are locked in the same sorted product pass.
- **Inside the transaction, completed only:**
  - When there are freebie lines, lock the customer first: `Customer.objects.select_for_update().get(pk=customer.pk)`, **before** the product locks.
  - After the product locks, check `balance(customer) >= Σ locked.freebie_points × qty`. Otherwise raise `CheckoutError(FREEBIE_SHORT…)`.
- **Freebie `SaleItem`:**
  - price and discount: `unit=None`, `unit_name=base_unit`, `unit_factor=1`, `unit_price=0`, `discount=0`
  - `unit_cost` as for a sold line
  - `points_used = freebie_points × qty`, `earns_points=False`
  - created after the regular lines, and goes through `_record_batch_pieces`
- **Regular lines:** `earns_points = product.earns_points` (locked row).
- **Sale points:**
  - `sale.points_rate = tenant.peso_per_point` only if completed, points on and a customer is set; otherwise None.
  - Call `record_sale_points` after the payment is settled, completed only.
- **Held sales:** save freebie lines with their current `points_used`. Completion recomputes everything.
- **Resume:** a freebie line, recognised by `points_used > 0`, is dropped into `pending_removed` as `f'{name} (freebie)'` when the product is inactive, not `is_freebie`, or `unit_factor > 1`.

- [ ] **Step 1: Write failing tests** in `sales/test_points_checkout.py`. Post through the real view the way `sales/test_split_payment.py` does.
  - `test_completed_sale_with_customer_earns`: rate 100, two earning lines totaling ₱350 with a ₱20 sale discount → 3 points, `points_rate == 100`, one EARNED entry with `or_number`.
  - `test_non_earning_product_excluded`.
  - `test_no_customer_or_points_off_earns_nothing`: no entry, `points_rate` None.
  - `test_held_sale_earns_nothing_until_completed`.
  - `test_freebie_claim`: balance 60, freebie 50 × 1 → a SaleItem with price 0 and `points_used` 50; stock down 1; CLAIMED −50; sale total = the regular lines only.
  - `test_freebie_only_sale_completes_at_zero`: has an OR number, cash sale.
  - `test_freebie_short_refused`: balance 40 → the exact message, nothing saved, stock unchanged, cart preserved with `freebie: True`.
  - `test_freebie_without_customer_refused`, `test_freebie_points_off_refused`, `test_unticked_freebie_refused`.
  - `test_freebie_not_discounted`: a sale-wide discount on a cart with a freebie → the freebie line's discount is 0, and the regular lines carry the whole discount.
  - `test_freebie_does_not_earn`.
  - `test_resume_keeps_freebie_line` and `test_resume_drops_stale_freebie`: unticked → listed as removed.
- [ ] **Step 2:** Run `manage.py test sales.test_points_checkout`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `sales` (the whole app, because checkout is shared). Expected: PASS.
- [ ] **Step 5:** Commit `feat(points): checkout earns points and gives freebies`.

### Task 4: The till: balance, Claim freebie, freebie lines

**Files:**
- Modify: `sales/views.py` (`_pos_screen_context`)
- Modify: `templates/sales/create_sale.html`
- Test: `sales/test_points_checkout.py` (context tests)

**Interfaces:**
- Consumes: Task 3's posted field names and cart line keys; `customers.points.balances`.
- Produces:
  - `points_on` (bool)
  - `freebies`: active `is_freebie` products, as `{id, name, points, stock (sellable), base}`, sorted by points then name
  - `customer_points`: `{customer pk: balance}`
  - The two lists are passed with `json_script`.

Behaviour:
- **Balance and button:** with `points_on` and a customer picked, the cart shows "N points" next to the customer picker and a **Claim freebie** button. With walk-in or points off, neither shows.
- **Picker:** the button opens a list styled like the existing unit picker. Rows show name and points. A row is disabled when its points exceed the balance minus the points already claimed in the cart, or when it is out of stock.
- **Freebie line:**
  - cart key `'f' + id`
  - badge "Freebie · N pts", subtotal ₱0
  - qty +/− capped by balance and stock (shared with any normal line of the product, via the existing `baseInCart`)
  - no discount button
- **Totals:** discount math, totals and `needsApproval` skip freebie lines.
- **Changing customer:** removes freebie lines and announces "Freebies removed: the customer changed." in the existing `cart-status` live region.
- **Server round-trips:** `buildItemFields` posts the freebie fields from Task 3. `serverLine` and the resumed `pending_cart` rebuild freebie lines from `freebie`/`points`. The draft (`saveDraft`) keeps them.
- **Layout:** at 390px, no sideways scroll and no JS errors.

- [ ] **Step 1: Write failing tests.**
  - `test_pos_context_points_off_has_no_freebies`
  - `test_pos_context_lists_freebies_and_balances`: an inactive or unticked product is left out; balances are right.
  - `test_pos_page_renders_freebie_data`: the json_script ids are present.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement the context and the template/JS.
- [ ] **Step 4:** Run `sales`. Expected: PASS. Then browser check with headless Chrome on a rendered page at 390px and 1366px:
  1. pick a customer with 60 points
  2. claim a 50-point freebie
  3. confirm the second claim is disabled
  4. switch to walk-in and confirm the freebie is removed
  5. check for no sideways scroll and no console errors
- [ ] **Step 5:** Commit `feat(points): claim freebies at the till`.

### Task 5: Refunds take back and give back points

**Files:**
- Modify: `customers/points.py` (`refund_points`)
- Modify: `sales/views.refund_sale` (calls it inside the transaction, after the RefundItems are saved)
- Modify: `templates/sales/refund_confirm.html` (freebie lines show "Freebie · N pts each")
- Test: `sales/test_points_refunds.py`

**Interfaces:**
- Consumes: Task 1 kinds and `add_entry`; `Sale.points_rate`; `SaleItem.points_used`, `SaleItem.earns_points`; `RefundItem.quantity` and `discount`.
- Produces: `refund_points(sale, refund, user) -> tuple[int, int]`, returning `(taken_back, given_back)` with `taken_back ≤ 0`.
  - **Give back:** `Σ (item.points_used // item.quantity) × refunded qty` over this refund's freebie items, as one CLAIM_BACK entry.
  - **Take back:**
    - Only when `sale.points_rate` is set and the sale has a customer.
    - remaining = Σ over earning items of `unit_price × (quantity − all refunded qty) − (discount − all refunded discount)`.
    - target = `points_for(remaining, rate)`.
    - net so far = Σ of this sale's EARNED and EARN_BACK entries.
    - Write `target − net` as EARN_BACK when it is negative.
  - Points move even if the store has since turned points off. A sale with no customer moves nothing.
  - The success message gains " N points taken back." and/or " N freebie points returned." when nonzero.

- [ ] **Step 1: Write failing tests.**
  - `test_full_refund_takes_back_all`: earned 3 → EARN_BACK −3, balance 0.
  - `test_partial_refunds_take_back_by_floor`: the ₱250 / ₱50 / ₱60 case from Review Focus → 0, then −1.
  - `test_refund_after_rate_change_uses_sale_rate`.
  - `test_refund_after_unticking_uses_snapshot`: the product's `earns_points` is turned off after the sale; refunding another line takes back by the snapshot.
  - `test_freebie_refund_returns_points`: 2 claimed at 50, refund 1 → CLAIM_BACK +50.
  - `test_balance_can_go_negative`: earned 5, spent 5, refund everything → −5.
  - `test_no_customer_sale_moves_nothing`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `sales customers`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(points): refunds take back earned points and return freebie points`.

### Task 6: Customer points page, adjustments, receipt and labels

**Files:**
- Modify: `customers/views_points.py` (`customer_points`, `adjust_points`), `customers/urls.py`
- Modify: `customers/views.customer_list` (annotate balance) and `templates/customers/customer_list.html` (Points column, and a link to each customer's points page)
- Create: `templates/customers/customer_points.html`
- Modify: `sales/views.receipt` and `templates/sales/receipt.html`
- Modify: the Sales History and pending sales templates (freebie lines labelled "Freebie")
- Test: `customers/test_points_pages.py`

**Interfaces:**
- Consumes: Task 1 (`balance`, `balances`, `add_entry`, kinds).
- Produces:
  - URLs:
    - `customers:customer_points` (`<int:pk>/points/`, `pos_login_required`)
    - `customers:adjust_points` (`<int:pk>/points/adjust/`, POST; managers only, others get 403 or a redirect with an error)
  - The receipt context gains `points: {'earned', 'used', 'balance'}`, or None when the sale has no customer or no entries.

Rules and copy:
- **Points column:** shown when `points_enabled` is on or any PointsEntry exists in the store. A negative balance is shown in red.
- **Points page:**
  - Shows the balance, then the history: date/time, the kind label, the OR number, the points (signed), a running balance, who did it, and the reason.
  - 50 entries per page, newest first. The running balance is computed for the page from the balance and the newer entries.
  - The OR number links to `sales:receipt` when the sale still exists in the main database and receipts are on; otherwise it is plain text.
- **Adjust form**, managers only: `points` and `reason`.
  - `Points: enter a whole number other than 0, from -100000 to 100000.`
  - `Reason: say why the points are being adjusted.` (blank; max 200)
  - Lock the customer row, then write an ADJUSTMENT entry.
  - Success: `Adjusted {name}'s points by {signed}. New balance: {balance}.`
- **Receipt lines:** "Points earned N", "Points used N", "Points balance N". Omit zero rows. The balance always shows when the block shows.

- [ ] **Step 1: Write failing tests.**
  - `test_points_page_history_and_running_balance`
  - `test_points_page_other_store_404`
  - `test_adjust_manager_only`
  - `test_adjust_validation_messages`: `0`, `100001`, `abc`, blank reason
  - `test_adjust_writes_entry`
  - `test_customer_list_points_column_hidden_when_unused`
  - `test_receipt_shows_points_block`
  - `test_receipt_without_customer_has_no_block`
  - `test_history_labels_freebie_line`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `customers sales accounts`. `accounts.test_security` PAGES gains `/customers/<pk>/points/`, following how other pk pages are listed there; skip it if that list holds no pk pages. Expected: PASS. Browser check of the points page and the receipt at 390px.
- [ ] **Step 5:** Commit `feat(points): customer points page, manager adjustments, points on the receipt`.

---

**Finish:**
- Run the full suite with `manage.py test --parallel auto`, which takes about 20 minutes. Expected: OK.
- Run `makemigrations --check`. Expected: "No changes detected".
