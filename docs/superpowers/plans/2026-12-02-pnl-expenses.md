# P&L Profit Rows and Indirect Expenses Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Managers record store expenses under Records › Expenses, and the dashboard P&L gains Cost of goods, Gross profit, Indirect expenses (by category), Net profit, Margin and ROI, with a note when products without a cost make profit look too high.

**Architecture:** A new `expenses` app holds the store-scoped `Expense` model, its form, its list/add/edit/delete views and a `totals_by_month` helper. A new `reports/cogs.py` works out cost of goods per month by the Products tab's cost rules (saved line cost → today's product cost → missing), including archived sales and restocked refunds. `reports/pnl.build_pnl` merges both into new rows; `templates/sales/pnl.html` shows them plus the missing-cost note.

**Tech Stack:** Django 6, SQLite dev / PostgreSQL prod, two databases (default + archive), server-rendered templates with small inline JS.

**Spec:** `docs/superpowers/specs/2026-12-02-pnl-expenses-design.md`

## Global Constraints

- Run tests from `pos_system/`: `DATABASE_URL= ARCHIVE_DATABASE_URL= ../.venv/Scripts/python.exe manage.py test <labels> --noinput`.
- Store-scoped models subclass `tenants.base_model.TenantModel`. Use `.objects` inside a store and `.all_objects` only for cross-store code (platform, tests).
- Expenses: managers and admins only, using `accounts.decorators.manager_or_admin_required` (staff or superuser). Cashiers never see the tab.
- Amount: more than ₱0, at most ₱99,999,999.99, 2 decimals. Date: not later than `timezone.localdate()`. Name: required, up to 120 characters. Note: optional, up to 500 characters.
- Categories, as `(code, label)` in this order:
  - `rent` Rent
  - `electricity` Electricity
  - `water` Water
  - `internet` Internet & phone
  - `salaries` Salaries & wages
  - `delivery` Delivery & shipping
  - `supplies` Supplies
  - `repairs` Repairs & maintenance
  - `permits` Permits & taxes
  - `other` Other
- Expenses live in the main database only and are never archived.
- Money display uses the P&L's `fmt` (`−₱1,234.56`). Every other figure uses `floatformat:"2g"` with ₱.
- The user's unrelated uncommitted changes stay uncommitted. Stage only this plan's hunks; never `git stash`, `reset` or `checkout`. Files that already hold other uncommitted work: check `git status` before each commit, and stage own hunks only in them.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Category lines vs total.** An expense whose category code isn't in the list (e.g. an old code) still counts in "Indirect expenses", and its line is labelled "Other". Category lines must always sum to the total. *(Test in Task 4.)*
2. **Mixed units in one sale.** A product sold as a case and as loose pieces is costed per line. Saved cost uses `quantity × unit_cost`; the today's-cost fallback uses `base_quantity × Product.cost`. *(Test in Task 3.)*
3. **Refund of a sale from an earlier month.** The cost comes back in the refund's month, not the sale's month. *(Test in Task 3.)*
4. **Expense dated today at 23:59 store time vs UTC.** Month bucketing uses the expense's `date` field, a plain date, so there is no timezone shift. *(Test in Task 1: an expense on the last day of a month lands in that month.)*
5. **The Expenses list under another store's session.** It returns only that store's rows. Editing another store's expense id returns 404. *(Test in Task 2.)*

---

### Task 1: Expense model, form and monthly totals

**Files:**
- Create: `expenses/__init__.py`, `expenses/apps.py`, `expenses/models.py`, `expenses/forms.py`, `expenses/totals.py`, `expenses/migrations/0001_initial.py` (via makemigrations), `expenses/tests.py`
- Modify: `pos_system/settings.py` (add `'expenses'` to INSTALLED_APPS after `'customers'`)
- Modify: `tenants/admin_views.py` `delete_store`: add `Expense.all_objects.filter(tenant_id=tenant.id).delete()` before `tenant.delete()`.

