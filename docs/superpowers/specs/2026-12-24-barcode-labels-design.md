# Barcode Labels — Design

## Intent

Stores need stickers to put on products: the products that never had a factory
barcode (repacked rice and sugar by the kilo, bakery goods, items with a code the
store made up), so the cashier can scan them at New Sale, and price stickers when a
store wants them. The owner prints on a **thermal label printer, 40 × 30 mm stickers,
connected to the counter PC by USB** (a normal Windows printer). Printing goes through
the browser's own print window, so no extra software is installed.

Success: open Inventory or a received delivery, press Print labels, and the right
stickers come out of the label printer, each one scannable at New Sale straight away.

## Goals

- Print 40 × 30 mm labels: product name, barcode, the barcode digits and the price.
- Start a print from **Inventory** (tick products) or from a **received delivery**.
- Products with no barcode get a store-only code automatically when their labels are
  printed, saved on the product, so scanning the sticker finds the product.

## Non-goals

- Other label sizes, A4 sticker sheets, shelf tags.
- Labels for packs and cases (`ProductUnit` barcodes): labels are for the product's own
  barcode and its base-unit price only.
- Printing without the browser's print window, Bluetooth or phone-app printers.
- A "make barcode" button on its own: codes are made only as part of printing.

## Anti-goals (a failure even if it "works")

- Barcodes that a counter scanner cannot read: blurry, squeezed or anti-aliased bars.
- A made-up code that could ever equal a code printed on factory packaging.
- Making or changing a code on a product the user did not ask labels for.
- Revealing anything about another store (barcodes are unique across all stores).

## Decided with the owner

1. **Printer:** thermal label printer, 40 × 30 mm, USB to the PC; one sticker per page.
   Brand and model not chosen yet (see the 203 dpi call below). When buying: 203 dpi,
   40 mm wide labels, USB with a Windows driver.
2. **Layout A** (mockup chosen): name on top (up to 2 lines, clipped after that), the
   barcode across the full width in the middle, the digits bottom-left and the price
   bottom-right in large type. The price is the product's price at the moment of
   printing; when a price changes the owner reprints.
3. **Store-only codes:** a product with no barcode gets an EAN-13 starting with **2**
   (the range retail reserves for in-store use) when its labels are printed, and keeps
   it. Scanning it at New Sale finds the product (it is an ordinary `Product.barcode`).
4. **From Inventory:** tick products, set how many labels each, print.
5. **From a received delivery:** a Print labels button offers every product on the
   delivery. Counts start filled in: **pieces received** (base units: 2 cases of 24 =
   48) for products **without a factory barcode**, and **0** for products with one. Every
   count can be changed before printing.

## The flow

**Inventory page** (`products:product_list`, users with `can_access_products`): each row
gets a checkbox, plus a select-all for the rows shown. When anything is ticked, a bar
shows "N selected" and a **Print labels** button, which opens the Labels page with
those products at **1 label each**. *(Builder's call)* Ticks are kept across pages,
searches and filters (the list shows 25 a page, and a store labelling its unbarcoded
goods searches for them one by one) in the browser's session storage, until printed or
cleared with a **Clear** button in the bar.

**Delivery page** (`receiving:delivery_detail`, users with `can_access_receiving`), only
for a delivery with status Received: a **Print labels** button opens the Labels page
with the delivery's products and the counts from decision 5. A product on two lines of
the same delivery appears once, with the lines' pieces added together.

**Labels page** (one page for both entry points): a list of the products (name, current
barcode or "No barcode, one will be made", price) each with a count box (0 to 1000), the
total number of labels, a life-size preview of one label, and **Print**. Print:

1. makes store codes for the products with a count above 0 and no barcode;
2. opens the print page: one 40 × 30 mm page per label, in list order, repeated by the
   count; the browser's print window opens by itself.

Products with a count of 0 are skipped and never get a code. The total is capped at
**1000 labels** per print (message if over). If the list ends up with nothing to print,
Print is refused with a message. *(Builder's call)* Counts are never clamped silently:
a delivery's pre-filled counts show the true number of pieces even when the total is
over 1000, the over-cap message shows, and Print waits until the user lowers counts
(printing a big delivery in two goes: set some to 0, print, then the rest).

## The barcode itself

- Drawn by the app as SVG (no new dependency): crisp edges
  (`shape-rendering: crispEdges`), quiet zones kept.
- *(Builder's call; the owner has not bought the printer yet)* Sized for a **203 dpi**
  printer, the usual resolution for 40 × 30 mm label printers: each bar module is
  **0.25 mm (2 printer dots)**, centred on the label, even if that leaves side margins.
  An EAN-13 with its quiet zones is then about 28 mm wide. At 300 dpi this is about 3
  dots a module, still readable. Code 128 codes that would need modules thinner than
  0.25 mm to fit count as "too long to fit" (Can't print this barcode).
- When the printer arrives: print a few labels and scan them at New Sale before
  labelling stock. Until then the print page can be saved as PDF to check the layout.
- **Symbology chosen from the code:** a 13-digit code with a valid check digit prints as
  **EAN-13**; a 12-digit code with a valid check digit as **UPC-A**; any other code
  (short codes like `1`, `10`, letters) as **Code 128**. A code Code 128 cannot hold
  (characters outside printable ASCII) or too long to fit the label readably is listed
  on the Labels page as "Can't print this barcode" and skipped.
- **"Factory barcode"** (decision 5) means a valid EAN-13 / UPC-A / EAN-8 that does not
  start with 2 (and, for UPC-A, does not start with 2 or 4: also in-store ranges).
  Everything else (no code, a 2-code, short or made-up codes) counts as a store code.

## Store-only codes

- Format: `2` + 11 digits + EAN-13 check digit.
- `Product.barcode` is unique across **all** stores, so the next code is the next one
  free across the whole table (and not used by any `ProductUnit` of this store), made in
  a transaction that retries on a clash. Which numbers other stores hold is never shown.
- Made only for products whose labels are being printed with a count above 0.

## Print page and printer setup

- CSS `@page { size: 40mm 30mm; margin: 0 }`, one label per page, black on white, no
  page headers.
- A short note on the Labels page for the first time: in the print window choose the
  label printer, Margins **None**, Scale **100%**, and the printer's paper size set to
  40 × 30 mm in Windows if it is not already.

## Copy

- Button: **Print labels**. Page title: **Print labels**.
- No barcode yet: "No barcode, one will be made".
- Over the cap: "Print at most 1000 labels at a time."
- Nothing to print: "Set at least one label to print."
- Unprintable code: "Can't print this barcode".

## Left to the builder

- URL names and the exact SVG drawing code.
- How the Labels page receives the products (GET ids, POST), as long as making codes is
  a POST and the print page is reachable only after it.
- Exact type sizes inside the label, within layout A.
