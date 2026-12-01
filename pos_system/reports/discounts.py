"""Rows for the Discounts report: every discount on a sale made in the period
(by sale date, refunded later or not), live and archived, newest first."""
import logging
from decimal import Decimal

from django.db import DatabaseError

from sales.models import DiscountPinAttempt, REASONS, Refund, SaleDiscount

from .ledger import archived_sales_made, sales_made

logger = logging.getLogger(__name__)
REASON_LABELS = dict(REASONS)
ZERO = Decimal('0.00')


def _refund_state(status, has_refunds):
    if status == 'refunded':
        return 'Refunded'
    if status == 'completed' and has_refunds:
        return 'Part refunded'
    return ''


def _row(when, or_display, cashier, item, d, approved_by, refund_state):
    return {
        'when': when,
        'or_display': or_display,
        'cashier': cashier,
        'item': item,
        'reason': d.reason,
        'reason_label': REASON_LABELS.get(d.reason, d.reason),
        'note': d.note,
        'amount': d.amount,
        'approved_by': approved_by,
        'refund_state': refund_state,
    }


def discount_rows(start, end, cashier_id=None, reason=None):
    """(rows, archive_unavailable). Each row is a dict, newest first."""
    made = sales_made(start, end)
    if cashier_id:
        made = made.filter(cashier_id=cashier_id)
    qs = SaleDiscount.objects.filter(sale__in=made.values('pk')).select_related(
        'sale', 'sale__cashier', 'sale_item__product', 'approved_by')
    if reason:
        qs = qs.filter(reason=reason)
    discounts = list(qs)
    refunded = set(Refund.objects.filter(
        sale_id__in={d.sale_id for d in discounts}).values_list('sale_id', flat=True))
    rows = []
    for d in discounts:
        s = d.sale
        rows.append(_row(
            s.created_at, s.or_display, s.cashier.username if s.cashier else '',
            d.sale_item.product.name if d.sale_item else 'Whole sale', d,
            d.approved_by.username if d.approved_by else '',
            _refund_state(s.status, s.pk in refunded)))

    archive_unavailable = False
    try:
        from archive.models import ArchivedRefund, ArchivedSaleDiscount
        arch = archived_sales_made(start, end)
        if cashier_id:
            arch = arch.filter(cashier_id=cashier_id)
        # A sale caught mid-move can be in both databases; list it once.
        arch = arch.exclude(pk__in=list(made.values_list('pk', flat=True)))
        aqs = ArchivedSaleDiscount.objects.filter(sale__in=arch.values('pk')).select_related(
            'sale', 'sale_item')
        if reason:
            aqs = aqs.filter(reason=reason)
        adiscounts = list(aqs)
        arefunded = set(ArchivedRefund.objects.filter(
            sale_id__in={d.sale_id for d in adiscounts}).values_list('sale_id', flat=True))
        for d in adiscounts:
            s = d.sale
            rows.append(_row(
                s.created_at, s.or_display, s.cashier_name,
                d.sale_item.product_name if d.sale_item else 'Whole sale', d,
                d.approved_by_name, _refund_state(s.status, s.pk in arefunded)))
    except DatabaseError:
        logger.exception('Archive database unavailable for the discounts report %s..%s', start, end)
        archive_unavailable = True

    rows.sort(key=lambda r: r['when'], reverse=True)
    return rows, archive_unavailable


def failed_attempts(start, end):
    """Failed manager-PIN tries between two local dates, newest first."""
    return list(DiscountPinAttempt.objects.filter(
        succeeded=False, created_at__date__gte=start, created_at__date__lte=end,
    ).select_related('cashier', 'manager').order_by('-created_at'))


def totals(rows):
    """(total, [(reason label, amount)], [(cashier, amount)]), biggest first."""
    by_reason, by_cashier, total = {}, {}, ZERO
    for r in rows:
        total += r['amount']
        by_reason[r['reason_label']] = by_reason.get(r['reason_label'], ZERO) + r['amount']
        by_cashier[r['cashier']] = by_cashier.get(r['cashier'], ZERO) + r['amount']

    def ordered(d):
        return sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))
    return total, ordered(by_reason), ordered(by_cashier)
