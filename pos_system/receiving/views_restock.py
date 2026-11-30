"""Restock list: what needs reordering, grouped by supplier; print, CSV, start a delivery."""
import csv
from urllib.parse import urlencode

from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from accounts.decorators import feature_required
from .forms import parse_pk
from .models import Supplier
from .restock import restock_groups

CSV_HEADER = ['Supplier', 'Product', 'Barcode', 'Stock', 'Reorder level', 'Suggested order', 'Order quantity',
              'Order unit', 'Unit cost', 'Last delivery']


def _start_delivery_url(group):
    """New delivery for this supplier's restock items. Only the supplier goes in the
    link (New delivery works the group out again), so it stays short for any size."""
    return f"{reverse('receiving:new_delivery')}?{urlencode({'supplier': group['supplier'].pk, 'restock': 1})}"


@feature_required('can_access_receiving')
def restock_list(request):
    supplier_id = parse_pk(request.GET.get('supplier', ''))
    out_only = request.GET.get('out') == '1'
    groups = restock_groups(supplier_id=supplier_id, out_only=out_only)

    if request.GET.get('format') == 'csv':
        return _csv(groups)

    for group in groups:
        supplier = group['supplier']
        group['start_url'] = _start_delivery_url(group) if supplier and supplier.is_active else None
    query = request.GET.copy()
    query.pop('format', None)
    return render(request, 'receiving/restock_list.html', {
        'groups': groups,
        'item_count': sum(len(g['rows']) for g in groups),
        'suppliers': Supplier.objects.all(),
        'filters': {'supplier': supplier_id, 'out': out_only},
        'csv_query': (query.urlencode() + '&' if query else '') + 'format=csv',
    })


def _csv(groups):
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="restock-{timezone.localdate():%Y-%m-%d}.csv"'
    response.write('﻿')   # so Excel opens it as UTF-8
    writer = csv.writer(response)
    writer.writerow(CSV_HEADER)
    for group in groups:
        name = group['supplier'].name if group['supplier'] else ''
        for row in group['rows']:
            product = row['product']
            writer.writerow([
                name, product.name, product.barcode or '', row['stock'], row['level'], row['suggested'],
                row['order_quantity'], row['order_unit'].name if row['order_unit'] else product.base_unit,
                '' if row['unit_cost'] is None else f"{row['unit_cost']:.2f}",
                row['last_delivered_on'].isoformat() if row['last_delivered_on'] else '',
            ])
    return response