**Interfaces:**
- Produces:
  - `expenses.models.CATEGORIES: list[tuple[str, str]]` (Global Constraints order) and `CATEGORY_LABELS: dict`.
  - `expenses.models.Expense(TenantModel)` with fields:
    - `date` (DateField, db_index);
    - `category` (CharField 20, choices=CATEGORIES);
    - `name` (CharField 120);
    - `amount` (DecimalField 10,2);
    - `note` (CharField 500, blank);
    - `created_by` and `updated_by` (FK User, null, SET_NULL, related_names `expenses_added` and `expenses_changed`);
    - `created_at` (auto_now_add) and `updated_at` (auto_now).
    - Meta ordering is `['-date', '-pk']`.
  - `expenses.forms.ExpenseForm(ModelForm)`: fields `date, category, name, amount, note`. `clean_amount` and `clean_date` enforce the Global Constraints with the messages "Enter an amount more than ₱0.", "Enter an amount up to ₱99,999,999.99." and "The date can't be in the future."
  - `expenses.totals.totals_by_month(first: date, last: date) -> dict[date, dict[str, Decimal]]`: maps the first day of each month to {category code: summed amount}, for the current store's expenses with `first <= date <= last`.

- [ ] **Step 1: Write the failing tests** in `expenses/tests.py`, class `ExpenseModelTests` (make stores and users with `tenants.test_utils`; run code inside `tenants.middleware.tenant_context(store.id)`):
  - `test_form_rules`:
    - `ExpenseForm` with amount `'0'`, `'-5'` or `'100000000'` is invalid on `amount`;
    - tomorrow's date is invalid on `date`;
    - a blank name or blank category is invalid;
    - `{'date': today, 'category': 'rent', 'name': 'Rent', 'amount': '15000', 'note': ''}` is valid, and `cleaned_data['amount'] == Decimal('15000.00')`.
  - `test_totals_by_month_groups_by_date_month_and_store`:
    - in store A, add rent ₱15,000 on Nov 30, power ₱2,500.50 on Nov 3, rent ₱15,000 on Dec 1;
    - in store B, add rent ₱9,999 on Nov 10;
    - inside store A, `totals_by_month(date(2026,11,1), date(2026,12,31))` must equal `{date(2026,11,1): {'rent': Decimal('15000.00'), 'electricity': Decimal('2500.50')}, date(2026,12,1): {'rent': Decimal('15000.00')}}`.
  - `test_deleting_a_store_deletes_its_expenses`: a platform admin POSTs to `/platform/store/<id>/delete/`; `Expense.all_objects.filter(tenant_id=store.id).count() == 0`. Class `databases = {'default', 'archive'}` if the view touches the archive.

- [ ] **Step 2: Run them** with `manage.py test expenses`. Expected: an import error (no `expenses` app).

- [ ] **Step 3: Implement** the app, the model, the form, `totals_by_month` (one `.values('date__year', 'date__month', 'category').annotate(Sum('amount'))` query, or TruncMonth on `date`) and the `delete_store` line. Then run `makemigrations expenses`.

- [ ] **Step 4: Run** `manage.py test expenses tenants`. Expected: OK.

- [ ] **Step 5: Commit** `feat: expenses model and monthly totals`, staging only this task's files. `tenants/admin_views.py` holds other uncommitted work, so stage only the `delete_store` and import hunks.

### Task 2: Records › Expenses screen

**Files:**
- Create: `expenses/views.py`, `expenses/urls.py`, `templates/expenses/expense_list.html`
- Modify:
  - `pos_system/urls.py`: add `path('expenses/', include('expenses.urls'))`;
  - `templates/partials/records_tabs.html`: an Expenses tab after Categories, shown when `user.is_staff or user.is_superuser`, icon `bi-receipt`, active on `url_name == 'expense_list'`;
  - `templates/base.html`: make the Records nav item active when `request.resolver_match.app_name == 'expenses'` too.
- Test: `expenses/test_views.py`

**Interfaces:**
- Consumes: `Expense`, `ExpenseForm`, `CATEGORIES` from Task 1.
- Produces: URL names, all under `@manager_or_admin_required`:
  - `expenses:expense_list` (GET `/expenses/`);
  - `expenses:add_expense` (POST `/expenses/add/`);
  - `expenses:edit_expense` (POST `/expenses/<pk>/edit/`);
  - `expenses:delete_expense` (POST `/expenses/<pk>/delete/`).
  - Add, edit and delete are `require_POST` and answer JSON: `{'success': True, 'expense': {...}}` or `{'success': False, 'errors': form.errors.get_json_data()}`. Delete answers `{'success': True}`.
  - Add sets `created_by` and `updated_by`; edit sets `updated_by`.
  - Edit and delete use `get_object_or_404(Expense, pk=pk)` (store-scoped `.objects`), so another store's id is a 404.

