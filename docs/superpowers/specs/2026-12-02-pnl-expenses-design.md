# P&L profit rows and indirect expenses: design

Date: 2026-12-02
Status: agreed with the owner in conversation; the builder check is below.

## Why

Today the dashboard's P&L tab (`sales.views.pnl`, `reports/pnl.py`, `templates/sales/pnl.html`) stops at **Net sales**. The owner wants it to answer "did we make money this month?", like the seller tool they use elsewhere (screenshots: a P&L with Promo, Shipping, Cost of goods, Gross profit, Indirect expenses, Net profit, Margin, ROI rows, and an "Indirect Expenses" list where expenses are typed in by hand).

The pieces for this mostly exist already:
- product costs: `Product.cost` (optional), and each sale line's `unit_cost`, saved when the sale completed;
- discounts.

The missing piece is **store expenses** that aren't goods: rent, power, salaries and so on. The owner wants to record these by hand under Records, and have them flow into the P&L.

## Goals

1. **Expenses tab.** A new **Expenses** tab under Records lets a manager or admin add, edit and delete one-off store expenses.
2. **P&L profit rows.** The P&L tab gains:
   - Cost of goods
   - Gross profit
   - Indirect expenses, which opens to a line per category
   - Net profit
   - Margin
   - ROI
3. **No-cost warning.** Sales of products with no cost are never hidden. The P&L says plainly when profit is overstated because of them.

## Non-goals

- **No repeating expenses.** Rent is entered again each month; there are no automatic monthly expenses.
- **No product or marketplace links.** Unlike the screenshot, expenses aren't tied to products, marketplaces or advertising.
- **No import or export of expenses.** The P&L's existing CSV export does gain the new rows.
- **No per-sale shipping.** A POS has none; "Delivery / shipping" is simply an expense category.
- **No budgets, approvals or receipt attachments.**

## Anti-goals: failures even if it "works"

- **Profit that looks right but isn't.** For example, cost of goods silently leaving out products with no cost.
- **A P&L that disagrees with the Products tab without saying why.** Both use the same cost rule, so with every product costed their gross profit agrees for the same month. When costs are missing they differ on purpose:
  - the Products tab leaves uncosted sales out of its gross profit;
  - the P&L keeps them in Sales at ₱0 cost and shows the missing-cost note.
- **Cashiers seeing or changing expenses.**
- **One store seeing another store's expenses.**

## Expenses (Records › Expenses)

### Who

Only managers and admins; use the same check as `manager_or_admin_required`.
- Cashiers don't see the tab at all, and they get the usual refusal if they open its URL.
- The Records sidebar link is unchanged.

### An expense

| Field | Rule |
|---|---|
| Date | Required. Not later than today (store time). Defaults to today in the add form. |
| Category | Required, one of the fixed list below. |
| Name | Required, up to 120 characters, e.g. "November rent". |
| Amount | Required. More than ₱0 and at most ₱99,999,999.99, with 2 decimals. Typing "15000" shows "15000.00" when you leave the box, as the product price box does. |
| Note | Optional, up to 500 characters. |
| Added by, last changed by, timestamps | Recorded automatically. Shown in the list as a small "added by / changed by" line, or in the edit dialog. |

### Categories

A fixed list, in this order. Store the codes; show the labels.
- Rent
- Electricity
- Water
- Internet & phone
- Salaries & wages
- Delivery & shipping
- Supplies
- Repairs & maintenance
- Permits & taxes
- Other

### Storage

The model is a store-scoped `TenantModel`, like everything else, so it is fail-closed outside a store. It lives in the main database only. It is **not** archived, because the P&L needs every month it shows and the rows are small.

### Screen

It follows the other Records tabs (`partials/records_tabs.html`, `rx-*` styles). A new tab, **Expenses**, sits after Categories and is shown only to managers and admins. The screen has:
- **Toolbar:**
  - a search box on name and note;
  - a date range, defaulting to this month, with quick picks for "This month", "Last month" and "This year";
  - a category filter;
  - the count and total of what's listed.
- **Table:** Date, Category, Name (with the note under it, muted), Amount (right-aligned) and Actions (edit, delete). It is newest first and paginated like the other Records lists.
- **Add and edit:** "Add expense" opens a dialog with the fields above. Edit uses the same dialog.
- **Delete:** asks "Delete this expense?" with its name and amount. The delete is permanent.
- **Empty state:** "No expenses in this period."

## P&L changes

### Rows, in order

A new row is marked *(new)*. "−" means the row shows as a negative amount, as Refund cost does today.

