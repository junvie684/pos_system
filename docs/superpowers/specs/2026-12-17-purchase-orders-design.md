# Purchase Orders, invoice discounts and returns to supplier

Date: 2026-12-17
Status: draft, awaiting owner approval

## Why

Today a "delivery" is recorded only when goods arrive: saving it adds stock and
sets product costs, and a mistake is fixed by voiding. The store actually works
differently: **it creates a Purchase Order before the goods arrive**, the
supplier's invoice often carries **discounts for the whole order** ("less 10%,
less 5%", sometimes a fixed peso amount), and items sometimes go **back to the
supplier** (damaged, lacking, defective) to be either deducted from what the
store pays or replaced, usually with the next order. The owner wants all of
this tracked in the app, with every step logged.

Success: the store can order, receive (with real counts, prices and invoice
discounts), and handle returns entirely in the app, and anyone can later see
what was ordered, what came, what it really cost, what went back, and who did
each step.

## Goals

1. Rename Deliveries to **Purchase Orders** everywhere the user sees it.
2. A PO is created **before** goods arrive (status **Ordered**; stock and costs
   don't change), then **received** when they arrive.
3. The PO list shows **Date / time, Supplier, PO #, Total units, Total cost,
   Status**.
4. The receiving screen shows the **supplier's payment term**.
5. Receiving records what actually came: per line, **received quantity** and
   **actual price** may differ from what was ordered (fewer items, different
   price). Both the ordered and the actual figures are kept.
6. **Invoice discounts** for the whole order, entered at receiving, as an
   ordered list of "less" lines, each a **percentage or a fixed peso amount**,
   as many as the invoice has.
7. **Returns to supplier** from a received PO, by one of two methods:
   - **Deduct**: statuses **Deducting → Deducted**.
   - **Replacement**: statuses **For replacement → Replaced**; replaced items
     go back into stock.
8. **Every step is logged** (who, when, what, note) for tracking. Nothing is
   deleted.

## Non-goals

- Tracking payments to suppliers (PDC due dates, balances). A later feature;
  Deduct is designed so it could hook into it.
- Back-orders: missing items are not expected later. Receiving closes the PO.
  If the supplier sends them after all, that is a new PO.
- Per-supplier default discounts. Discounts come from each invoice.
- Per-item discounts. Discounts apply to the whole order.
- Partial receiving in several trips.

## Anti-goals (would make it a failure even if it "works")

- Stock or cost changing when a PO is only ordered.
- Product costs that ignore the invoice discount, so profit reports overstate
  cost.
- Losing the ordered figures once the actual ones are entered.
- Any record (PO, return, status change) that can be silently edited or
  deleted after the fact. Corrections are cancel/void with a reason, as today.
- Losing the existing delivery history.

## How it works

Decided with the owner unless marked *my call* (the designer's decision, open to the owner's review).

### Purchase Order lifecycle

- **Ordered**: created with supplier, lines (product, unit, quantity, expected
  unit price) and notes. The app records the creation **date and time**.
- **Received**: the goods arrived and someone confirmed what came. Stock goes
  up, product costs are set, batches are created for batch-tracked products
  (as receiving does today).
- *My call:* an **Ordered PO can be edited** (lines, quantities, expected
  prices, notes) until it is received, since nothing has touched stock or cost.
  Each edit is logged with before and after values; "ordered figures" means the
  latest ones. This avoids cancelling and re-creating (which would leave gaps
  in PO numbers) for a typo.
- **Cancelled**: an Ordered PO whose goods never came, with a reason.
- **Receive without an order** (owner decided): a one-step shortcut for goods
  that arrive without a PO made beforehand (unplanned supplier drop, spot
  buy). It creates the PO and receives it at once: ordered figures = received
  figures, and the log shows a single "created and received" event. Today's
  "New delivery" screen and the restock pre-fill can become this shortcut or
  create an Ordered PO; *builder's call* which the restock list offers
  (both is fine).
- A received PO can still be **voided** under today's rules (blocked if any of
  its units were sold or written off). *Builder's call/my call:* also blocked
  while it has any return that isn't cancelled.

### PO list

Columns: **Date / time** (when the PO was created; shown like
"Dec 17, 2026 · 2:35 PM"), **Supplier**, **PO #**, **Total units**,
**Total cost**, **Status** (Ordered / Received / Cancelled / Voided).

- Total cost: for an Ordered PO, the expected total; for a received one, the
  actual total after invoice discounts.
- *My call:* **Total units** = the sum of line quantities **as entered**
  (10 cases + 20 sacks = 30), because that is what staff count when checking a
  delivery. Received POs use received quantities.

### PO numbers (owner accepted my recommendation)

- Assigned automatically, **per store**, in sequence: PO-0001, PO-0002…
  Never reused, not editable.
- The supplier's invoice / delivery receipt number is a separate field
  (today's `receipt_number`), entered at receiving.
- Existing deliveries become received POs and are numbered in date order
  (oldest = PO-0001). Their "date / time" is when they were recorded.

### Receiving screen

- Header: supplier, PO #, when ordered, **payment term (from the supplier)**,
  **invoice / DR #**, **received on** date (today by default; not in the future,
  as today).
- Per line: product, **ordered qty**, **received qty** (pre-filled with
  ordered), **ordered price**, **actual price** (pre-filled with ordered), line
  total. Lines that differ are highlighted. Received qty may be **0** (nothing
  of that item came). *My call:* received qty can't exceed ordered; extra items
  need a new PO.
