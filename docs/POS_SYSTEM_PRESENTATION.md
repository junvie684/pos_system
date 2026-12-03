---
marp: true
theme: default
paginate: true
size: 16:9
title: POS System Project Presentation
description: Presentation deck for the multi-store Django point-of-sale system
footer: POS System · Project Presentation
style: |
  section {
    background: #FAFAF7;
    color: #1E2430;
    font-family: "Source Sans 3", "Segoe UI", sans-serif;
    font-size: 27px;
    padding: 54px 68px;
  }
  section::after {
    color: #626A7B;
    font-size: 15px;
  }
  h1, h2 {
    color: #0F141C;
    font-weight: 800;
    letter-spacing: -0.02em;
  }
  h1 { font-size: 58px; }
  h2 {
    border-bottom: 2px solid #B3242B;
    font-size: 42px;
    padding-bottom: 10px;
  }
  h3 { color: #24467A; }
  strong { color: #9E1F26; }
  code {
    background: #E8EEF6;
    color: #24467A;
  }
  table {
    font-size: 22px;
    width: 100%;
  }
  th {
    background: #1E2430;
    color: #FFFFFF;
  }
  blockquote {
    background: #E8EEF6;
    border-left: 6px solid #24467A;
    color: #1E2430;
    padding: 12px 20px;
  }
  .small { font-size: 20px; }
  .muted { color: #626A7B; }
  .accent { color: #B3242B; }
  .columns {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 34px;
  }
  .card {
    background: #FFFFFF;
    border: 1px solid #E3E3DD;
    border-radius: 8px;
    padding: 18px 22px;
  }
---

<!-- _class: lead -->
<!-- _footer: "" -->
<!-- _paginate: false -->

![width:290](../pos_system/static/brand/safetech-logo.png)

# POS System

### A secure, multi-store point-of-sale platform

Sales · Inventory · Customers · Reports · Receipts · Archiving

<span class="muted">Project presentation · November 2026</span>

<!--
Introduce the project as a complete store-operations platform rather than only a checkout screen.
-->

---

## Project at a glance

<div class="columns">
<div class="card">

### Purpose

A web-based POS that helps multiple stores process sales, control stock, manage customers, and review business performance.

</div>
<div class="card">

### Technology

- Django 6 web application
- PostgreSQL in production
- SQLite for local development
- Server-rendered, responsive interface

</div>
</div>

> One platform administrator can create stores and users, while each store works only with its own operational data.

---

## The business problem

Retail operations need more than a calculator at the counter.

- Checkout must remain fast and accurate during busy periods.
- Stock must change consistently when items are sold or returned.
- Managers need trustworthy sales, refund, and profitability figures.
- Different stores must not see one another's data.
- Historical transactions must remain available without slowing daily work.
- Receipts and official receipt numbers must be traceable.

**The POS System brings these tasks into one controlled workflow.**

---

## Users and access

| User | Main responsibilities |
|---|---|
| **Platform administrator** | Creates and manages stores and their users |
| **Store manager** | Oversees dashboard, products, categories, reports, users, and held sales |
| **Cashier** | Creates sales, accepts payments, prints receipts, and manages permitted pending sales |
| **Customer** | Can use the public store price checker by barcode |

Store-user permissions can independently control access to:

`dashboard` · `products` · `categories` · `reports` · `users` · `pending sales` · `shift report`

---

## Core sales workflow

### 1. Find items → 2. Build the sale → 3. Take payment → 4. Issue receipt

- Search, browse by category, or scan a barcode.
- Add quantities while the system checks current availability.
- Optionally attach a customer or hold the transaction as pending.
- Accept cash, GCash, Maya, GrabPay, bank transfer, credit card, or debit card.
- Record cash tendered, change, or a non-cash reference number.
- Complete the transaction and print a numbered receipt.

> Held sales do not deduct stock or consume an official receipt number until completed.

---

## Operational features

<div class="columns">
<div>

### Front counter

- Product tiles and barcode lookup
- Pending-sale save and resume
- Seven payment methods
- Printable receipts
- Public price-check kiosk

</div>
<div>

### Back office

- Products, images, categories, cost, and stock
- Customer records
- Partial or full refunds
- Optional refund restocking
- Product-level sales history

</div>
</div>

---

## Transaction reliability

The checkout path is designed to protect data under retries and concurrent terminals.

- **Atomic checkout:** sale creation and stock changes succeed or roll back together.
- **Row-level locks:** stock and pending transactions are locked while being completed.
- **Stock enforcement:** availability is checked before checkout and again while locked.
- **Idempotency key:** a repeated submission maps to the original sale instead of creating a duplicate.
- **Controlled receipt sequence:** each store receives its own sequential OR number.
- **Historical cost snapshot:** each sale line keeps its unit cost, so later price changes do not rewrite past profit.

---

## Refunds with an audit trail

- A completed sale may be refunded in **several separate events**.
- The operator selects the item and quantity to return.
- Each returned line can be placed back into stock or marked as not restocked.
- The system records who processed the refund and when it happened.
- A sale becomes fully refunded only after all sold quantities are returned.
- Reports account for the date money was received and the date money was refunded.

**Result:** accurate inventory, clearer accountability, and better daily cash reconciliation.

---

## Reporting and decision support

<div class="columns">
<div class="card">

### Daily operations

- Dashboard summaries
- Daily and monthly reports
- Cashier shift report
- Payment-method breakdown
- Sales and refund ledger

</div>
<div class="card">

### Business analysis

- Performance comparisons
- Trends by period
- Product performance
- Cashier breakdown
- Profit and loss using captured costs
- CSV export for analysis

</div>
</div>

---

## System architecture

```text
Users and barcode devices
           │
           ▼
Responsive browser interface
           │ HTTPS
           ▼
IIS reverse proxy ──► Waitress ──► Django application
                                      │
              ┌───────────────────────┼───────────────────────┐
              ▼                       ▼                       ▼
       Main PostgreSQL          Archive database       Media / static files
   stores, users, products,    older paid sales and    product images, CSS,
   live sales, and reports          refund history       fonts, and icons
```

<span class="small muted">Application modules: accounts, tenants, sales, products, customers, reports, price checker, and archive.</span>

---

## Core data model

```text
Store (Tenant)
 ├── User Profile ──► User
 ├── Category ──► Products
 ├── Customers
 └── Sales
      ├── Sale Items ──► Product
      └── Refund Events
           └── Refund Items ──► original Sale Item
```

- Tenant-owned records carry a store identifier.
- A sale keeps its cashier, customer, payment, status, and OR number.
- Sale items preserve quantity, selling price, and cost at the time of sale.
- Archived sales retain reporting fields after leaving the live database.

---

## Multi-store isolation and security

- Store context comes from the authenticated session.
- Tenant-aware queries **fail closed** when no valid store is present.
- Deactivated stores are signed out automatically.
- Login throttling locks a username after repeated failures.
- Production settings require HTTPS-aware hosts, CSRF origins, and a non-development secret.
- A Content Security Policy limits content to the application itself.
- Platform administration and store operations use separate entry points.

> The goal is least-privilege access: users see only the store data and screens needed for their role.

---

## Data retention and archiving

Each store can configure when older paid sales move out of the live database.

- Retention period: **90 to 3,650 days**; default is **365 days**.
- Automatic archive frequency and hour are configurable per store.
- Eligible sales move in batches to a separate archive database.
- The service locks records, copies sales and refunds, verifies line counts, commits the archive, and only then removes live copies.
- Reports combine live and archived information where historical results are needed.

**Design objective:** keep routine queries manageable without losing transaction history.

---

## User-interface direction

### “The Receipt Book”

- A light, ink-on-paper visual language suited to long store shifts.
- Source Sans 3 for words and JetBrains Mono for money, counts, and codes.
- Receipt red is reserved for the action that commits money.
- Green means change or success; amber means low stock or warning.
- Responsive navigation and transaction layouts support desktop and phone sizes.
- Fonts and icons are self-hosted, avoiding third-party runtime dependencies.

> The interface treats each sale like the numbered receipt it will produce.

---

## Production deployment

The documented Windows Server 2022 topology uses:

| Layer | Role |
|---|---|
| **IIS** | HTTPS termination, redirect, reverse proxy, and media delivery |
| **Waitress service** | Runs the Django application on the private loopback interface |
| **PostgreSQL 17** | Live and archive databases |
| **Scheduled tasks** | Hourly archive checks and nightly backups |
| **NSSM** | Starts and restarts the application as a Windows service |

Ports `8000` and `5432` remain private; users enter through HTTPS.

---

## Demonstration flow

1. Sign in as a store user.
2. Open the dashboard and identify today's sales and low-stock items.
3. Start a new sale and scan or select a product.
4. Hold the sale, then resume it from pending transactions.
5. Complete payment and display the numbered receipt.
6. Show the stock reduction in the product list.
7. Process a partial refund and choose whether to restock it.
8. Open the daily or shift report and explain the updated figures.
9. Visit the platform console to show store and user separation.

---

## Recommended next steps

- Add automated browser-based end-to-end tests for the highest-value checkout and refund journeys.
- Move remaining inline scripts and styles into static files so the CSP can remove `unsafe-inline`.
- Copy backups automatically to a second machine or managed cloud location.
- Add operational monitoring for service health, database capacity, archive failures, and backup freshness.
- Document a tested disaster-recovery drill with recovery-time and recovery-point targets.

<span class="small muted">These are proposed improvements, not claims about the current implementation.</span>

---

<!-- _class: lead -->
<!-- _footer: "" -->
<!-- _paginate: false -->

# One system for the full store cycle

### Sell accurately · Track stock · Serve customers · Review performance · Preserve history

**POS System** combines daily counter speed with multi-store control and transaction traceability.

<span class="muted">Questions and demonstration</span>