1. Sales, which opens to show payment methods (unchanged)
2. Units sold, Transactions, Refunds (unchanged)
3. Refund cost − (unchanged)
4. **Net sales** (unchanged)
5. Discounts given, shown for information (unchanged)
6. **Cost of goods** − *(new)*
7. **Gross profit** = Net sales − Cost of goods *(new, strong)*
8. **Indirect expenses** − *(new)*. It opens to one line per category that has expenses in the period, biggest first, like Sales opens to payment methods.
9. **Net profit** = Gross profit − Indirect expenses *(new, strong)*
10. **Margin** = Net profit ÷ Net sales, as a percent *(new)*. It shows "—" when net sales are 0.
11. **ROI** = Net profit ÷ (Cost of goods + Indirect expenses), as a percent *(new)*. It shows "—" when that sum is 0.
12. Average sale, Units per sale, Refund rate (unchanged)

The module docstring in `reports/pnl.py` that says "The POS records no product costs, fees or expenses" must be updated.

### Cost of goods: the rule

It is the same rule as the Products tab (`products/figures.py`). For each sale line counted in Sales for that month:
1. **A saved cost:** use the line's saved `unit_cost` × quantity.
2. **No saved cost, but the product has one today:** use today's `Product.cost` for that product, which is the Products tab's fallback.
3. **No cost at all:** the line counts in Sales with ₱0 cost of goods, and it is counted as **missing cost**.

**Refunds:** a refunded unit that went back on the shelf (`restocked=True`) takes its cost back off cost of goods, in the month of the refund, using the same cost rules. A refunded unit that wasn't restocked, because it was damaged or thrown away, keeps its cost. *(Builder's call within this rule: which cost the refund uses comes from the original sale line.)*

**Archive:** sales and refunds in the archive database count exactly as they do for Sales today, and archived lines carry `unit_cost` too. When the archive can't be reached, the existing "archive unavailable" notice covers these rows as well.

### Missing-cost note

For any month with missing-cost lines, the Cost of goods row gets a marker. The table also shows a note, such as:

> Missing cost for 42 units (₱3,150.00 of sales) in the months marked. Profit is overstated. [Add product costs]

The link goes to the Products tab. Whether it can filter to products without a cost is the builder's call: link to a filter if one exists or is cheap; otherwise link to the Products tab. When no month has missing costs, there is no note.

### Indirect expenses: the rule

An expense counts in the month of its date. "Total" is the sum over the columns shown. Expenses are summed per store. They come from the main database only, which always holds all of them.

### Access and export

- **Access:** who can see the P&L is unchanged (`can_access_reports`).
- **Export:** the CSV export and the print view include the new rows and the expense category lines, as they already do for payment-method lines. Margin and ROI export as percent text, like the existing percent rows.

## Tests the build must include

- **Expenses access:** a cashier gets refused. A manager and an admin can add, edit and delete.
- **Validation:**
  - an amount of 0 or less is refused;
  - an amount over the limit is refused;
  - a future date is refused;
  - a missing name or category is refused;
  - a CSV-style "=" in the name or note is saved as plain text. It stays inert in the P&L CSV, matching the Discounts CSV's protection.
- **Store isolation:** store B's expenses never appear in store A's list or P&L.
- **P&L:**
  - cost of goods uses the saved cost, then today's cost, then counts the line as missing;
  - gross profit, net profit, margin and ROI are right for a month with sales, refunds (restocked and not restocked) and expenses;
  - expense category lines sum to the Indirect expenses row;
  - a month with no sales shows "—" for Margin, and ROI follows its rule;
  - the missing-cost note appears only when some sales have no cost;
  - archived sales count toward cost of goods.
- **Agreement with the Products tab:** for one month, the P&L's Gross profit equals the Products tab's gross profit for the same month, when every product has a cost and there are no refunds.

## Settled after the builder check (Claude's calls)

1. **Quantity basis for cost.** Cost of goods uses the same arithmetic as `products/figures.py`: saved cost = `quantity × unit_cost`; fallback = base units × today's `Product.cost`. Reuse or share that code rather than writing a second version.
2. **Deleting a store.** Platform "Delete store" (`tenants/admin_views.delete_store`) deletes the store's expenses too, before the store row.
3. **Editing.** Any manager or admin of the store can edit or delete any of its expenses, not only their own. "Last changed by" records who did it.
4. **Negative figures.** Margin and ROI may be negative, and they show with a minus sign. Margin uses net sales as its base. When net sales are 0 or less, Margin shows "—".
5. **The Total column** for Margin and ROI is computed from the summed totals, not by averaging the monthly percents, the way Refund rate already works.

## Left to the builder

- App placement, for example a new `expenses` app or inside `reports`. The routes, URL names and the edit and delete mechanics (AJAX dialog like Products, or plain form posts) should follow the Records pages.
- How the missing-cost marker looks in a cell. Keep it quiet: the note carries the message.
- Query shape, as long as the archive-overlap rules already in `reports/pnl.py` are respected.
