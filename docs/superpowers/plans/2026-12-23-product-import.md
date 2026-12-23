# Bulk Product Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Products › Import products: download a template, upload an .xlsx/.csv of new products, see a Ready / Skipped / Fix preview, and import the Ready rows in one transaction with the same rules as Add Product.

**Architecture:** Four small modules in `products/`: `import_file.py` (read a sheet into rows; write the template and the fix sheet), `import_check.py` (give every row a status by feeding it to `ProductForm`/`ProductUnitForm` plus import-only checks), `import_save.py` (create categories, products, opening batches and packs atomically), and `import_store.py` (keep the uploaded file privately for 24 hours behind a session token). `views_import.py` wires them to four pages. The Add Product save logic moves to `products/saving.py` so both paths share it.

**Tech Stack:** Django 6.0, openpyxl 3.1.5 (new), SQLite locally / PostgreSQL in production, server-rendered templates.

**Spec:** `docs/superpowers/specs/2026-12-23-product-import-design.md`

## Global Constraints

- Run from `C:\Webserver\POS\pos_system` with the venv `C:\Webserver\POS\.venv` (call `.venv/Scripts/python.exe` directly; sourcing `activate` in Git Bash breaks PATH). Tests: `python manage.py test <labels>`; full suite `python manage.py test --parallel auto`.
- Every model is a `TenantModel`: read through `objects` (current store), never another store's rows — except the import-only cross-store barcode check, which reads `Product.all_objects` / `ProductUnit.all_objects` and never shows the other store's name.
- Access: every import view uses `@feature_required('can_access_products')`.
- Limits (verbatim): `.xlsx` or `.csv`; at most 5 MB and 2,000 product rows; empty rows ignored and not counted.
- Messages (verbatim):
  - `.xls`: `Save the file as .xlsx (Excel Workbook) or .csv and upload it again.`
  - over a limit: `Up to 2,000 products and 5 MB per file. Split the sheet and upload each part.`
  - unreadable: `This file couldn't be read. Open it in Excel, save it as .xlsx, and try again.`
  - missing column: `The file needs a Name column and a Price column.`
  - save failure: `Nothing was imported: <reason>. Your file wasn't changed; try again.`
  - done: `<N> products imported, <M> new categories.` (plus ` <K> rows were skipped because they were added meanwhile.` when K > 0)
  - skipped by name: `"<name>" is already a product`; by barcode: the `barcode_in_use` wording `That barcode is already used by <owner>.`
  - in-file duplicates: `barcode <code> is on row <n> too`, `the same name is on row <n> too`
  - other store's barcode: `barcode <code> is already in use; leave it blank or use another`
  - pack fields without a pack name: `Pack name is empty`
  - a required value missing: `<Column> is empty`; any other form error: `<Column>: <form message>`; several joined with `; `.
- Columns, in template order, with the key used in code: Name `name`, Category `category`, Price `price`, Cost `cost`, Stock `stock`, Unit `unit`, Barcode `barcode`, Reorder level `reorder_level`, Reorder quantity `reorder_quantity`, Track expiry `track_expiry`, Expiry date `expiry_date`, Batch no. `batch_number`, Pack name `pack_name`, Pack size `pack_size`, Pack price `pack_price`, Pack barcode `pack_barcode`.
- Row numbers are sheet row numbers (heading = row 1).
- `{# #}` template comments single-line. Pages fit 390px wide with no sideways scroll (list rows, not a wide table).
- Commit trailer: `Co-Authored-By: <your model name> <noreply@anthropic.com>`.

## Review Focus

1. A 13-digit barcode typed as a number in Excel reads back as its digits (`4807770270017`), never `4.80777E+12` or `4807770270017.0`; whole-number floats like `120.0` for Stock read as `120` (Task 1 test `test_numeric_cells_read_as_text_digits`).
2. Re-uploading a sheet that was already imported marks every row Skipped and shows no Import button (Task 2 test `test_reupload_is_all_skipped`; Task 4 test `test_preview_without_ready_rows_has_no_import_button`).
3. A failure while saving row 300 of 500 leaves zero products and zero new categories, and shows the save-failure message (Task 3 test `test_failure_mid_import_saves_nothing`).
4. A token from another session or another store cannot open or import someone else's file (Task 4 test `test_token_belongs_to_the_session`).
5. Two rows naming the same new category with different capitals ("noodles", "Noodles") make one category, spelled as the first row wrote it (Task 3 test `test_category_spelling_from_first_row`).

---

### Task 1: Read sheets; write the template

