"""Archived sales are listed in Sales History; this reprints one's receipt."""
import logging

from django.contrib import messages
from django.db import DatabaseError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from accounts.decorators import pos_login_required
from customers.points import receipt_points
from tenants.models import Tenant

from sales.receipts import receipts_on
from sales.tax import receipt_tax

from .models import ArchivedSale

logger = logging.getLogger(__name__)


@pos_login_required
def archived_receipt(request, sale_id):
    """Receipt of an archived sale of the signed-in store (read-only copy)."""
    if not receipts_on(request.session.get('tenant_id')):
        raise Http404('Receipts are turned off for this store.')
    try:
        sale = get_object_or_404(ArchivedSale.objects.prefetch_related('items', 'refunds__items', 'discounts'), pk=sale_id)
    except DatabaseError:
        logger.exception('Archive database unavailable')
        messages.error(request, "The archive database isn't reachable right now.")
        return redirect('sales:sale_history')
    # Same split as the live receipt: a line's own discount, and the whole-sale ones.
    line_discounts, sale_discounts = {}, []
    for d in sale.discounts.all():
        if d.sale_item_id:
            line_discounts[d.sale_item_id] = d
        else:
            sale_discounts.append(d)
    for item in sale.items.all():
        item.line_discount = line_discounts.get(item.pk)
    tenant = Tenant.objects.filter(id=sale.tenant_id).first()
    return render(request, 'sales/receipt.html', {
        'sale': sale,
        'tenant': tenant,
        'sale_discounts': sale_discounts,
        'tax': receipt_tax(sale),
        'points': receipt_points(sale),
        'archived': True,
    })
