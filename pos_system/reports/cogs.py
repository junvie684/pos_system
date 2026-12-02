"""
Cost of goods per month for the P&L, by the cost rules of the Products tab
(products/figures.py):

* A sale line counts at the cost saved on it when the sale was made
  (quantity x unit_cost: the cost of the unit sold, a case or a piece).
* With no saved cost, it counts at the product's cost today
  (base_quantity x Product.cost).
* With neither, it counts at nothing and its units and sales are reported as
  missing cost, so the P&L can say profit is overstated.

Sale lines are those of the P&L's Sales (ledger.sales_made: completed and
refunded sales), in the month the sale was made. A refunded unit that went
back on the shelf (restocked) takes its cost back off, in the month of the
refund, at the cost of the line it was sold on; one that wasn't restocked
keeps its cost. Archived sales and refunds count the same way; if the archive
can't be reached the figures cover the main database only.

Everything is summed in the database per (month, product); only the
per-product fallback to today's cost is done in Python.
"""
import logging
from collections import defaultdict
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db import DatabaseError
from django.db.models import F, Q, Sum
from django.db.models.functions import TruncMonth

from products.models import Product
from sales.models import RefundItem, SaleItem
from sales.money import line_net

from .ledger import (
    ZERO, archived_refunds_given, archived_refunds_not_in_main, archived_sales_made, refunds_given, sales_made,
)

logger = logging.getLogger(__name__)
CENT = Decimal('0.01')


def _month(value):
    if isinstance(value, datetime):
        value = value.date()
    return value.replace(day=1)


def _line_rows(items):
    """Sale lines summed per (month made, product): saved cost, and the units
    and sales of lines without one."""
    no_cost = Q(unit_cost__isnull=True)
    return list(
        items.annotate(m=TruncMonth('sale__created_at')).values('m', 'product_id').order_by()
        .annotate(saved=Sum(F('quantity') * F('unit_cost'), filter=~no_cost),
                  units=Sum('base_quantity', filter=no_cost),
                  sales=Sum(line_net(), filter=no_cost)))


def _merge_lines(rows, costs, fallback):
    for r in rows:
        month = _month(r['m'])
        costs[month] += r['saved'] or ZERO
        if r['units']:
            slot = fallback[(month, r['product_id'])]
            slot[0] += r['units']
            slot[1] += r['sales'] or ZERO


def costs_by_month(first, last):
    """({first of month: {'cogs', 'missing_units', 'missing_sales'}}, archive_unavailable)
    for sales made and refunds given between two local dates. Months with
    nothing to count are left out (read them as zeros)."""
    from .pnl import _not_in_main   # pnl imports this module

    costs = defaultdict(lambda: ZERO)        # month → cost known so far
    fallback = defaultdict(lambda: [0, ZERO])  # (month, product) → [units, sales] without a saved cost
    returned = defaultdict(int)              # (month, product) → restocked units without a saved cost

    made = sales_made(first, last)
    _merge_lines(_line_rows(SaleItem.objects.filter(sale__in=made.values('pk'))), costs, fallback)

    refunds = refunds_given(first, last)
    no_cost = Q(sale_item__unit_cost__isnull=True)
    for r in (RefundItem.objects.filter(refund__in=refunds.values('pk'), restocked=True)
              .annotate(m=TruncMonth('refund__refunded_at'))
              .values('m', 'sale_item__product_id').order_by()
              .annotate(saved=Sum(F('quantity') * F('sale_item__unit_cost'), filter=~no_cost),
                        units=Sum('base_quantity', filter=no_cost))):
        month = _month(r['m'])
        costs[month] -= r['saved'] or ZERO
        if r['units']:
            returned[(month, r['sale_item__product_id'])] += r['units']

    archive_unavailable = False
    try:
        arch_lines, arch_saved, arch_returned = _archived(first, last, made, refunds, _not_in_main)
    except DatabaseError:
        logger.exception('Archive database unavailable for cost of goods')
        archive_unavailable = True
    else:
        _merge_lines(arch_lines, costs, fallback)
        for month, amount in arch_saved.items():
            costs[month] -= amount
        for key, units in arch_returned.items():
            returned[key] += units

    ids = {pid for _, pid in fallback} | {pid for _, pid in returned}
    today_cost = dict(Product.objects.filter(pk__in=[i for i in ids if i is not None], cost__isnull=False)
                      .values_list('pk', 'cost'))

    out = defaultdict(lambda: {'cogs': ZERO, 'missing_units': 0, 'missing_sales': ZERO})
    for month, amount in costs.items():
        out[month]['cogs'] += amount
    for (month, pid), (units, sales) in fallback.items():
        cost = today_cost.get(pid)
        if cost is None:
            out[month]['missing_units'] += units
            out[month]['missing_sales'] += sales
        else:
            out[month]['cogs'] += units * cost
    for (month, pid), units in returned.items():
        cost = today_cost.get(pid)
        if cost is not None:
            out[month]['cogs'] -= units * cost
    for row in out.values():
        row['cogs'] = row['cogs'].quantize(CENT, rounding=ROUND_HALF_UP)
    return dict(out), archive_unavailable


def _archived(first, last, made, refunds, not_in_main):
    """Archived sale-line rows (as _line_rows), the saved cost of restocked
    refund units per month, and restocked units without one per (month,
    product). Archived refund items carry no cost or link to their line: they
    take the cost of the first line of the same sale and product
    (unit_cost / unit_factor per base unit)."""
    from archive.models import ArchivedRefundItem, ArchivedSaleItem

    arch_made = not_in_main(archived_sales_made(first, last), made)
    lines = _line_rows(ArchivedSaleItem.objects.filter(sale__in=arch_made.values('pk')))

    arch_refunds = archived_refunds_not_in_main(archived_refunds_given(first, last), refunds)
    rows = list(ArchivedRefundItem.objects.filter(refund__in=arch_refunds.values('pk'), restocked=True)
                .annotate(m=TruncMonth('refund__refunded_at'))
                .values('m', 'refund__sale_id', 'product_id').order_by()
                .annotate(units=Sum('base_quantity')))
    line_cost = {}
    if rows:
        for sale_id, pid, unit_cost, factor in (
                ArchivedSaleItem.objects.filter(sale_id__in={r['refund__sale_id'] for r in rows})
                .order_by('pk').values_list('sale_id', 'product_id', 'unit_cost', 'unit_factor')):
            line_cost.setdefault((sale_id, pid), (unit_cost, factor))

    saved = defaultdict(lambda: ZERO)
    returned = defaultdict(int)
    for r in rows:
        month, pid, units = _month(r['m']), r['product_id'], r['units'] or 0
        unit_cost, factor = line_cost.get((r['refund__sale_id'], pid), (None, 1))
        if unit_cost is not None:
            saved[month] += (unit_cost / (factor or 1) * units).quantize(CENT, rounding=ROUND_HALF_UP)
        elif pid is not None:
            returned[(month, pid)] += units
    return lines, saved, returned