**Files:**
- Modify: `requirements.txt` (add `openpyxl==3.1.5` in alphabetical position; install it into the venv with `pip install openpyxl==3.1.5`)
- Create: `products/import_file.py`, `products/tests_import/__init__.py`, `products/tests_import/test_file.py`

**Interfaces:**
- Produces (in `products/import_file.py`):
  - `COLUMNS: list[tuple[str, str]]` — `(key, heading)` pairs in the order listed in Global Constraints.
  - `MAX_ROWS = 2000`, `MAX_BYTES = 5 * 1024 * 1024`.
  - `class ImportFileError(Exception)` — its `str()` is one of the verbatim file messages.
  - `@dataclass class SheetRow: number: int; values: dict[str, str]` — every key of `COLUMNS` present; values are stripped text (`''` when blank). Excel date cells become `YYYY-MM-DD`. Integers and whole-number floats become their digits; other floats use `repr`-style shortest text (`14.5`).
  - `read_sheet(upload) -> list[SheetRow]` — `upload` is a Django `UploadedFile` or any object with `.name`, `.size`, `.read()`/`.seek()`. Picks the reader by extension (`.xlsx`, `.csv`; `.xls` → its message; anything else → the unreadable message). xlsx: first sheet, `openpyxl.load_workbook(..., read_only=True, data_only=True)`. csv: UTF-8 with or without BOM. Headings matched ignoring case, extra inner spaces and a trailing `*`; unknown columns ignored; columns in any order. Raises `ImportFileError` per the verbatim messages (size check before reading; row-count check after dropping empty rows).
  - `template_xlsx() -> bytes` — sheet `Products`, bold headings in row 1, the two example rows from the spec (row 2 includes a pack: `case`, `72`, `1250.00`), Barcode and Pack barcode columns formatted as text (`number_format = '@'`), sensible column widths.
  - `rows_xlsx(rows: list[tuple[int, dict[str, str], str]]) -> bytes` — a sheet with the same headings plus `Problem` last; one line per `(number, values, problem)` with the values as read. Used for "Download rows to fix".

- [ ] **Step 1: Write the failing tests** in `products/tests_import/test_file.py` (build workbooks in memory with openpyxl and wrap them in `SimpleUploadedFile`):
  - `test_template_round_trips`: `read_sheet(SimpleUploadedFile('t.xlsx', template_xlsx()))` returns 2 rows numbered 2 and 3; row 2 `name == 'Lucky Me Pancit Canton 60g'`, `pack_name == 'case'`; headings of the template equal the `COLUMNS` headings.
  - `test_headings_any_order_and_case`: headings `PRICE*`, ` name `, `Unknown`, `track  expiry` → values land in `price`, `name`, `track_expiry`; `Unknown` ignored.
  - `test_missing_name_or_price_column`: raises `ImportFileError` with `The file needs a Name column and a Price column.`
  - `test_numeric_cells_read_as_text_digits`: cells `4807770270017` (int), `120.0` (float), `14.5` → `'4807770270017'`, `'120'`, `'14.5'`.
  - `test_date_cell_becomes_iso`: a `datetime(2027, 6, 30)` cell → `'2027-06-30'`.
  - `test_empty_rows_ignored`: blank rows between products don't appear and don't count; numbers keep the sheet row numbers (e.g. 2 and 5).
  - `test_csv_with_bom`: `'\ufeffName,Price\nSoap,50\n'` encoded UTF-8 → one row.
  - `test_xls_refused`, `test_garbage_xlsx_refused` (bytes `b'not a zip'` named `.xlsx`), `test_too_big` (`size` over 5 MB, using a stub object), `test_too_many_rows` (2,001 product rows) → the verbatim messages.
  - `test_rows_xlsx_has_problem_column`: output re-read with openpyxl has the 16 headings + `Problem` and the given values.

- [ ] **Step 2: Run them to verify they fail**
  Run: `python manage.py test products.tests_import.test_file` → import error.

- [ ] **Step 3: Implement `products/import_file.py`** per the Interfaces block; add `openpyxl==3.1.5` to `requirements.txt` and install it.

- [ ] **Step 4: Run tests to verify they pass**
  Run: `python manage.py test products.tests_import.test_file` → OK.

- [ ] **Step 5: Commit** — `git commit -m "feat(products): read product sheets and write the import template"`

---

### Task 2: Check rows

