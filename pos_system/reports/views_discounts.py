import csv
from datetime import datetime

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.decorators import feature_required
from sales.models import REASONS, Sale

from .discounts import discount_rows, failed_attempts, totals


def _date(value, default):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return default


@feature_required('can_access_reports')
def discounts_report(request):
    today = timezone.localdate()
    start = _date(request.GET.get('from'), today)
    end = _date(request.GET.get('to'), today)
    if start > end:
        start, end = end, start
    cashier = request.GET.get('cashier', '')
    cashier_id = int(cashier) if cashier.isdigit() else None
    reason = request.GET.get('reason', '')
    if reason not in dict(REASONS):
        reason = ''

    rows, archive_unavailable = discount_rows(start, end, cashier_id, reason or None)

    if request.GET.get('export') == 'csv':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="discounts_{start}_{end}.csv"'
        w = csv.writer(resp)
        w.writerow(['Date', 'Time', 'OR', 'Cashier', 'Item', 'Reason', 'Note',
                    'Amount', 'Approved by', 'Refund'])
        for r in rows:
            when = timezone.localtime(r['when'])
            w.writerow([when.strftime('%Y-%m-%d'), when.strftime('%H:%M'), r['or_display'],
                        r['cashier'], r['item'], r['reason_label'], r['note'],
                        f"{r['amount']:.2f}", r['approved_by'], r['refund_state']])
        return resp

    total, by_reason, by_cashier = totals(rows)
    for r in rows:
        r['when'] = timezone.localtime(r['when'])
    cashier_ids = set(Sale.objects.values_list('cashier_id', flat=True))
    return render(request, 'reports/discounts.html', {
        'rows': rows, 'total': total, 'by_reason': by_reason, 'by_cashier': by_cashier,
        'attempts': failed_attempts(start, end),
        'archive_unavailable': archive_unavailable,
        'start': start.isoformat(), 'end': end.isoformat(),
        'selected_cashier': cashier, 'selected_reason': reason,
        'cashiers': User.objects.filter(pk__in=cashier_ids).order_by('username'),
        'reasons': REASONS,
    })
