import csv
from datetime import datetime

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.decorators import feature_required
from sales.models import REASONS, Sale

from .discounts import discount_rows, failed_attempts, totals


def _safe(text):
    """Stop spreadsheets running a cell as a formula."""
    text = str(text)
    return "'" + text if text[:1] in ('=', '+', '-', '@', chr(9), chr(13)) else text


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
            w.writerow([when.strftime('%Y-%m-%d'), when.strftime('%H:%M'), _safe(r['or_display']),
                        _safe(r['cashier']), _safe(r['item']), _safe(r['reason_label']), _safe(r['note']),
                        f"{r['amount']:.2f}", _safe(r['approved_by']), _safe(r['refund_state'])])
        return resp

    total, by_reason, by_cashier = totals(rows)
    for r in rows:
        r['when'] = timezone.localtime(r['when'])
    cashier_ids = Sale.objects.order_by().values_list('cashier_id', flat=True).distinct()
    return render(request, 'reports/discounts.html', {
        'rows': rows, 'total': total, 'by_reason': by_reason, 'by_cashier': by_cashier,
        'attempts': failed_attempts(start, end),
        'archive_unavailable': archive_unavailable,
        'start': start.isoformat(), 'end': end.isoformat(),
        'selected_cashier': cashier, 'selected_reason': reason,
        'cashiers': User.objects.filter(pk__in=cashier_ids).order_by('username'),
        'reasons': REASONS,
    })
