"""
Profit & loss table for the dashboard's P&L tab: one column per month, newest
first, plus a total.

Same money rules as the daily and monthly reports (see ledger.py): a sale counts
in the month it was made, a refund in the month the money went back. Sales
moved to the archive database are included; if it can't be reached the table
covers the main database only and says so.

Below net sales come cost of goods (reports/cogs.py: what each sale cost when
it was made, else the product's cost today), gross profit, the store's
indirect expenses (expenses/, by category, in the month they were incurred),
net profit, margin and ROI. Sales with no known cost count at nothing, and the
table says profit is overstated for those months.
"""
import logging
from collections import defaultdict
from datetime import date, datetime

from django.db import DatabaseError
from django.db.models import Count, Max, Sum
from django.db.models.functions import TruncMonth

from django.utils.text import slugify

from expenses.totals import totals_by_month
from sales.models import RefundItem, Sale, SaleDiscount, SaleItem
from sales.money import line_net

from .cogs import costs_by_month
from .ledger import (
    ZERO, archived_refunds_given, archived_refunds_not_in_main, archived_sales_made, refunds_given, sales_made,
)

logger = logging.getLogger(__name__)

PERIODS = (3, 6, 12, 24)
DEFAULT_PERIOD = 12
PAYMENT_LABELS = dict(Sale.PAYMENT_METHODS)


def month_starts(today, months):
    """First day of each of the last `months` months, newest first."""
    y, m = today.year, today.month
    out = []
    for _ in range(months):
        out.append(date(y, m, 1))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out


def _month(value):
    if isinstance(value, datetime):
        value = value.date()
    return value.replace(day=1)


def _not_in_main(arch_qs, main_qs):
    """Archived sales minus any still in the main database (a run that stopped
    mid-move). Only main rows up to the newest archived ID can overlap."""
    newest = arch_qs.aggregate(m=Max('pk'))['m']
    if newest is None:
        return arch_qs.none()
    overlap = list(main_qs.filter(pk__lte=newest).values_list('pk', flat=True))
    return arch_qs.exclude(pk__in=overlap) if overlap else arch_qs


def _day(value):
    return value.date() if isinstance(value, datetime) else value


def _move_split_parts(data, sales, trunc, key):
    """The line sums put a split sale wholly under cash (its payment_method);
    move the e-payment part of each to that method. Works on live or archived sales."""
    for row in (sales.exclude(split_method='').annotate(m=trunc('created_at'))
                .values('m', 'split_method').order_by()
                .annotate(amount=Sum('split_amount'))):
        by_method = data[key(row['m'])]['by_method']
        by_method['cash'] -= row['amount']
        by_method[row['split_method']] += row['amount']