**Files:**
- Create: `products/import_check.py`, `products/tests_import/test_check.py`
- Modify: `products/forms.py` `ProductUnitForm.clean_name` — run the same-name clash query only when `self.product.pk` is set (a product not saved yet has no units; Django refuses to filter by an unsaved instance). Behaviour for saved products is unchanged.

**Interfaces:**
- Consumes: Task 1 `SheetRow`, `COLUMNS`; `products.forms.ProductForm`, `ProductUnitForm`; `products.units.barcode_in_use(tenant_id, code, *, exclude_product_id=None, exclude_unit_id=None)`.
- Produces (in `products/import_check.py`):
  - `@dataclass class CheckedRow: number: int; values: dict[str, str]; status: str  # 'ready' | 'skipped' | 'fix'; reasons: list[str]; category_name: str  # '' or the stripped Category text; product_data: dict; pack_data: dict | None` — `product_data` / `pack_data` are the form `data` dicts that passed validation (Task 3 re-feeds them to the forms to save). `problem` property = `'; '.join(reasons)`.
  - `@dataclass class CheckResult: rows: list[CheckedRow]; new_categories: list[str]` with properties `ready`, `skipped`, `fix` (lists) — `new_categories` holds the first-seen spelling of each Category name (case-insensitive) not already a category of the store, counted only from Ready rows.
  - `check_rows(rows: list[SheetRow], tenant_id) -> CheckResult` — must be called inside the store's tenant context (as views are).
- Rules, in order (the spec's "Row statuses" section is binding):
  0. Skipped: name (case-insensitive, stripped) matches a product of this store (`Product.objects`, active or not), or the product barcode is in use in this store (`barcode_in_use`). Skipped wins over everything below.
  1. Fix: form validation. Build `ProductForm(data=...)` with `name, price, cost, stock (blank → '0'), base_unit (unit), barcode, reorder_level, reorder_quantity, track_batches ('on' when yes), opening_expiry (expiry_date), opening_batch_number (batch_number), category ''` — the category is resolved at save time, never validated through the form. `track_expiry` accepts yes/no/y/n/true/false/1/0 (any case); anything else → `Track expiry: use yes or no`. Pack: when `pack_name` is filled, build `ProductUnitForm(data={'name','factor','price','barcode','for_receiving': ''}, product=<unsaved Product(base_unit=<unit or 'piece'>)>)`; when it is blank but any other pack cell is filled → `Pack name is empty`. Error text: required → `<Column> is empty`; else `<Column>: <message>` (map form fields back to the column headings; pack fields map to the Pack columns).
  2. Fix: in-file duplicates (only among rows not Skipped): same product barcode or pack barcode as another row (product and pack barcodes share one namespace), or same name case-insensitively → both rows get `barcode <code> is on row <n> too` / `the same name is on row <n> too` naming the other row.
  3. Fix: pack barcode already used in this store → the `barcode_in_use` wording prefixed `Pack barcode: `.
  4. Fix: product or pack barcode equal to another store's **product** barcode (`Product.all_objects` with a different `tenant_id`; `ProductUnit.barcode` has no database-wide uniqueness, so other stores' packs are not checked) → `barcode <code> is already in use; leave it blank or use another`.
  5. Ready otherwise.

- [ ] **Step 1: Write the failing tests** in `products/tests_import/test_check.py` (store-a with an existing product "Coke Mismo 295ml" barcode `4801981118502`, a category "Noodles"; store-b with a product barcode `999000111`; build `SheetRow`s directly; run inside `tenant_context(store_a.id)`):
  - `test_good_row_is_ready_and_new_category_listed`: category `Snacks` → ready; `new_categories == ['Snacks']`; `noodles` (lowercase) is not new.
  - `test_existing_name_skipped_even_with_bad_price`: name ` coke mismo 295ML `, price `''` → skipped, reason `"coke mismo 295ML" is already a product`, no Fix reasons.
  - `test_existing_barcode_skipped`: new name, barcode `4801981118502` → skipped, reason starts `That barcode is already used by`.
  - `test_reupload_is_all_skipped`: every row names an existing product → `ready == []`.
  - `test_required_and_type_errors`: price `''` → `Price is empty`; stock `'1.5'` → reason starts `Stock: `; two problems on one row joined with `; `.
  - `test_track_expiry_words`: `YES`, `n`, `1` accepted; `maybe` → `Track expiry: use yes or no`.
  - `test_tracked_without_expiry_is_ready`: track yes, stock 10, no expiry → ready.
  - `test_pack_rules`: pack name `case` + size `24` + price `400` → ready with `pack_data`; size `1` → reason starts `Pack size: `; pack name blank + size `24` → `Pack name is empty`; pack name equal to the unit → reason starts `Pack name: `.
  - `test_in_file_duplicate_barcode_and_name`: rows 9 and 22 share a barcode → row 22 reason `barcode 4800888141125 is on row 9 too` and row 9 `… is on row 22 too`; same for a name.
  - `test_pack_barcode_taken_is_fix_not_skipped`: new product whose pack barcode is the existing Coke barcode → fix, reason starts `Pack barcode: `.
  - `test_other_store_barcode_is_fix_without_naming_it`: barcode `999000111` → fix, reason `barcode 999000111 is already in use; leave it blank or use another`, and `'Store-B'` not in it.

