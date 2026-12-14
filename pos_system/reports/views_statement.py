import csv
import json
import re
from datetime import datetime

from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounts.decorators import feature_required
from tenants.models import Tenant

from .statement import (
    PRESET_LABELS, PRESETS, build_statement, figures, fmt, fmt_change, periods, range_text,
)


def _date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


@feature_required('can_access_reports')
def statement(request):
    today = timezone.localdate()
    (first, last), (prev_first, prev_last), preset = periods(
        request.GET.get('period', ''), today, _date(request.GET.get('from')), _date(request.GET.get('to')))

    cur, prev = figures(first, last), figures(prev_first, prev_last)
    lines = build_statement(cur, prev)
    cur_text, prev_text = range_text(first, last), range_text(prev_first, prev_last)
    store = Tenant.objects.filter(id=request.session.get('tenant_id')).values_list('name', flat=True).first()
    file_stem = re.sub(r'[\\/:*?"<>|]', '', f"{store or 'POS'} - Income statement - {first:%Y-%m-%d} to {last:%Y-%m-%d}")

    if request.GET.get('format') == 'csv':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{file_stem}.csv"'
        response.write('﻿')  # so Excel reads the peso sign
        writer = csv.writer(response)
        writer.writerow([f"{store or 'POS'} — Income statement"])
        writer.writerow([f'{cur_text} compared with {prev_text}'])
        writer.writerow([])
        writer.writerow(['Line', cur_text, prev_text, 'Change', 'Change %'])
        for line in lines:
            if line['kind'] is None:
                writer.writerow([line['label']])
                continue
            # Plain numbers, so the sheet can add them up; deductions are negative.
            writer.writerow([line['label'], *(_plain(line[k], line['kind']) for k in ('cur', 'prev', 'change')),
                             '' if line['change_pct'] is None else f"{line['change_pct']:.1f}"])
        return response

    for line in lines:
        line['cur_text'] = fmt(line['cur'], line['kind'])
        line['prev_text'] = fmt(line['prev'], line['kind'])
        line['change_text'], line['change_pct_text'] = fmt_change(line['change'], line['kind'], line['change_pct'])
        line['up'] = line['change'] is not None and line['change'] > 0
        line['down'] = line['change'] is not None and line['change'] < 0

    missing = cur['missing_units']
    return render(request, 'reports/statement.html', {
        'lines': lines,
        'presets': PRESETS,
        'preset': preset,
        'first': first, 'last': last, 'today': today,
        'cur_text': cur_text, 'prev_text': prev_text,
        'archive_unavailable': cur['archive_unavailable'] or prev['archive_unavailable'],
        'missing_cost': {'units': missing, 'sales': cur['missing_sales']} if missing else None,
        'csv_query': _csv_query(request, preset, first, last),
        'print_section': 'Income statement',
        'print_title': PRESET_LABELS[preset],
        'print_period': f'{cur_text} · compared with {prev_text}',
        'print_landscape': False,
        'print_filename_json': json.dumps(file_stem),
    })


def _plain(value, kind):
    if value is None:
        return ''
    return f'{value:.2f}' if kind in ('money', 'pct') else str(value)


def _csv_query(request, preset, first, last):
    if preset == 'custom':
        return f'period=custom&from={first:%Y-%m-%d}&to={last:%Y-%m-%d}&format=csv'
    return f'period={preset}&format=csv'