- [ ] **Step 1: Write the failing tests** in `expenses/test_views.py`:
  - `test_cashier_is_refused`: a cashier GET of `/expenses/` redirects, and a POST to `/expenses/add/` creates nothing.
  - `test_manager_adds_edits_and_deletes`:
    - an add with amount `'15000'` gives JSON success, and the saved amount is `Decimal('15000.00')` with `created_by` set to the manager;
    - an edit by an admin user changes the name and sets `updated_by` to the admin;
    - a delete removes the row.
  - `test_add_refuses_bad_input`: amount `'0'` and a future date each return `success: False` with errors on that field.
  - `test_list_defaults_to_this_month_and_filters`:
    - create expenses this month (₱100 rent "Shop rent", ₱50 supplies "Bags =SUM(A1)") and one last month;
    - a GET with no params lists the two from this month, with `total == Decimal('150.00')` and `count == 2` in the context;
    - `?category=supplies` lists one;
    - `?q=shop` lists one;
    - `?start=<first of last month>&end=<last of last month>` lists only last month's;
    - the page shows `Bags =SUM(A1)` HTML-escaped as plain text.
  - `test_other_store_is_invisible`:
    - store B's expense isn't in store A's list;
    - store A's manager gets 404 editing or deleting store B's expense id;
    - store B's expense is unchanged.
  - `test_records_tab_shows_for_managers_only`: the Records customers page contains `href="/expenses/"` for a manager and not for a cashier.

- [ ] **Step 2: Run** `manage.py test expenses.test_views`. Expected: failures (no URLs).

- [ ] **Step 3: Implement the views and URLs.**
  - **List context:** `expenses` (a page of 25), `page_obj`, `categories`, `start`, `end`, `category`, `q`, `count`, `total`.
  - **Defaults:** `start` defaults to the first of this month and `end` to today. A bad date string falls back to the default.
  - **Quick picks:** links for This month, Last month and This year, which set `start` and `end`.

- [ ] **Step 4: Build the template** `templates/expenses/expense_list.html`, extending `base.html` and including `partials/records_tabs.html`. Use the `rx-*` classes as `customer_list.html` does:
  - **Toolbar:** search, the date range with the three quick picks, a category select, and "N expenses · ₱total".
  - **Table columns:** Date (`M j, Y`), Category label, Name (with the note under it in `rx-sub`, plus "Added by X" when set), Amount (`num`, `₱|floatformat:"2g"`), and Actions (edit and delete `rx-icon` buttons).
  - **Empty row:** "No expenses in this period."
  - **"Add expense" button:** opens a modal with Date (default today, `max` today), Category, Name, Amount (`type=number step=0.01 min=0.01`, and on blur it formats to 2 decimals like the product price box), and Note.
  - **Edit:** reuses the same modal, filled from the row's `data-*` attributes.
  - **Delete:** a confirm modal: "Delete this expense?" with name and amount.
  - **After a successful add, edit or delete:** reload the page. Errors show under their fields.
  - **Check:** the template passes the impeccable design hook.

- [ ] **Step 5: Run** `manage.py test expenses customers products`. Expected: OK.

- [ ] **Step 6: Commit** `feat: Records expenses tab`, staging own hunks only in `templates/base.html` if it holds other changes.

### Task 3: Cost of goods by month

**Files:**
- Create: `reports/cogs.py`, `reports/test_cogs.py`

**Interfaces:**
- Consumes: `reports.ledger.sales_made`, `refunds_given`, `archived_sales_made`, `archived_refunds_given`, `archived_refunds_not_in_main`; `reports.pnl._not_in_main`; `products.models.Product`; `sales.money.line_net`.
- Produces: `reports.cogs.costs_by_month(first: date, last: date) -> tuple[dict[date, dict], bool]`.
  - The dict maps the first of each month to `{'cogs': Decimal, 'missing_units': int, 'missing_sales': Decimal}`. Missing months mean all zeros.
  - The bool is `archive_unavailable`.
