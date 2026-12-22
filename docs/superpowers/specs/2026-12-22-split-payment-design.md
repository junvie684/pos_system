# Split payment: cash plus one e-payment

Date: 2026-12-22
Status: draft, awaiting owner approval

## Why

Customers sometimes pay part of a sale in cash and the rest by GCash or Maya
(short on cash, or topping up an e-wallet payment). Today a sale records one
payment method, so the cashier has to pick one and the drawer count and the
GCash total are both wrong at closing. The owner wants the till to take a split
payment and every report that counts money by method to show each part where it
belongs.

Success: a cashier rings up ₱1,000, takes ₱300 by GCash (with its reference) and
₱700 in cash, gives the right change, and at closing the drawer expects ₱700 more
and GCash shows ₱300 more.

## Goals

1. At checkout, a sale can be paid **cash + one e-payment** the store accepts
   (GCash, Maya, GrabPay, bank transfer, credit or debit card).
2. The cashier enters the **e-payment amount** and its **reference number**;
   **cash covers the rest**. Cash tendered and change apply to the cash part only.
3. The receipt shows both parts.
4. Reports that split money by method (Cash Closing, P&L / Analytics "by payment
   method", Sales History, Dashboard, ledgers) put each part under its own method.
5. Refunds of a split sale give money back **cash first**, up to what was paid in
   cash (less cash already refunded); the rest goes back to the e-payment.

## Non-goals (owner agreed)

- Three or more parts (cash + GCash + Maya).
- Two e-payments with no cash (GCash + Maya).
- Choosing how a split refund goes back: it is always cash first.
- Changing how a sale is paid after it is completed.
- A printed refund slip (the app has none today).

## Anti-goals

- The drawer's "Expected in drawer" counting the e-payment part.
- A split sale whose two parts don't add up to the sale total, to the centavo.
- Old (single-method) sales, or archived ones, changing in any report.
- Trusting amounts from the browser: the total, the cash due and the change are
  worked out on the server, as today (`_settle_payment`).

## How it works

### Data (decided: two fields, not a payment list)

A split is always cash plus one e-payment, so `Sale` keeps its fields and gains:

- `split_method`: blank, or the e-payment's code (any `PAYMENT_METHODS` code
  except `cash`).
- `split_amount`: Decimal(10,2), default 0, the e-payment part in pesos.

A split sale has `payment_method = 'cash'`, `split_method` set and
`0 < split_amount < total`. `reference_number` is the e-payment's reference.
`cash_tendered` and `change_given` are for the cash part: the **cash due** is
`total − split_amount`. A non-split sale has `split_method = ''` and
`split_amount = 0`, exactly as today, so no existing row needs converting.

`Refund` gains `split_amount`: Decimal(10,2), default 0, the part of that refund
given back to the e-payment (0 for every refund of a non-split sale). The cash
part of a refund is `refund.total − split_amount`.

`ArchivedSale` and `ArchivedRefund` (archive database) gain the same fields, and
`archive/services.py` copies them.

The archive database has its own migration; both migrations add columns with a
database default of 0 / '' (`db_default`), so they are safe to apply while the
app runs.

`Sale.get_payment_method_display()` returns "Cash + GCash" for a split sale
(and the method's label otherwise), so every template that already shows it
(history, dashboard, refund page, ledgers, receipt) shows the split without
change. `ArchivedSale` does the same.

### Till (checkout)

- When the store accepts at least one e-payment, the method buttons gain
  **Split**. (No separate setting: platform admin switches methods as today.)
- Choosing Split shows: the e-payment method (a choice of the store's enabled
  non-cash methods), **its amount**, **its reference number**, then **Cash due**
  (total − e-payment amount, shown live), **Cash received** and **Change**.
- Rules (checked on the server; the same messages appear in the till):
  - e-payment amount must be above 0 and below the total:
    "Enter the GCash amount; it must be less than the total." (method name
    filled in). An amount equal to the total isn't a split: pay by that method.
  - Reference number required for the methods that require one today
    (`REFERENCE_REQUIRED_METHODS`): "Enter the reference number to continue."
  - Cash received blank = exact cash due; less than cash due: "Cash received is
    less than the cash due."
  - The chosen e-payment must be accepted by the store (same message as today).
- Saving a sale as **Pending** records no payment, as today; a pending sale is
  paid (and may be split) when it is completed.
- The draft the till keeps across reloads (`PRESERVED_KEYS`) includes the split
  fields, so an error doesn't wipe what was typed.

### Receipt

Payment block for a split sale:

```
Payment        Cash + GCash
GCash          ₱300.00
Ref #          1234
Cash due       ₱700.00
Cash           ₱1,000.00
Change         ₱300.00
```

Non-split receipts are unchanged.

### Refunds

- Refunding items of a split sale works as today; the amount refunded is split
  **cash first**: `cash part = min(refund total, cash paid − cash already
  refunded on this sale)`, the rest is `split_amount` on the Refund. "Cash paid"
  is `total − split_amount` of the sale.
- The refund confirmation page (before confirming) and the success message
  after it say how the money goes back, e.g. "Give back ₱150.00 cash" or
  "Give back ₱600.00 cash and ₱100.00 by GCash". *My call:* on screen only; the
  app has no printed refund slip and this feature doesn't add one.

### Reports

- **Cash Closing:** cash sales = cash-only sales + the cash part of split sales;
  the e-payment part goes under its method in "By payment method". A split sale
  counts once in the transaction count and in each method's sale count. Cash
  refunds (which leave the drawer) = refunds of cash sales minus their
  `split_amount`.
- **P&L, Analytics tiles and charts** ("by payment method"): the cash line of a
  split sale's bucket is reduced by `split_amount` and that amount is added to
  `split_method`; sale totals, units and transactions are unchanged.
- **Sales History, Dashboard, ledgers:** show "Cash + GCash" via the display
  method above. A method filter (where one exists) matches a split sale under
  both cash and its e-payment.

## Constraints (from the existing app)

- Multi-store `TenantModel`s; the archive database is separate and is read by
  reports (`_not_in_main`); archived rows must carry the new fields.
- Money is Decimal, 2 places; amounts from the browser are re-checked on the
  server.
- Keep the till's look and keyboard flow; the till is used on phones too.

## Left to the builder

- The exact till layout of the split panel, within the existing payment area.
- Test layout.
