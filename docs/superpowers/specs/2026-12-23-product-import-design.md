# Bulk Product Import — Design

Date: 2026-12-23
Status: approved flow (mockup accepted); details for review

## Why

The owner is moving an existing product list of about 500 items into SafePOS+.
Typing them one by one on **Add Product** takes days and invites typos. The list
already lives in an Excel sheet. A bulk import turns that sheet into products in
one sitting, and it doesn't let a bad row slip in without notice.

## Goals

- A **Products › Import products** page:
  1. Download an Excel template with the columns set up and two example rows.
  2. Upload the filled sheet (.xlsx or .csv).
  3. See a **preview** in which every row is marked **Ready**, **Skipped** (already
     in the system) or **Fix** (with the reason). Nothing is saved yet.
  4. Press **Import N products** to save every Ready row.
  5. See a done message with the count and the number of new categories.
- The rows that need fixing can be downloaded as a sheet with a **Problem** column.
  The owner fixes only those rows and uploads them again.
- Every product made by the import follows the same rules as one made on
  **Add Product**: same validation, same opening stock and batch behaviour.

## Non-goals

- **Updating existing products** (prices, stock). This feature is for products
  that are not yet in the system. A row that matches an existing product is skipped,
  never changed.
- Photos.
- More than one pack per product. A second or third pack is added on the product
  page afterwards.
- Importing customers, suppliers or anything else.
- Exporting products. A separate feature, if wanted later.

## Anti-goals (would make this a failure even if it works)

- Overwriting or duplicating a product that already exists.
- Half an import saved after an error, leaving the owner unsure which rows went in.
- A product that the import accepts but Add Product would have refused (or the reverse).
- A product or category created in another store.

## The template

The template is an Excel file (`products-template.xlsx`) with one sheet, `Products`:

- Row 1 holds the column headings, bold.
- Rows 2–3 are the two example rows shown in the mockup ("Lucky Me Pancit Canton 60g",
  "Tide Powder 70g"). The owner deletes or overwrites them. The examples carry a pack
  on the first row, so the pack columns are visible in use.

| Column | Required | Meaning / rule |
|---|---|---|
| Name | yes | Product name, up to 200 characters. Leading and trailing spaces are trimmed. |
| Category | no | Matched to an existing category of this store by name, ignoring capitals. A name not found becomes a **new category**. Blank means no category. |
| Price | yes | Selling price, ₱0.00 or more, two decimals. |
| Cost | no | Cost per base unit, ₱0.00 or more. |
| Stock | no | Opening stock in base units, a whole number of 0 or more. Blank means 0. |
| Unit | no | Base unit name, e.g. piece, sachet, bottle. Blank means `piece`. |
| Barcode | no | Unique across the product and pack barcodes. |
| Reorder level | no | Whole number of 0 or more. |
| Reorder quantity | no | Whole number of 1 or more. |
| Track expiry | no | `yes` / `no` (also `y`/`n`, `true`/`false`, `1`/`0`, any capitals). Blank means no. This maps to the product's **Track batches** switch. |
| Expiry date | no | Expiry of the opening stock, for a tracked product with stock. Accepts an Excel date cell or text in `YYYY-MM-DD`, `MM/DD/YYYY` or `M/D/YYYY`. It is optional, as on Add Product. |
| Batch no. | no | Batch number of the opening stock, up to 60 characters. Same rule as on Add Product. |
| Pack name | no | One larger selling unit, e.g. `case`, `box`, `sack`. |
| Pack size | with a pack | How many base units the pack holds, a whole number from 2 to 10000. |
| Pack price | with a pack | Selling price of the pack, ₱0.00 or more. |
| Pack barcode | no | The pack's own barcode, unique like any barcode. |

Pack rules: the pack is used only when **Pack name** is filled. If Pack name is
filled, Pack size and Pack price are required. If Pack name is blank, any value in
Pack size, Pack price or Pack barcode marks the row **Fix**, with the reason "Pack
name is empty". The pack must pass the same checks as the product's Units page
(`ProductUnitForm`): its name differs from the base unit, the size is 2–10000, and
the price is not negative.