- Rules (spec "Cost of goods: the rule"):
  - **Sale lines** come from `sales_made(first, last)` (same statuses as P&L Sales), bucketed by `sale__created_at` month. Per line:
    - with `unit_cost` saved: `quantity × unit_cost`;
    - otherwise, with today's `Product.cost` set: `base_quantity × cost`;
    - otherwise: add `base_quantity` to `missing_units` and its `line_net()` to `missing_sales`.
  - **Restocked refund items** from `refunds_given(first, last)`, bucketed by `refund__refunded_at` month, subtract:
    - `quantity × sale_item.unit_cost` when that is saved;
    - otherwise `base_quantity × Product.cost` for `sale_item.product_id`;
    - otherwise nothing.
    - Not-restocked items subtract nothing.
  - **Archive:** archived sale lines (via `_not_in_main(archived_sales_made(...), sales_made(...))`) follow the same per-line rules. Archived restocked refund items come from `archived_refunds_not_in_main(...)`.
    - Their cost is the matching `ArchivedSaleItem` of the same `refund.sale` and `product_id` (first match): `unit_cost / unit_factor × base_quantity`.
    - If there is no saved cost, fall back to today's cost × `base_quantity`, else nothing.
    - On `DatabaseError`, log it and return `archive_unavailable=True` with main figures only.
  - Aggregate in the database grouped by (month, product_id, whether a cost was saved), as `products/figures._Tally` does. Never loop per sale line in Python.

- [ ] **Step 1: Write the failing tests** in `reports/test_cogs.py` (`databases = {'default', 'archive'}`). Use `make_product`, `make_sale` and `make_refund`; set the sale lines' `unit_cost` and `created_at` with `.update()`.
  - `test_saved_cost_then_todays_cost_then_missing`:
    - this month: product A sold 2 with saved `unit_cost` 30 → 60;
    - product B sold 3, no saved cost, today's cost 10 → 30;
    - product C sold 4 at ₱50, no cost anywhere;
    - result: `cogs == Decimal('90.00')`, `missing_units == 4`, `missing_sales == Decimal('200.00')`.
  - `test_case_and_pieces_cost_by_their_own_quantities`:
    - one product with a case unit (factor 12);
    - a case line with saved `unit_cost` 240 and quantity 1 → 240;
    - a loose line with no saved cost, base_quantity 5, today's cost 20 → 100;
    - result: `cogs == 340`.
  - `test_restocked_refund_returns_cost_in_refund_month`:
    - a sale in October (saved cost 30 × 2) refunded 1 unit in November, restocked;
    - result: October `cogs == 60`, November `cogs == -30`.
    - The same with `restocked=False`: November has no entry, or `cogs == 0`.
  - `test_archived_sales_count`:
    - create an `ArchivedSale` with an `ArchivedSaleItem` (`unit_cost` 25, quantity 2, unit_factor 1, base_quantity 2), modelled on `reports/test_discount_report.py:109`;
    - result: its month's `cogs` includes 50.
  - `test_matches_products_tab_gross_profit`:
    - every product has a saved cost, no refunds, one month;
    - `net sales − cogs` equals `products.figures.figures(first, last).gross_profit` for the same dates.

- [ ] **Step 2: Run** `manage.py test reports.test_cogs`. Expected: ImportError.

- [ ] **Step 3: Implement `costs_by_month`.**

- [ ] **Step 4: Run** `manage.py test reports.test_cogs products`. Expected: OK.

- [ ] **Step 5: Commit** `feat: cost of goods by month for the P&L`.

### Task 4: P&L rows, note and export

**Files:**
- Modify:
  - `reports/pnl.py`: update the module docstring; `build_pnl` gains rows and a `missing_cost` summary;
  - `templates/sales/pnl.html`: the missing-cost note, a quiet marker on the Cost of goods cells of affected months, and the bottom note text.
- Test: `reports/test_pnl_profit.py`

