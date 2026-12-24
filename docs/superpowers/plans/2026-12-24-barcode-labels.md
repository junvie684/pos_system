# Barcode Labels Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Print 40 × 30 mm barcode labels (name, barcode, digits, price) from Inventory or a received delivery, making a store-only EAN-13 for products that have no barcode.

**Architecture:** A pure-Python barcode encoder (`products/barcodes.py`) turns a code into bar modules and SVG; `products/store_codes.py` makes `2…` EAN-13 codes; one Labels page (`products/views_labels.py`) takes products from Inventory ticks or a delivery, saves the counts, makes missing codes and opens a standalone print page with one `@page` per label.

**Tech Stack:** Django 6.0.10, SQLite (dev) / PostgreSQL (prod), plain JS, no new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-24-barcode-labels-design.md`

## Global Constraints

- Label: **40 × 30 mm**, layout A: name top (max 2 lines, clipped), barcode middle, digits bottom-left, price bottom-right large. Black on white.
- Print page CSS: `@page { size: 40mm 30mm; margin: 0 }`, one label per page, opens the print window by itself.
- Bar module **0.25 mm**; at most **152 modules** wide including quiet zones (38 mm); quiet zones: EAN-13 11 left / 7 right, UPC-A 9 / 9, Code 128 10 / 10. `shape-rendering: crispEdges`.
- Symbology: valid 13-digit → EAN-13; valid 12-digit → UPC-A; anything else → Code 128; a code over 152 modules or with a character outside ASCII 32–126 cannot print.
- Store code: `2` + 11 digits + EAN-13 check digit; first one `2000000000015`; next = highest existing `2xxxxxxxxxxxx` across **all** stores + 1; never equal to a ProductUnit barcode of this store; made only for products printed with a count above 0.
- Factory barcode: valid EAN-13 not starting `2`, `02` or `04`; valid UPC-A not starting `2` or `4`; valid EAN-8 not starting `2`. Everything else is a store code.
- Counts: whole numbers **0 to 1000** each; total **1 to 1000**. Never clamped silently.
- Copy, verbatim: button and page title **Print labels**; "No barcode, one will be made"; "Can't print this barcode"; "Print at most 1000 labels at a time."; "Set at least one label to print."; "Labels: enter a whole number from 0 to 1000."; printer note: "First time? In the print window choose the label printer, set Margins to None and Scale to 100%. If the label size isn't 40 × 30 mm, set it in the printer's settings in Windows."
- Access: the Labels and print pages need `can_access_products` **or** `can_access_receiving`.
- Never reveal other stores' data; `Product.objects` (store-scoped) for anything the user picked. Codes are checked against `Product.all_objects` because `Product.barcode` is unique across stores.
- `{# #}` comments single-line; `timezone.localdate()` for dates; commit trailer `Co-Authored-By: <your model name> <noreply@anthropic.com>`.

## Review Focus

1. **Two prints making codes at once** (two registers, or two stores): no duplicate code, no error page; the loser takes the next free code. → Task 2 `test_retries_after_a_clash`.
2. **A product id from another store** in the Labels GET or POST: ignored, never given a code, never printed. → Task 3 `test_other_store_ids_are_ignored`.
3. **A product whose code can't print** with a count typed in: listed as "Can't print this barcode", never in the print job. → Task 3 `test_unprintable_code_is_skipped`.
4. **Names with HTML characters and long prices** (`<b>Tuna</b> & Co`, ₱12,345.00): escaped, clipped to 2 lines, price fits. → Task 3 `test_print_page_escapes_and_formats`.
5. **Big deliveries**: 25 cases × 24 shows 600, total over 1000 shows the cap message and prints nothing until lowered. → Task 3 `test_delivery_over_cap_is_not_clamped`.

---

### Task 1: Barcode encoder

**Files:**
- Create: `pos_system/products/barcodes.py`
- Test: `pos_system/products/test_barcodes.py`

**Interfaces:**
- Produces:
  - `MODULE_MM = Decimal('0.25')`, `MAX_MODULES = 152`
  - `ean_check_digit(body: str) -> str` (body of 7, 11 or 12 digits; standard GS1 mod-10)
  - `is_valid_ean13(code) -> bool`, `is_valid_upca(code) -> bool`, `is_valid_ean8(code) -> bool`
  - `is_factory_code(code: str | None) -> bool`
  - `code128_values(code: str) -> list[int]` (start, data, code-switch and check values; no stop)
  - `Bars` = `namedtuple('Bars', 'symbology modules')`; `symbology` in `'ean13' | 'upca' | 'code128'`, `modules` a `'0'/'1'` string including quiet zones
  - `encode(code: str | None) -> Bars | None` (None: blank, bad character, or wider than `MAX_MODULES`)
  - `bars_svg(bars: Bars, height_mm=12) -> SafeString`: `<svg>` `width` = modules × 0.25 mm, one `<path>` of merged black runs, `shape-rendering="crispEdges"`, `preserveAspectRatio="none"`

Code 128 rule: all digits and even length → start C, pairs; all digits, odd length ≥ 3 → start B, first digit, Code C (99), then pairs; otherwise start B for every character. Stop pattern is 13 modules; each other symbol 11.

- [ ] **Step 1: Write the failing tests**

```python
from django.test import SimpleTestCase
from products.barcodes import (MAX_MODULES, bars_svg, code128_values, ean_check_digit, encode,
                               is_factory_code, is_valid_ean8, is_valid_ean13, is_valid_upca)

TUNA_EAN = ('101' '0110111' '0100111' '0001101' '0001101' '0110011' '0000101'
            '01010' '1010000' '1011100' '1011100' '1100110' '1100110' '1001110' '101')

class CheckDigitTests(SimpleTestCase):
    def test_known_check_digits(self):
        self.assertEqual(ean_check_digit('480001664411'), '5')
        self.assertEqual(ean_check_digit('200000000001'), '5')
        self.assertEqual(ean_check_digit('03600029145'), '2')   # UPC-A 036000291452
        self.assertEqual(ean_check_digit('9638507'), '4')       # EAN-8 96385074

    def test_validity(self):
        self.assertTrue(is_valid_ean13('4800016644115'))
        self.assertFalse(is_valid_ean13('4800016644110'))
        self.assertTrue(is_valid_upca('036000291452'))
        self.assertTrue(is_valid_ean8('96385074'))
        self.assertFalse(is_valid_ean13('48000166441a5'))

class FactoryCodeTests(SimpleTestCase):
    def test_factory_and_store_codes(self):
        self.assertTrue(is_factory_code('4800016644115'))
        self.assertTrue(is_factory_code('036000291452'))
        self.assertTrue(is_factory_code('96385074'))
        # Valid codes in in-store ranges (2…, 02…, UPC 2… and 4…) are store codes too.
        for code in (None, '', '2000000000015', '0200000000004', '10', 'SKU-1', '4800016644110',
                     '212345678909', '412345678903'):
            self.assertFalse(is_factory_code(code), code)

class EncodeTests(SimpleTestCase):
    def test_ean13_modules(self):
        bars = encode('4800016644115')
        self.assertEqual(bars.symbology, 'ean13')
        self.assertEqual(bars.modules, '0' * 11 + TUNA_EAN + '0' * 7)
        self.assertEqual(len(bars.modules), 113)

    def test_upca(self):
        bars = encode('036000291452')
        self.assertEqual(bars.symbology, 'upca')
        self.assertEqual(len(bars.modules), 113)
        self.assertEqual(bars.modules[9:-9], encode('0036000291452').modules[11:-7])

    def test_code128_values(self):
        self.assertEqual(code128_values('PJJ123C'), [104, 48, 42, 42, 17, 18, 19, 35, 55])
        self.assertEqual(code128_values('1234'), [105, 12, 34, 82])
        self.assertEqual(code128_values('12345'), [104, 17, 99, 23, 45, 53])
        self.assertEqual(code128_values('1'), [104, 17, 18])
        self.assertEqual(code128_values('10'), [105, 10, 12])

    def test_code128_width_and_limits(self):
        self.assertEqual(len(encode('PJJ123C').modules), 11 * 9 + 13 + 20)
        self.assertEqual(encode('4800016644110').symbology, 'code128')   # bad check digit
        self.assertLessEqual(len(encode('4800016644110').modules), MAX_MODULES)
        self.assertIsNotNone(encode('SKU-0012'))
        self.assertIsNone(encode('SKU-00123'))                 # 154 modules
        self.assertIsNone(encode('12345678901234567890'))      # 165 modules
        self.assertIsNone(encode('café'))
        self.assertIsNone(encode(''))
        self.assertIsNone(encode(None))

    def test_svg(self):
        svg = bars_svg(encode('4800016644115'))
        self.assertIn('width="28.25mm"', svg)
        self.assertIn('crispEdges', svg)
        self.assertEqual(svg.count('<path'), 1)
```

- [ ] **Step 2: Run them to see them fail**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_barcodes`
Expected: ImportError (`products.barcodes` does not exist).

- [ ] **Step 3: Implement `products/barcodes.py`** to the Interfaces above (EAN-13 L/G/R tables and first-digit parity; UPC-A = EAN-13 of `'0' + code` with 9/9 quiet zones; the standard 107-entry Code 128 pattern table). Strip surrounding whitespace before encoding.

- [ ] **Step 4: Run the tests**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_barcodes`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add pos_system/products/barcodes.py pos_system/products/test_barcodes.py
git commit -m "feat(products): barcode encoder for labels (EAN-13, UPC-A, Code 128)"
```

---

### Task 2: Store-only codes

**Files:**
- Create: `pos_system/products/store_codes.py`
- Test: `pos_system/products/test_store_codes.py`

**Interfaces:**
- Consumes: `ean_check_digit` (Task 1).
- Produces:
  - `next_store_code() -> str`: highest `Product.all_objects` barcode matching `^2[0-9]{12}$` (fixed length, so the text max is the number max), body + 1, with check digit; `'2000000000015'` when none. Skips codes equal to a `ProductUnit` barcode of the current store.
  - `assign_store_codes(products) -> int`: for each product whose barcode is blank (None or only spaces), sets `next_store_code()` with `Product.all_objects.filter(pk=…).update(barcode=…)` inside a savepoint; on `IntegrityError` retries with a fresh code, up to 5 times per product, then raises. Also sets `product.barcode` on the passed object. Returns how many were made. Caller holds the transaction.

- [ ] **Step 1: Write the failing tests** (`TestCase`, `databases = {'default', 'archive'}`, `make_tenant`/`make_product` from `tenants.test_utils`, inside `tenant_context(tenant.id)` where store-scoped managers are used):
  - `test_first_code` → `next_store_code() == '2000000000015'`.
  - `test_follows_highest_in_any_store`: another store's product has `2000000000015` → `'2000000000022'`.
  - `test_ignores_other_shapes`: products with `'29'`, `'4800016644115'`, `'20000000000150'` → still `'2000000000015'`.
  - `test_skips_unit_barcodes`: a `ProductUnit` of this store has `'2000000000015'` → `'2000000000022'`.
  - `test_assigns_only_blank`: products with `None`, `'  '`, `'10'` → returns 2; the `'10'` one unchanged; the two get `'2000000000015'` and `'2000000000022'` in list order.
  - `test_retries_after_a_clash`: patch `products.store_codes.next_store_code` with `side_effect=['4800016644115', '2000000000015']` where `4800016644115` already belongs to another product → the product ends with `'2000000000015'`, no exception.

- [ ] **Step 2: Run them to see them fail**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_store_codes`
Expected: ImportError.

- [ ] **Step 3: Implement `products/store_codes.py`** to the Interfaces.

- [ ] **Step 4: Run the tests**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_store_codes`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add pos_system/products/store_codes.py pos_system/products/test_store_codes.py
git commit -m "feat(products): store-only 2xxx barcodes for products without one"
```

---

### Task 3: Labels page and print page

**Files:**
- Create: `pos_system/products/views_labels.py`, `pos_system/templates/products/labels.html`, `pos_system/templates/products/labels_print.html`, `pos_system/templates/products/_label.html`
- Modify: `pos_system/products/urls.py` (add `labels/` → `labels`, `labels/print/` → `labels_print`)
- Test: `pos_system/products/test_labels.py`

**Interfaces:**
- Consumes: `encode`, `bars_svg`, `is_factory_code` (Task 1); `assign_store_codes` (Task 2); `Delivery`, `DeliveryLine` (`receiving.models`; `line.base_quantity` = quantity × unit_factor).
- Produces:
  - URL `products:labels`: GET `?ids=3,5,9` (Inventory, counts start at 1) or `?delivery=<pk>` (counts: summed `base_quantity` of the delivery's lines with quantity > 0 per product, **0** when `is_factory_code(product.barcode)`). The delivery must be this store's, status `received`, not voided; otherwise message "That purchase order has no received stock to label." and redirect to `receiving:delivery_list`. Unknown or other stores' ids are dropped. No products → the page says "No products picked." with a link back to Inventory.
  - POST to the same URL: fields `ids` (comma list, as shown) and `count-<pk>`. Errors re-render with typed values and the Global Constraints copy. Success: inside one `transaction.atomic()`, `assign_store_codes` for rows with count > 0, store `request.session['label_job'] = [[pk, count], …]` (printable rows with count > 0, page order), redirect to `products:labels_print`.
  - URL `products:labels_print`: GET renders `labels_print.html` from the session job with current product data (deleted rows dropped); no job → redirect to `products:product_list`. Standalone document (does not extend `base.html`), one `<symbol>` of bars per product reused by `<use>` on each label, `@page` per Global Constraints, `window.print()` on load, and removes the Inventory pick (`sessionStorage` key `safepos-label-pick-<user pk>`, see Task 4).
  - `_label.html`: one label (layout A) given `product`, `svg`; price as `₱{{ product.price|floatformat:"2g" }}`.
  - Access decorator in `views_labels.py`: `can_access_products` or `can_access_receiving`, else the same refusal `feature_required` gives.

Labels page rows: name, barcode or "No barcode, one will be made" or "Can't print this barcode" (count box disabled, never in the job), price, count box (`type=number min=0 max=1000`), a live total, the life-size preview of the first printable product (`_label.html` in mm units) and the printer note.

- [ ] **Step 1: Write the failing tests** (`TestCase`, `databases = {'default', 'archive'}`; manager via `make_user(..., role='manager')`, `pos_login`; deliveries via `receiving.tests.helpers.make_supplier/make_delivery`, unit lines by setting `unit_factor=24` on the line):
  - `test_inventory_pick_starts_at_one`: GET `?ids=` two products → both counts 1 in the form.
  - `test_delivery_counts`: delivery with tuna (`4800016644115`, 2 cases × 24 on one line), rice (no barcode, 3 + 2 on two lines), bread (`'10'`, 6) → tuna 0, rice 5, bread 6.
  - `test_delivery_must_be_received`: ordered and voided deliveries → redirect with the message.
  - `test_other_store_ids_are_ignored`: other store's product id in GET and as `count-<pk>` in POST → not listed, barcode stays None, not in `label_job`.
  - `test_post_makes_codes_only_for_counted`: two products without barcode, counts 2 and 0 → first gets `2000000000015`, second stays None; job `[[pk1, 2]]`; redirect to print.
  - `test_counts_validated`: `-1`, `1001`, `abc` → "Labels: enter a whole number from 0 to 1000."; all 0 → "Set at least one label to print."; 600 + 401 → "Print at most 1000 labels at a time."; nothing saved, no codes made.
  - `test_delivery_over_cap_is_not_clamped`: 25 lines' worth (one line, quantity 25, unit_factor 24) of a no-barcode product → page shows 600 for it; with a second product at 401 the POST shows the cap message.
  - `test_unprintable_code_is_skipped`: product barcode `'SKU-00123'` → "Can't print this barcode"; posted count 3 ignored; with nothing else counted → "Set at least one label to print."
  - `test_print_page`: after a POST of 2 + 1 → print page has 3 labels (`class="label"`), `@page`, `size: 40mm 30mm`, `window.print()`.
  - `test_print_page_escapes_and_formats`: name `<b>Tuna</b> & Co`, price `12345.00` → `&lt;b&gt;` present, `<b>Tuna` absent, `₱12,345.00` present.
  - `test_print_without_job_redirects`.
  - `test_access`: cashier with neither flag → refused; user with only `can_access_receiving` → allowed.

- [ ] **Step 2: Run them to see them fail**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_labels`
Expected: NoReverseMatch / failures.

- [ ] **Step 3: Implement** the views, URLs and templates to the Interfaces. The label in `_label.html`: 40 × 30 mm box, 1.5 mm padding, name ~3 mm type with a 2-line clamp, bars 12 mm high centred, bottom row digits ~2.5 mm monospace left and price ~5 mm bold right. The Labels page extends `base.html` and uses the existing page styles.

- [ ] **Step 4: Run the tests**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_labels products.test_barcodes products.test_store_codes`
Expected: OK.

- [ ] **Step 5: Check in a browser** (headless Chrome screenshot of a rendered page is fine): Labels page at 390 and 1366 px; print page saved to PDF with `--print-to-pdf` shows one 40 × 30 mm page per label, layout A, bars sharp.

- [ ] **Step 6: Commit**

```bash
git add pos_system/products/views_labels.py pos_system/products/urls.py pos_system/products/test_labels.py pos_system/templates/products/labels.html pos_system/templates/products/labels_print.html pos_system/templates/products/_label.html
git commit -m "feat(products): Print labels page and 40x30 mm print page"
```

---

### Task 4: Entry points: Inventory ticks and the delivery button

**Files:**
- Modify: `pos_system/templates/products/product_list.html` (table head, server rows, `rowHtml()` for rows the script adds, empty-row colspan, a selection bar and its script)
- Modify: `pos_system/templates/receiving/delivery_detail.html` (`po-actions`)
- Test: `pos_system/products/test_labels_entry.py`

**Interfaces:**
- Consumes: `products:labels` (Task 3), the `sessionStorage` key `safepos-label-pick-<user pk>` (a JSON list of product ids; the print page removes it).

Inventory (active list only; the inactive list gets no checkboxes): a first column with a checkbox per row (`aria-label="Pick {{ name }} for labels"`) and a select-all in the head for the rows shown. Ticks are read from and written to the storage key, so they survive paging, searching, the stock chips and rows the script re-renders. When any are ticked, a bar shows "N selected", a **Print labels** link to `products:labels?ids=…` and a **Clear** button. Delivery page: **Print labels** (`btn btn-ghost btn-sm`, `bi-upc-scan` icon) to `products:labels?delivery=<pk>` when `delivery.status == 'received'` and not voided.

- [ ] **Step 1: Write the failing tests**
  - `test_inventory_has_pick_boxes`: active list contains `Pick Soap for labels` and the selection bar markup; `?show_inactive=1` does not.
  - `test_delivery_button_only_when_received`: received → link to `/products/labels/?delivery=<pk>`; ordered and voided → absent.

- [ ] **Step 2: Run them to see them fail**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products.test_labels_entry`
Expected: failures.

- [ ] **Step 3: Implement** the markup and script.

- [ ] **Step 4: Run the tests and the Inventory and receiving suites**

Run: `cd pos_system && ../.venv/Scripts/python.exe manage.py test products receiving --parallel auto`
Expected: OK.

- [ ] **Step 5: Check in a browser** at 390 and 1366 px: tick on page 1, page to 2, tick, the bar says 2 selected, Print labels opens the Labels page with both; adding a product through the modal gives its row a checkbox.

- [ ] **Step 6: Commit**

```bash
git add pos_system/templates/products/product_list.html pos_system/templates/receiving/delivery_detail.html pos_system/products/test_labels_entry.py
git commit -m "feat(products): pick products for labels on Inventory; Print labels on deliveries"
```