def _collect(today, first, trunc=TruncMonth, key=_month):
    """Raw figures per bucket (per month by default; pass TruncDate/_day for
    per day): {bucket: {...}} plus whether the archive was missing."""
    data = defaultdict(lambda: {
        'sales': ZERO, 'units': 0, 'txns': 0, 'refunds': 0, 'refund_cost': ZERO, 'discounts': ZERO,
        'by_method': defaultdict(lambda: ZERO),
    })

    made = sales_made(first, today)
    for row in (SaleItem.objects.filter(sale__in=made.values('pk'))
                .annotate(m=trunc('sale__created_at'))
                .values('m', 'sale__payment_method').order_by()
                .annotate(amount=Sum(line_net()), units=Sum('base_quantity'))):
        d = data[key(row['m'])]
        d['sales'] += row['amount'] or ZERO
        d['units'] += row['units'] or 0
        d['by_method'][row['sale__payment_method']] += row['amount'] or ZERO
    _move_split_parts(data, made, trunc, key)
    for row in made.annotate(m=trunc('created_at')).values('m').order_by().annotate(n=Count('pk')):
        data[key(row['m'])]['txns'] += row['n']
    # Discounts given on sales made in the bucket (for information: sales are
    # already after discount).
    for row in (SaleDiscount.objects.filter(sale__in=made.values('pk'))
                .annotate(m=trunc('sale__created_at')).values('m').order_by()
                .annotate(amount=Sum('amount'))):
        data[key(row['m'])]['discounts'] += row['amount'] or ZERO

    refunds = refunds_given(first, today)
    for row in (RefundItem.objects.filter(refund__in=refunds.values('pk'))
                .annotate(m=trunc('refund__refunded_at'))
                .values('m').order_by()
                .annotate(amount=Sum(line_net()))):
        data[key(row['m'])]['refund_cost'] += row['amount'] or ZERO
    for row in refunds.annotate(m=trunc('refunded_at')).values('m').order_by().annotate(n=Count('pk')):
        data[key(row['m'])]['refunds'] += row['n']

    archive_unavailable = False
    try:
        from archive.models import ArchivedSaleDiscount, ArchivedSaleItem
        arch_made = _not_in_main(archived_sales_made(first, today), made)
        for row in (ArchivedSaleItem.objects.filter(sale__in=arch_made.values('pk'))
                    .annotate(m=trunc('sale__created_at'))
                    .values('m', 'sale__payment_method').order_by()
                    .annotate(amount=Sum(line_net()), units=Sum('base_quantity'))):
            d = data[key(row['m'])]
            d['sales'] += row['amount'] or ZERO
            d['units'] += row['units'] or 0
            d['by_method'][row['sale__payment_method']] += row['amount'] or ZERO
        _move_split_parts(data, arch_made, trunc, key)
        for row in arch_made.annotate(m=trunc('created_at')).values('m').order_by().annotate(n=Count('pk')):
            data[key(row['m'])]['txns'] += row['n']
        for row in (ArchivedSaleDiscount.objects.filter(sale__in=arch_made.values('pk'))
                    .annotate(m=trunc('sale__created_at')).values('m').order_by()
                    .annotate(amount=Sum('amount'))):
            data[key(row['m'])]['discounts'] += row['amount'] or ZERO

        arch_refunds = archived_refunds_not_in_main(archived_refunds_given(first, today), refunds)
        for row in (arch_refunds.annotate(m=trunc('refunded_at')).values('m').order_by()
                    .annotate(n=Count('pk'), amount=Sum('total'))):
            d = data[key(row['m'])]
            d['refunds'] += row['n']
            d['refund_cost'] += row['amount'] or ZERO
    except DatabaseError:
        logger.exception('Archive database unavailable for P&L')
        archive_unavailable = True

    return data, archive_unavailable


def _ratio(a, b):
    return (a / b) if b else None