Headings are matched ignoring capitals, extra spaces and a trailing `*`. Columns may
come in any order. Unknown columns are ignored. A missing **Name** or **Price**
column stops the check with the message "The file needs a Name column and a Price
column."

Empty rows, where every cell is blank, are ignored and not counted.

## Upload limits

- File types: `.xlsx` (read with `openpyxl`, first sheet) or `.csv` (UTF-8,
  with or without BOM; comma separated). Old `.xls` is refused with: "Save the file
  as .xlsx (Excel Workbook) or .csv and upload it again."
- Size at most 5 MB, and at most 2,000 product rows. Over either limit, nothing is
  checked and the owner sees: "Up to 2,000 products and 5 MB per file. Split the
  sheet and upload each part."
- A file that can't be read (corrupt, password-protected, not really Excel) shows:
  "This file couldn't be read. Open it in Excel, save it as .xlsx, and try again."
- Formulas: the cell's last saved value is used (`data_only=True`).

## Row statuses

Each row gets exactly one status. The checks run in this order:

0. **Skipped** comes first: the name (ignoring capitals and outer spaces) or the
   product barcode already belongs to a product of this store, active or inactive.
   A matching row is Skipped even if its other cells have problems, because it will
   never be imported, so there is nothing to fix. The reason is
   `"Coke Mismo 295ml" is already a product` or `barcode … is already used by …`
   (the wording of `barcode_in_use`). Re-uploading a sheet that was already imported
   therefore shows those rows as Skipped, not Fix.
1. **Fix**: any field fails validation. The reason quotes the column, e.g.
   "Price is empty", "Stock must be a whole number", "Expiry date isn't a date",
   "Pack size must be from 2 to 10000". Several problems on one row are joined
   with "; ".
2. **Fix**: the barcode (or pack barcode) is the same as another row's barcode in
   this file. Both rows are marked Fix: "barcode 4800888141125 is on row 9 too".
   The same applies to two rows with the same name, ignoring capitals: "the same
   name is on row 9 too".
3. **Fix**: only the **pack** barcode is already used, whether by a product or a
   pack in this store. The product itself is new, so the owner must get it back to
   fix: "Pack barcode … is already used by …".
4. **Fix**: a barcode (product or pack) is used by **another store's** product.
   `Product.barcode` is unique across the whole database, while `barcode_in_use` and
   Django's form unique check only look in the current store (the default manager
   is store-scoped). The importer checks product barcodes against
   `Product.all_objects` too, and pack barcodes against the same table. The message
   does not name the other store: "barcode … is already in use; leave it blank or
   use another". Without this check, one such row would make the whole import fail.
5. **Ready**: everything else.

Skipped rows are not errors; they are listed so the owner can see they were noticed.

Further Fix reasons added during the build:
- An Excel error value in any cell (`#N/A`, `#REF!`, `#VALUE!`, `#DIV/0!`, `#NAME?`,
  `#NUM!`, `#NULL!`, `#SPILL!`, `#CALC!`, `#GETTING_DATA`): "<Column> has an Excel error (#N/A)".
- A Barcode or Pack barcode that Excel shortened to scientific notation (`4.80777E+12`):
  "<Column> was shortened by Excel (…); format the column as Text and type it again".
- Expiry date or Batch no. filled while Track expiry isn't yes: "Expiry date needs Track
  expiry set to yes" / "Batch no. needs Track expiry set to yes". Without this, the typed
  data would be dropped without notice.
- Price below ₱0.00 is now refused by `ProductForm` itself, so Add Product and Edit refuse
  it too.
- Only another store's **product** barcode makes a row Fix (that is the only barcode with a
  database-wide unique constraint); another store's pack barcode is fine.

Row numbers are the sheet's own row numbers. The heading is row 1, so the first
product is row 2.

**One source of rules.** Validation reuses `ProductForm` and `ProductUnitForm`,
fed with the row's values. The import therefore can't drift from Add Product.
Each form's error text is translated to the column name for the preview. Note that
the global uniqueness of barcodes (`Product.barcode` is unique across all stores)
is enforced here the same way Add Product enforces it.

## The preview

- **Summary line:** "N ready · N already in the system (skipped) · N need fixing ·
  N new categories will be made".