**Interfaces:**
- Consumes: `costs_by_month` (Task 3), `totals_by_month` and `CATEGORY_LABELS` (Task 1).
- Produces: the `build_pnl(today, months)` return value gains:
  - `'missing_cost': {'units': int, 'sales': Decimal, 'months': [column labels]} or None`;
  - `rows` in this order, with keys:
    - `sales` (unchanged), `units`, `txns`, `refunds`, `refund_cost`, `net`, `discounts` (unchanged);
    - `cogs` "Cost of goods" (money, shown negative);
    - `gross` "Gross profit" (strong) = net − cogs;
    - `expenses` "Indirect expenses" (money, shown negative). Its children are keyed `expenses-<code>`, labelled from `CATEGORY_LABELS` (unknown codes are labelled "Other"), only for categories with any amount in the period, biggest total first;
    - `net_profit` "Net profit" (strong) = gross − expenses;
    - `margin` "Margin" (pct) = net_profit × 100 ÷ net sales, or None when net sales ≤ 0;
    - `roi` "ROI" (pct) = net_profit × 100 ÷ (cogs + expenses), or None when that is 0;
    - `avg`, `units_per`, `refund_rate` (unchanged).
  - Each row carries `'missing': [bool per column]`. It is True only on `cogs` cells whose month has `missing_units > 0`.
  - `archive_unavailable` is OR-ed with Task 3's flag.

- [ ] **Step 1: Write the failing tests** in `reports/test_pnl_profit.py` (`databases = {'default', 'archive'}`). Freeze `today` by calling `build_pnl(date(...), 3)` directly inside `tenant_context`. Rows are looked up by key.
  - `test_profit_rows_for_a_month`, for this month:
    - sales of ₱1,000 (cost 600 saved);
    - a restocked refund of ₱100 whose cost was 60;
    - expenses: rent 200, power 50.
    - Expected current-month values:
      - net 900;
      - cogs −540 (as displayed sign: the row value is −540);
      - gross 360;
      - expenses −250, with children `rent` −200 then `electricity` −50;
      - net_profit 110;
      - margin ≈ 12.22;
      - roi = 110 × 100 ÷ 790 ≈ 13.92.
  - `test_order_of_rows`: the row keys equal `['sales','units','txns','refunds','refund_cost','net','discounts','cogs','gross','expenses','net_profit','margin','roi','avg','units_per','refund_rate']`.
  - `test_empty_month_margin_and_roi`:
    - a month with an expense but no sales: margin None, roi = −100.0;
    - a month with nothing: both None.
  - `test_unknown_category_counts_as_other`: an `Expense` saved with `category='old_code'` via `.update()` appears under "Other", and the children sum to the row.
  - `test_missing_cost_note`:
    - with a no-cost product sold, the result has `missing_cost` with units and sales, and the `cogs` row has `missing` True in that month only;
    - the dashboard P&L page shows "Profit is overstated" and links to the products list URL;
    - with every product costed, `missing_cost` is None and the text is absent.
  - `test_csv_has_new_rows`: `GET /pnl/?format=csv` contains the lines "Cost of goods", "Gross profit", "Indirect expenses", "  Rent", "Net profit", "Margin" and "ROI".
  - The existing P&L tests in `reports/test_discounts.py` and `reports/test_units.py` keep passing. Update any that pinned the old row list, and say so in the commit.

- [ ] **Step 2: Run** `manage.py test reports.test_pnl_profit`. Expected: failures.

- [ ] **Step 3: Implement the rows** in `build_pnl`, using `month_starts` for the same months. Totals come from the summed cells (the existing `fn(total)` pattern), so Margin and ROI totals are worked out from the summed totals, not averaged.

- [ ] **Step 4: Update the template.**
  - **The note:** when `missing_cost` is set, show above the table: "Missing cost for {units} units (₱{sales} of sales) in {months joined}. Profit is overstated. [Add product costs]". The link goes to `{% url 'products:product_list' %}`; that page has no filter for products without a cost, so it's a plain link.
  - **The marker:** on marked cells, a `pl-miss` class with a small "*" and `title="Some sales this month have no product cost"`.
  - **The bottom note:** replace the sentence about no costs with "Cost of goods uses each sale's cost when it was made, else the product's cost today. Refunded items put back on the shelf take their cost back. Indirect expenses come from Records › Expenses."

- [ ] **Step 5: Run** `manage.py test reports sales`. Expected: OK.

- [ ] **Step 6: Commit** `feat: P&L profit rows, expenses and missing-cost note`.

### Final

- [ ] Run the full suite: `manage.py test accounts archive customers expenses price_checker products receiving reports sales stock tenants --noinput`. Expected: OK.
- [ ] Apply the migrations to the dev DB: `manage.py migrate`.