- [ ] **Step 2: Run them to verify they fail** — `python manage.py test products.tests_import.test_check`.

- [ ] **Step 3: Implement `check_rows`** per the Interfaces block.

- [ ] **Step 4: Run tests to verify they pass** — `python manage.py test products.tests_import products.tests products.test_units`.

- [ ] **Step 5: Commit** — `git commit -m "feat(products): check import rows with Add Product's rules"`

---

### Task 3: Save the Ready rows

**Files:**
- Create: `products/saving.py`, `products/import_save.py`, `products/tests_import/test_save.py`
- Modify: `products/views.py` (`_save_product` body moves to `saving.save_product_form`; views call it — behaviour unchanged)

**Interfaces:**
- Consumes: Task 2 `CheckResult`, `CheckedRow.product_data`, `.pack_data`, `.category_name`, `.new_categories`.
- Produces:
  - `products.saving.save_product_form(form: ProductForm) -> Product` — the exact logic of today's `_save_product` (atomic, `select_for_update` on edit, `sync_after_save` with `opening_expiry` / `opening_batch_number`).
  - `products.import_save.ImportSaveError(Exception)` — `str()` is the underlying reason.
  - `products.import_save.import_rows(result: CheckResult) -> tuple[int, int]` — `(products_created, categories_created)`. One `transaction.atomic()` around everything: create `new_categories` (first-seen spelling), then for each Ready row: `ProductForm(data=row.product_data | {'category': <pk or ''>})`, `is_valid()` must be True (if not, raise `ImportSaveError(f'row {n}: {errors}')`), `save_product_form(form)`; then the pack via `ProductUnitForm(data=row.pack_data, product=product)` saved like `views_units._save` (`for_receiving` off). Any exception (including `IntegrityError`) inside → re-raised as `ImportSaveError` after the rollback.

- [ ] **Step 1: Write the failing tests** in `products/tests_import/test_save.py` (use `check_rows` on `SheetRow`s, then `import_rows`; inside `tenant_context`):
  - `test_imports_products_categories_and_pack`: 3 ready rows (one with category `Snacks`, one with a pack `case`/24/400.00) → returns `(3, 1)`; the products exist in store-a with price/cost/stock/unit/barcode/reorder fields as given; the pack is a `ProductUnit(name='case', factor=24, price=400.00, for_receiving=False)`.
  - `test_tracked_product_gets_opening_batch`: track yes, stock 10, expiry `2027-06-30`, batch `LOT9` → one `Batch` with `source='opening'`, quantity 10, that expiry and number.
  - `test_category_spelling_from_first_row`: rows with `noodles` then `Noodles` (no such category yet) → one category named `noodles`, both products in it.
  - `test_fix_and_skipped_rows_not_saved`: only Ready rows create products.
  - `test_failure_mid_import_saves_nothing`: patch `products.import_save.save_product_form` to raise `IntegrityError` on its 2nd call → `ImportSaveError` raised; `Product` and `Category` counts unchanged.
  - Existing Add Product tests (`products.tests`, `products.test_batches`) still pass after the move.

- [ ] **Step 2: Run them to verify they fail** — `python manage.py test products.tests_import.test_save`.

- [ ] **Step 3: Implement** `saving.py` (move), `import_save.py`.

- [ ] **Step 4: Run tests to verify they pass** — `python manage.py test products batches`.

- [ ] **Step 5: Commit** — `git commit -m "feat(products): import ready rows in one transaction; share Add Product's save"`

---

### Task 4: Import pages, file keeping, and the Products button

