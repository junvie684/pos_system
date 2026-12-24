"""Customer points: the store's settings, a customer's history and manager adjustments."""
import re

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import manager_or_admin_required, pos_login_required
from sales.models import Sale
from sales.receipts import receipts_on
from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant

from .models import ADJUSTMENT, Customer, PointsEntry
from .points import add_entry, balance

MAX_RATE = 100000
BAD_RATE = f'Pesos per point: enter a whole number from 1 to {MAX_RATE}.'


def _rate(raw):
    """The typed pesos per point as an int, or None if it isn't allowed."""
    text = raw.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 6):
        return None
    return int(text) if 1 <= int(text) <= MAX_RATE else None


@manager_or_admin_required
def points_settings(request):
    tenant = Tenant.objects.get(id=get_current_tenant_id())
    values = {'points_enabled': tenant.points_enabled, 'peso_per_point': tenant.peso_per_point}
    error = ''
    if request.method == 'POST':
        values = {'points_enabled': 'points_enabled' in request.POST,
                  'peso_per_point': request.POST.get('peso_per_point', '')}
        rate = _rate(values['peso_per_point'])
        if rate is None:
            error = BAD_RATE
        else:
            tenant.points_enabled, tenant.peso_per_point = values['points_enabled'], rate
            tenant.save(update_fields=['points_enabled', 'peso_per_point'])
            messages.success(request, 'Customer points settings saved.')
            return redirect('customers:points_settings')
    return render(request, 'customers/points_settings.html', {'values': values, 'error': error})


PER_PAGE = 50
MAX_ADJUSTMENT = 100000
MAX_REASON = PointsEntry._meta.get_field('reason').max_length
BAD_POINTS = f'Points: enter a whole number other than 0, from -{MAX_ADJUSTMENT} to {MAX_ADJUSTMENT}.'
BAD_REASON = 'Reason: say why the points are being adjusted.'


def _points_page(request, customer, values=None, errors=()):
    entries = PointsEntry.objects.filter(customer=customer)
    page = Paginator(entries, PER_PAGE).get_page(request.GET.get('page'))
    total = balance(customer)
    # Running balance: today's, less the entries on the pages before this one, then row by row.
    newer = entries[:max(page.start_index() - 1, 0)].aggregate(total=Sum('points'))['total'] or 0
    running = total - newer
    # A receipt link only while the sale is still here (not archived) and receipts are on.
    linked = set()
    if receipts_on(customer.tenant_id):
        linked = set(Sale.objects.filter(pk__in=[e.sale_id for e in page if e.sale_id])
                     .values_list('pk', flat=True))
    for entry in page:
        entry.balance_after = running
        running -= entry.points
        entry.has_receipt = entry.sale_id in linked
    return render(request, 'customers/customer_points.html', {
        'customer': customer, 'balance': total, 'entries': page,
        'values': values or {}, 'errors': errors,
        'max_reason': MAX_REASON,
    })


@pos_login_required
def customer_points(request, pk):
    return _points_page(request, get_object_or_404(Customer, pk=pk))


def _adjustment(raw):
    """The typed points as a signed int, or None if it isn't allowed."""
    text = raw.strip()
    if not re.fullmatch(r'[+-]?[0-9]{1,6}', text):
        return None
    value = int(text)
    return value if value and abs(value) <= MAX_ADJUSTMENT else None


@manager_or_admin_required
@require_POST
def adjust_points(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    values = {'points': request.POST.get('points', ''), 'reason': request.POST.get('reason', '')}
    points, reason = _adjustment(values['points']), values['reason'].strip()
    errors = []
    if points is None:
        errors.append(BAD_POINTS)
    if not reason or len(reason) > MAX_REASON:
        errors.append(BAD_REASON)
    if errors:
        return _points_page(request, customer, values, errors)
    with transaction.atomic():
        # The same lock checkout takes, so an adjustment and a claim can't interleave.
        customer = get_object_or_404(Customer.objects.select_for_update(no_key=True), pk=pk)
        add_entry(customer, points, ADJUSTMENT, user=request.user, reason=reason)
        new_balance = balance(customer)
    messages.success(request, f"Adjusted {customer.name}'s points by {points:+d}. New balance: {new_balance}.")
    return redirect('customers:customer_points', pk=pk)
