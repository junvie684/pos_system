# Cash Drop — Design

Date: 2026-12-23
Status: approved direction; manager PIN confirmed by the owner

## Why

During a busy day the cashier's drawer fills up, and a manager or the owner takes
some of the cash out to keep it safe. Today nothing records that. At closing, the
cashier types the total into the **Collection / drop** box on the Cash Closing
Report by memory, and nobody can later see who took how much, from which counter,
or when.

A Cash Drop record fixes that: every drop is written down at the moment it
happens, with who handed it over and who took it, and Cash Closing reads the
drops instead of a typed number.

## Goals

- A new sidebar menu **Cash Drop** where a drop is recorded with these fields:
  **Date/Time · Cashier · Counter No. · Amount Dropped · Collected by**.
- The day's drops are listed on the same page, with a date picker for other days.
- A printable drop slip with signature lines for the cashier and the collector.
- Cash Closing's **Collection / drop** figure comes from the recorded drops, so
  **Expected in drawer** and **Over / short** are right without typing.

## Non-goals

- No counter (register) setup. Counter No. is a plain number on each drop.
- No drop limits, reminders or "drawer is too full" alerts.
- No change to how sales, refunds or split payments are counted.
- Drops are not archived to the archive database. They are small rows and stay
  in the main database.

## Anti-goals (would make this a failure even if it works)

- A drop that can be quietly changed or deleted after it is saved.
- A drop counted twice at Cash Closing (once from records, once typed).
- A cashier seeing or recording drops for another store.

## Fields and rules

| Field | Rule |
|---|---|
| Date/Time | Set by the server when the drop is saved (`created_at`, auto). Never typed, never edited. The "day" of a drop is `timezone.localdate()` of `created_at` (Asia/Manila). |
| Cashier | The logged-in user. A manager (`is_staff` or `is_superuser`) may instead pick any user of this store. |
| Counter No. | Required whole number, 1–99. The browser remembers the last value used on that device (localStorage) and pre-fills it. |
| Amount Dropped | Required, more than ₱0.00, two decimal places, at most ₱9,999,999.99. |
| Collected by | Required. Picked from this store's active managers who have a PIN set — the same list as discount approvers (`sales/pins.py` `approvers(tenant_id)`). Must not be the same person as the Cashier. |
| Manager PIN | Required. The collector types their PIN on the cashier's screen before the drop is saved. A wrong PIN saves nothing. Not stored on the drop. |

Also stored (not shown on the form): `recorded_by` (who pressed Save), and the
void fields below.

**No editing and no deleting.** A saved drop can only be **voided** by a manager,
with a required reason (up to 200 characters). A voided drop stays in the list,
struck through, with "Voided by X — reason". Voided drops are left out of every
total. A void cannot be undone.

## Manager PIN (decided by the owner)

The collector proves they took the cash by typing their PIN when the drop is
saved. This is the same 4–6 digit PIN managers already use to approve discounts:
one PIN per manager, set in the same place.

- Checked with the existing `sales/pins.py` `verify_approval(cashier=..., manager_id=..., pin=..., tenant_id=...)`,
  so the same guessing locks apply and are shared with discounts: 5 wrong tries
  locks that cashier for 5 minutes; 10 wrong tries against one manager in 24 hours
  clears that manager's PIN. *(My call: one PIN, one lock — a guesser must not get
  separate tries on each screen.)*