- **Invoice discounts** (below the lines): any number of "Less" lines, each
  **% or ₱**, applied **top to bottom in entry order**:
  - a % line takes that share of what's left after the lines above it
    (less 10% then less 5% on ₱35,400 → ₱30,267);
  - a ₱ line subtracts that amount (less 10% then less ₱500 on ₱35,400 →
    ₱31,360).
  - The total can't go below zero.
- **Discounts lower product costs.** The overall discount share
  (total discount ÷ subtotal) is applied to every line's actual price when
  setting product cost and batch cost, so profit reports use what was really
  paid. The undiscounted actual price is kept on the line too.
- **Replacements owed by this supplier**: if the supplier has returns in
  *For replacement*, they're listed below. Staff tick what came and how many;
  see Replacement below.
- Confirm → status Received; stock, cost and batches update in one
  transaction, as `receive_delivery` does today.

### Correcting a received PO (owner decided)

A received PO's **actual prices and invoice discounts** can be corrected
later, even after units have sold, through a logged **"Correct prices /
discount"** action (manager or admin, reason required).

- It recalculates the discounted line costs, the PO total and Amount to pay,
  each batch's `unit_cost`, and the value of the PO's returns that are still
  Deducting. *My call:* Deducted returns keep the value they were settled at.
- Product cost is updated only where this PO's line is still the one that
  set it (same rule as void today: a later delivery or a hand edit stands).
- Past sales and profit already recorded are **not** changed.
- **Quantities can't be corrected this way.** A wrong count is still fixed by
  stock adjustment, or by voiding if nothing has sold.
- The log keeps the before and after values of every changed figure.

### Returns to supplier

Started from a **received** PO. A return has: the PO, method (**Deduct** or
**Replacement**), lines (product, quantity, from that PO's lines; can't exceed
what was received minus earlier returns), a **reason** (Damaged, Lacking /
short delivery, Defective, Other) and a note.

- **Stock goes down immediately** for the returned quantity, in both methods.
  (Damaged/defective items leave the store; "lacking" corrects a count that
  was recorded as received but never came.) For batch-tracked products, units
  come out of that PO line's batch. *Builder's call* what to do if that batch no
  longer has enough units (block with a clear message is the safe default).
- **Value** of a returned line = quantity × that line's **discounted** cost.

**Deduct** (owner accepted my recommendation)

- Created as **Deducting**. The PO immediately shows
  **Amount to pay = total cost − deductions** (Deducting and Deducted both
  count).
- Marked **Deducted** by a user, with a date and an optional **reference**
  (supplier credit memo #, or the check / GCash reference where the lower
  amount was paid).
- Product costs don't change.

**Replacement**

- Created as **For replacement**.
- Replacement items usually arrive **with the next order**: while receiving
  a later PO from the same supplier, the "Replacements owed" section lets staff
  confirm what came. *My call:* they can also mark it from the return itself
  (replacement came on its own).
- Confirming puts the units **back into stock**. For batch-tracked products the
  replacement is a **new batch** with its own expiry date (entered when
  confirming). *My call:* the new batch's unit cost is the returned line's
  discounted cost. Replacement units **don't add** to the new PO's cost.
- *My call:* replacement units **belong to the return, not to the later PO**.
  Voiding that later PO doesn't touch them. A replacement batch links to the
  return line, not to `Batch.delivery_line`.
- *My call:* partial replacement is allowed: the return stays For
  replacement until every unit is replaced, then becomes **Replaced**.

**Cancelling a return** (*my call*): a return still Deducting or For
replacement can be cancelled with a reason (it was a mistake); its remaining
units go back into stock. Deducted / Replaced returns can't be cancelled.

### Tracking log

Every state change writes a log entry: what (PO created / received / cancelled
/ voided; return created / deducted / replaced, partial or full / cancelled),
who, when, note or reference, and the quantities involved. The PO detail page
shows its log, including its returns. Log entries are never edited or
deleted.

### Restock list (my call)

The restock list (`receiving/restock.py`) shows **On order** for each product:
units on Ordered POs plus units owed as replacements. The suggested quantity
subtracts them, so an item already ordered doesn't invite a second order. The
"last supplier" lookup ignores Ordered, Cancelled and Voided POs.

## Constraints (from the existing app)

- Django, multi-store: every new model is a `TenantModel`; queries are per
  store; other stores' records return 404.
- Stock-changing operations run in one transaction with product rows locked
  (`select_for_update`), like `receiving/services.py`.
- Units: lines are in a product unit (case, sack) with a frozen
  `unit_name`/`unit_factor`; stock moves in base units (qty × factor).
- Batches (`batches` app) must stay consistent: receiving creates a batch per
  line for batch-tracked products; void deletes it; returns take from it.
- Who can do what: same permissions as receiving today (`can_access_receiving`)
  for creating, receiving and returns. *My call:* cancelling a PO, voiding,
  cancelling a return and marking Deducted require manager or admin.
- Keep the existing look (Inventory module tabs, `rx-` list styles, modals).
- Existing delivery history must survive the migration intact (lines, costs,
  batches, voids), tested against a migration test like
  `receiving/tests/test_payment_term_migration.py`.

## Left to the builder

- Whether to rename the models/tables (`Delivery` → `PurchaseOrder`) or only
  the user-facing labels and URLs. Other apps reference `Delivery`/
  `DeliveryLine` (batches, products/split.py, receiving/restock.py,
  tenants/admin_views.py).
- Exact URLs, and whether old `/receiving/` URLs redirect.
- How discount rounding is spread across lines (must add up to the total to
  the centavo).
- Where returns appear in navigation (a Returns tab, or only from the PO page).
- Splitting the work into stages; suggested order: (A) PO lifecycle, rename,
  list, payment term; (B) invoice discounts; (C) returns and log.