- **Rows:** a list with the row number, name, price, stock and status. Problem rows
  (Fix, then Skipped) come first, then the Ready rows. On a phone it reads as list
  rows, with no sideways scrolling at 390px.
- **Buttons:**
  - **Import N products**: shown only when N ≥ 1.
  - **Download rows to fix**: shown only when some rows need fixing. It gives an
    .xlsx with the same columns plus a **Problem** column, holding only the Fix
    rows, with their values as typed.
  - **Upload another file**: back to step 2.

The preview is for showing only. Pressing Import **checks the file again from
scratch** before saving: another person may have added a product in between. Rows
that are no longer Ready are not saved, and the done message counts them ("2 rows
were skipped because they were added meanwhile").

Between the preview and Import, the uploaded file is kept server-side and linked
to the user's session by a random token. It is kept in a private folder, not under
MEDIA, and deleted after 24 hours, **not** at import time. The done message keeps a
**Download rows to fix** button whenever the import left Fix rows behind, so an
owner who imports first can still get those rows. *(Builder's choice of the
exact store: a temp file, or the session if size allows; it must not be served
publicly.)*

## Saving

- All Ready rows are saved inside **one transaction**. If any save fails, nothing
  is saved and the owner sees "Nothing was imported: <reason>. Your file wasn't
  changed; try again."
- New categories are created first, one per distinct name, using the spelling of
  the first row that names it.
- Each product is saved the same way Add Product saves it (`_save_product` in
  `products/views.py`, or its logic moved to a shared function): stock is set,
  and a tracked product with stock gets an **opening** batch with the row's
  expiry date and batch number.
- A pack becomes one `ProductUnit` with `for_receiving` off, which is the Units
  page default.
- Done message: "486 products imported, 14 new categories."

## Two imports at once

Import holds a per-store PostgreSQL advisory lock (`pg_advisory_xact_lock`) around the
re-check and the save, so a resent or double-clicked Import waits, then finds every row
Skipped and adds nothing. The lock is separate from the store row, so checkout is never
blocked by an import. SQLite (local development) already lets one writer at a time.

A confirm or fix-rows link whose token no longer matches the session (an old preview tab)
goes back to the import page with the "upload expired" message instead of an error page.

## Who can use it

- Anyone with the **Products** access switch (`@feature_required('can_access_products')`),
  the same people who can use Add Product. *(My call.)*
- Everything is scoped to the current store: matching, creation, categories.

## Where it lives

- An **Import products** button on the Products list page, next to Add Product.
- URLs, under `/products/import/`:
  - `GET /products/import/`: step 1 page, with the upload form.
  - `GET /products/import/template.xlsx`: the template.
  - `POST /products/import/check/`: upload and preview.
  - `POST /products/import/confirm/`: import.
  - `GET /products/import/fix-rows.xlsx?token=…`: the rows to fix.
- New dependency: `openpyxl`, added to `requirements.txt`. Deploy needs
  `pip install -r requirements.txt`.

## Known issue found while designing (not fixed by this feature)

Add Product (and Edit) crashes with a server error when the barcode is already used
by a product in **another** store. The reason is that `Product.barcode` is globally
unique, but the checks only look in the current store. The importer works around it
as described above. Fixing Add Product itself, or making barcodes unique per store,
is a separate follow-up.

## Left to the builder

Module layout (a `products/importer.py` for parsing and checking is the natural
place), template styling in the existing products look, the server-side storage
choice above, and the test layout.

## Calls I made

- New products only; matches by name or barcode are skipped, never updated.
- One optional pack per product (Pack name, Pack size, Pack price, Pack barcode).
- Opening-stock expiry is optional, as on Add Product (not required).
- Products access is enough to import.
- File limits: 2,000 rows, 5 MB, .xlsx or .csv.
- Ready rows are imported even when other rows need fixing; the Fix rows come back
  as a downloadable sheet.
- Import re-checks the file; the preview is never trusted as-is.
- Skipped (already in the system) is decided before Fix.
- A taken pack barcode, or a barcode used in another store, is Fix (never Skipped,
  never a crash).
- The uploaded file is kept for 24 hours, so the rows to fix can still be
  downloaded after importing.