**Files:**
- Create: `products/import_store.py`, `products/views_import.py`, `templates/products/import.html`, `templates/products/import_preview.html`, `products/tests_import/test_views.py`
- Modify: `products/urls.py`, `templates/products/product_list.html` (an **Import products** link button, `bi-upload`, left of **Add product**, in the same `{% else %}` branch), `pos_system/settings.py` (`PRODUCT_IMPORT_DIR = BASE_DIR / 'private' / 'product-imports'`), `pos_system/.gitignore` (add `private/`), `accounts/test_security.py` (`PAGES['can_access_products']` gains `'/products/import/'`)

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `import_store.save_upload(upload, tenant_id) -> str` — writes the bytes to `PRODUCT_IMPORT_DIR/<tenant_id>-<token>.<ext>` (`token = secrets.token_urlsafe(16)`), deletes files there older than 24 hours, returns the token.
  - `import_store.open_upload(token, tenant_id) -> SimpleUploadedFile | None` — None when missing, older than 24 hours, or `token` isn't `[A-Za-z0-9_-]{16,}`.
  - URL names (`products:`): `import_products` → `GET /products/import/`; `import_template` → `GET /products/import/template.xlsx`; `import_check` → `POST /products/import/check/` (field `file`); `import_confirm` → `POST /products/import/confirm/` (field `token`); `import_fix_rows` → `GET /products/import/fix-rows.xlsx?token=…`.
  - Session key `product_import = {'token', 'filename', 'ready'}` set by check; the token must equal the session's for confirm and fix-rows, otherwise 404. After confirm the session keeps the token (the file stays 24 hours) and adds `'done': {'created', 'categories', 'meanwhile', 'fix'}` for the done panel.
- Page behaviour (spec "The preview" and "Saving" sections are binding): import page shows step 1 (template link, upload form with `accept=".xlsx,.csv"`), any file error above the form, and the done panel when `done` is in the session (then cleared from it) with **Download rows to fix** when `fix > 0`. Preview shows the summary line, Fix rows then Skipped rows then Ready rows as list rows with row number, name, price, stock and status text, and the three buttons with the visibility rules. Confirm re-reads and re-checks the stored file inside the tenant context, imports, sets `meanwhile = preview_ready - now_ready` when positive, then redirects to the import page; `ImportSaveError` → `messages.error` with the save-failure message and redirect to the import page. Disable the Import button on submit.

- [ ] **Step 1: Write the failing tests** in `products/tests_import/test_views.py` (`databases = '__all__'`; manager with Products access; `override_settings(PRODUCT_IMPORT_DIR=<tempdir>)`):
  - `test_page_and_template_download`: GET page 200 contains `Download template`; template response has the xlsx content type and `attachment; filename="products-template.xlsx"`.
  - `test_check_shows_preview_and_saves_nothing`: upload 3 good + 1 bad row → 200, summary contains `3 ready` and `1 need fixing`; `Import 3 products` button present; no products created yet.
  - `test_preview_without_ready_rows_has_no_import_button`: all rows Skipped → no `Import ` button text.
  - `test_confirm_imports_and_shows_done`: confirm → redirect; page shows `3 products imported, 0 new categories.` and `Download rows to fix`.
  - `test_fix_rows_download_after_import`: GET fix-rows with the token → xlsx with the bad row and a `Problem` value.
  - `test_meanwhile_count`: after check, create one of the Ready products directly; confirm → done text includes `1 rows were skipped because they were added meanwhile.` and creates 2.
  - `test_file_errors_shown`: `.xls` upload → page contains the verbatim `.xls` message, status 200.
  - `test_token_belongs_to_the_session`: a second logged-in client (and a manager of store-b) posting the first client's token to confirm / fix-rows → 404; nothing imported.
  - `test_save_failure_message`: patch `import_rows` to raise `ImportSaveError('boom')` → message `Nothing was imported: boom. Your file wasn't changed; try again.`
  - `test_products_list_has_import_button`: product list contains `href="/products/import/"`.
  - `test_access_switch`: user without Products access → redirected away (via the `accounts/test_security.py` map).

- [ ] **Step 2: Run them to verify they fail** — `python manage.py test products.tests_import.test_views accounts.test_security`.

- [ ] **Step 3: Implement** the store, views, URLs, templates, button, setting and gitignore line.

- [ ] **Step 4: Run tests to verify they pass** — `python manage.py test products accounts receiving.tests.test_template_comments` → OK.

- [ ] **Step 5: Commit** — `git commit -m "feat(products): import products from a sheet with a preview"`

---

## After the tasks

- Full suite `python manage.py test --parallel auto` → OK; `python manage.py makemigrations --check` → `No changes detected` (no migrations in this feature).
- Deploy note: `pip install -r requirements.txt` (openpyxl); create nothing else — `private/product-imports` is made on first upload.