def build_pnl(today, months=DEFAULT_PERIOD):
    """Columns and rows for the P&L table. Each row value is a number, or None
    where it can't be worked out (an average with no sales)."""
    starts = month_starts(today, months)
    data, archive_unavailable = _collect(today, starts[-1])

    columns = []
    for m in starts:
        if m.year == today.year and m.month == today.month:
            label = f"{m:%B} 1–{today.day}"
        elif m.year == today.year:
            label = f"{m:%B}"
        else:
            label = f"{m:%B %Y}"
        columns.append({'label': label, 'current': m == starts[0]})

    costs, costs_missing_archive = costs_by_month(starts[-1], today)
    archive_unavailable = archive_unavailable or costs_missing_archive
    spent = totals_by_month(starts[-1], today)
    no_cost = {'cogs': ZERO, 'missing_units': 0, 'missing_sales': ZERO}

    cells = []
    for m in starts:
        c = dict(data.get(m) or data.default_factory())
        cost = costs.get(m, no_cost)
        c['cogs'] = cost['cogs']
        c['expenses'] = sum(spent.get(m, {}).values(), ZERO)
        cells.append(c)
    total = {
        k: sum((c[k] for c in cells), ZERO if k in ('sales', 'refund_cost', 'discounts', 'cogs', 'expenses') else 0)
        for k in ('sales', 'units', 'txns', 'refunds', 'refund_cost', 'discounts', 'cogs', 'expenses')
    }

    missing_months = [(col['label'], costs[m]) for m, col in zip(starts, columns)
                      if costs.get(m, no_cost)['missing_units'] > 0]
    missing_cost = {
        'units': sum(c['missing_units'] for _, c in missing_months),
        'sales': sum((c['missing_sales'] for _, c in missing_months), ZERO),
        'months': [label for label, _ in missing_months],
    } if missing_months else None
    cogs_missing = [costs.get(m, no_cost)['missing_units'] > 0 for m in starts]

    def row(key, label, kind, fn, children=None, strong=False, missing=None):
        return {
            'key': key, 'label': label, 'kind': kind, 'strong': strong,
            'values': [fn(c) for c in cells], 'total': fn(total),
            'children': children or [],
            'missing': missing or [False] * len(cells),
        }

    def net(c):
        return c['sales'] - c['refund_cost']

    def gross(c):
        return net(c) - c['cogs']

    def net_profit(c):
        return gross(c) - c['expenses']

    def margin(c):
        return net_profit(c) * 100 / net(c) if net(c) > 0 else None

    def roi(c):
        base = c['cogs'] + c['expenses']
        return net_profit(c) * 100 / base if base > 0 else None

    # The store's expense categories with any amount in the period, biggest first.
    by_cat = defaultdict(lambda: [ZERO] * len(starts))
    for i, m in enumerate(starts):
        for name, amount in spent.get(m, {}).items():
            by_cat[name][i] += amount
    expense_rows = []
    for n, (name, values) in enumerate(sorted(by_cat.items(), key=lambda kv: (-sum(kv[1], ZERO), kv[0].lower()))):
        if not any(values):
            continue
        expense_rows.append({
            'key': f'expenses-{slugify(name) or n}', 'label': name, 'kind': 'money',
            'values': [-v for v in values], 'total': -sum(values, ZERO), 'children': [], 'strong': False,
            'missing': [False] * len(starts),
        })

    methods = sorted(
        {code for c in cells for code, amount in c['by_method'].items() if amount},
        key=lambda code: -sum(c['by_method'].get(code, ZERO) for c in cells),
    )
    method_rows = []
    for code in methods:
        values = [c['by_method'].get(code, ZERO) for c in cells]
        method_rows.append({
            'key': f'sales-{code}', 'label': PAYMENT_LABELS.get(code, code), 'kind': 'money',
            'values': values, 'total': sum(values, ZERO), 'children': [], 'strong': False,
        })

    rows = [
        row('sales', 'Sales', 'money', lambda c: c['sales'], children=method_rows),
        row('units', 'Units sold', 'int', lambda c: c['units']),
        row('txns', 'Transactions', 'int', lambda c: c['txns']),
        row('refunds', 'Refunds', 'int', lambda c: c['refunds']),
        row('refund_cost', 'Refund cost', 'money', lambda c: -c['refund_cost']),
        row('net', 'Net sales', 'money', net, strong=True),
        # Information only: Sales are already after discount, so this isn't taken off again.
        row('discounts', 'Discounts given', 'money', lambda c: c['discounts']),
        row('cogs', 'Cost of goods', 'money', lambda c: -c['cogs'], missing=cogs_missing),
        row('gross', 'Gross profit', 'money', gross, strong=True),
        row('expenses', 'Indirect expenses', 'money', lambda c: -c['expenses'], children=expense_rows),
        row('net_profit', 'Net profit', 'money', net_profit, strong=True),
        row('margin', 'Margin', 'pct', margin),
        row('roi', 'ROI', 'pct', roi),
        row('avg', 'Average sale', 'money', lambda c: _ratio(c['sales'], c['txns'])),
        row('units_per', 'Units per sale', 'dec', lambda c: _ratio(c['units'], c['txns'])),
        row('refund_rate', 'Refund rate', 'pct', lambda c: _ratio(c['refunds'] * 100, c['txns'])),
    ]
    return {'columns': columns, 'rows': rows, 'archive_unavailable': archive_unavailable,
            'missing_cost': missing_cost}


def fmt(value, kind):
    """Display text for one P&L cell."""
    if value is None:
        return '—'
    if kind == 'money':
        sign = '−' if value < 0 else ''
        return f"{sign}₱{abs(value):,.2f}"
    if kind == 'pct':
        return f"{'−' if value < 0 else ''}{abs(value):.2f}%"
    if kind == 'dec':
        return f"{'−' if value < 0 else ''}{abs(value):,.2f}"
    return f"{value:,}"