- `DiscountPinAttempt` gains a `purpose` field (`discount` default, `cash_drop`) so
  the Discounts report's "Failed approval attempts" list can label each try. The
  `cashier` on the attempt is the logged-in user who pressed Save (usually the
  drop's Cashier; a manager recording for someone else is charged to themselves),
  so the lock follows the person at the screen.
- As the module header says, the PIN check runs before (outside) the transaction
  that saves the drop, so a wrong-PIN row is kept even though nothing is saved.
- Lock and wrong-PIN messages are shown on the form as the PIN check returns
  them ("Wrong PIN.", "Too many wrong PINs. Try again in N minutes."). The other
  fields keep what was typed; the PIN box is cleared.
- A manager recording a drop for another cashier still needs the collector's PIN.
- Voiding does not ask for a PIN: only a logged-in manager can void.

## Who can use it

- The menu and page use the existing `can_access_shift_report` permission (the
  same people who use Cash Closing). No new permission flag. *(My call.)*
- A cashier sees only drops where they are the Cashier.
- A manager sees all of the store's drops and can filter by cashier.
- Only managers can void.
- Everything is scoped to the current store through `TenantModel` and its `objects`
  manager. The Collected-by and Cashier choices come from the current store's
  users only (`tenants/store_users.py` `store_profiles`), and the server checks
  the posted user ids belong to the store.

## The page

Sidebar: a new item **Cash Drop** directly above **Cash Closing Report**, with the
same permission check.

Layout follows the existing compact pages (Cash Closing, PO detail):

1. **Header** — "Cash Drop", the day shown, previous/next day arrows and a date
   picker (same pattern as Cash Closing). Managers also get a cashier filter.
2. **Record a drop** card (shown only when viewing today) — Cashier (fixed text for
   a cashier, a select for a manager), Counter No., Amount, Collected by, and a
   **Save drop** button. After saving, the page reloads on today, shows a toast
   "Cash drop of ₱X saved", and offers **Print slip** for the new drop.
3. **Drops list** — one row per drop, newest first: time, cashier, counter,
   amount, collected by, and a Print action; managers also get Void. Below the
   list, the day's total of non-voided drops. An empty day says "No cash drops
   on this day."

Must fit a 390px phone width without horizontal scrolling, like the other pages.

### Drop slip (printed, 80mm)

Same receipt style as the Cash Closing slip: store name, "CASH DROP", date and
time, cashier, counter no., amount in large figures, collected by, then two
signature lines: "Cashier" and "Collected by". A voided drop's slip prints
"VOIDED" with the reason.

## Cash Closing changes

- The typed **Collection / drop** input is removed from the form. *(My call:
  keeping a typed box beside recorded drops is how a drop gets counted twice.)*
- `less_collection` becomes the sum of non-voided drops whose day is the selected
  date, for the selected cashier (or all cashiers when "All cashiers" is chosen).
  A `less_collection` value in the URL is ignored.
- The Drawer card's **Collection / drop** line shows that total, with the count
  of drops, and links to the Cash Drop page for that day and cashier.
- The printed slip keeps "Less: collection" with the total, followed by one line
  per drop: time, counter, amount.
- Cashiers with drops on the day but no sales still appear in the manager's
  cashier list on Cash Closing.

## Data model

New app `cashdrops`, model `CashDrop(TenantModel)`:

- `created_at` — DateTimeField, auto_now_add, indexed
- `cashier` — FK User, SET_NULL, null, related_name `cash_drops`
- `cashier_name` — CharField(150), the cashier's username copied at save time
- `counter_no` — PositiveSmallIntegerField (1–99 checked in the form and a DB check)
- `amount` — DecimalField(12, 2), DB check `amount > 0`
- `collected_by` — FK User, SET_NULL, null, related_name `cash_drops_collected`
- `collected_by_name` — CharField(150), the collector's username copied at save time
- `recorded_by` — FK User, SET_NULL, null, related_name `+`
- `voided_at` — DateTimeField, null
- `voided_by` — FK User, SET_NULL, null, related_name `+`
- `voided_by_name` — CharField(150), blank
- `void_reason` — CharField(200), blank

User links are SET_NULL, like `Sale.cashier`, because the Users page deletes
accounts; the copied names keep the list and the slip readable after a user is
removed. Pages show the copied names.

A small service module holds `record_drop(...)`, `void_drop(...)` and
`drops_total(day, cashier=None)`; Cash Closing calls `drops_total` and a sibling
that returns the day's rows for the slip.

## URLs

- `GET /cash-drops/` — the page (`?day=YYYY-MM-DD`, managers: `&cashier=<id>`)
- `POST /cash-drops/add/`
- `POST /cash-drops/<pk>/void/` — managers only
- `GET /cash-drops/<pk>/slip/` — the printable slip

All POSTs use CSRF and redirect back to the page (post/redirect/get).

## Edge cases to handle

- A drop recorded just before midnight belongs to that day, by Manila time.
- A cashier's drops total more than the cash in the drawer: allowed; Cash
  Closing will simply show Short. No block.
- A collector account later made inactive or demoted: old drops keep showing
  their name; they just stop appearing in the Collected-by choices.
- No manager with a PIN other than the cashier: the Collected-by list is empty
  and the form says "No manager has a PIN yet. A manager sets one under My
  discount PIN in their account menu." and cannot be saved.
- A manager's PIN is cleared by the lock while a cashier is mid-drop: the save
  fails with "Pick a manager." and that manager drops out of the list on reload.
- Double-tapping Save must not make two drops (disable the button on submit).

## Left to the builder

Template structure and CSS within the existing compact style, test layout, the
exact toast wording beyond what is fixed above, and the icon (a Bootstrap Icon).

## Calls I made

- Reused `can_access_shift_report` instead of adding a permission flag.
- Removed the typed Collection / drop box from Cash Closing.
- Collector must be a manager with a PIN and must differ from the cashier.
- PIN tries share the discount locks and attempt log (with a new `purpose` label).
- Counter No. is a whole number 1–99.
- Drops stay in the main database (no archiving).
