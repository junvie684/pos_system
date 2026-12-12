"""Losses: log damaged/expired/missing stock, see the history and totals, void."""
from datetime import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from products.models import Product, ProductUnit
from receiving.forms import parse_pk
from batches.models import Batch
from batches.services import sell_order
from .forms import parse_loss_batches, parse_loss_lines
from .models import LOSS_REASONS, REASONS, StockAdjustment
from .services import StockError, VoidBlocked, countable_products, log_losses, loss_totals, void_adjustment

PRODUCT_SEARCH_LIMIT = 20


def _money(value):
    return '' if value is None else f'{value:.2f}'


def _parse_date(raw):
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date() if raw else None
    except ValueError:
        return None


def _product_payload(p):
    """What the Log loss screen needs about a product; a tracked one lists its batches,
    soonest expiry first (expired ones therefore first), with stock left."""
    today = timezone.localdate()
    batches = []
    if p.track_batches:
        batches = [{
            'id': b.pk, 'number': b.batch_number,
            'expiry': b.expiry_date.isoformat() if b.expiry_date else '',
            'remaining': b.quantity_remaining,
            'expired': b.expiry_date is not None and b.expiry_date <= today,
        } for b in sell_order(Batch.objects.filter(product=p, quantity_remaining__gt=0))]
    return {
        'id': p.pk, 'name': p.name, 'barcode': p.barcode or '', 'stock': p.stock,
        'cost': _money(p.cost), 'is_active': p.is_active,
        'track_batches': p.track_batches, 'batches': batches,
    }


@feature_required('can_access_stock')
@require_GET
def product_lookup(request):
    """`?barcode=` exact, `?q=` name/barcode. Active products plus inactive ones
    that still have stock, so discontinued items can be written off and counted.
    An active unit's barcode (a case) finds its active product; the loss is still
    entered in base units."""
    barcode = request.GET.get('barcode', '').strip()
    query = request.GET.get('q', '').strip()
    products = countable_products()
    if barcode:
        hits = list(products.filter(barcode=barcode)[:1])
        if not hits:
            unit = (ProductUnit.objects.filter(barcode=barcode, is_active=True,
                                               product__in=products.filter(is_active=True))
                    .select_related('product').first())
            hits = [unit.product] if unit else []
        products = hits
    elif query:
        products = (products.filter(Q(name__icontains=query) | Q(barcode__icontains=query))
                    .order_by('name')[:PRODUCT_SEARCH_LIMIT])
    else:
        products = []
    return JsonResponse({'products': [_product_payload(p) for p in products]})


def _prefill(params):
    """`?product=&batch=&reason=` (the Expiring page's "Log as expired"): the line to start
    with, for that batch's full remaining quantity. None when it doesn't name a real batch."""
    product = countable_products().filter(pk=parse_pk(params.get('product', ''))).first()
    batch = (Batch.objects.filter(pk=parse_pk(params.get('batch', '')), product=product,
                                  quantity_remaining__gt=0).first() if product else None)
    if product is None or batch is None or not product.track_batches:
        return None
    reason = params.get('reason', '')
    return {'product': _product_payload(product), 'batch_id': batch.pk, 'quantity': batch.quantity_remaining,
            'reason': reason if reason in LOSS_REASONS else ''}


@feature_required('can_access_stock')
def log_loss(request):
    if request.method != 'POST':
        return render(request, 'stock/log_loss.html', {
            'reasons': [(code, label) for code, label in REASONS if code in LOSS_REASONS],
            'prefill': _prefill(request.GET),
        })
    lines, errors = parse_loss_lines(request.POST)
    batches = {}
    if not errors:
        batches, errors = parse_loss_batches(request.POST, lines)
    if errors:
        return JsonResponse({'success': False, 'errors': errors})
    try:
        rows = log_losses(lines=lines, user=request.user, batches=batches)
    except StockError as exc:
        return JsonResponse({'success': False, 'errors': exc.errors})
    units = sum(-row.quantity_change for row in rows)
    messages.success(request, f'Logged {units} item{"s" if units != 1 else ""} as lost.')
    return JsonResponse({'success': True, 'redirect': reverse('stock:loss_list')})


@feature_required('can_access_stock')
def loss_list(request):
    reason = request.GET.get('reason', '')
    filters = {
        'reason': reason if reason in dict(REASONS) or reason == 'losses' else '',
        'product': parse_pk(request.GET.get('product', '')),
        'date_from': _parse_date(request.GET.get('date_from', '')),
        'date_to': _parse_date(request.GET.get('date_to', '')),
    }
    adjustments = StockAdjustment.objects.select_related(
        'product', 'recorded_by', 'voided_by', 'count').prefetch_related('batch_pieces__batch')
    if filters['reason'] == 'losses':
        adjustments = adjustments.filter(reason__in=LOSS_REASONS)
    elif filters['reason']:
        adjustments = adjustments.filter(reason=filters['reason'])
    if filters['product']:
        adjustments = adjustments.filter(product_id=filters['product'])
    if filters['date_from']:
        adjustments = adjustments.filter(recorded_at__date__gte=filters['date_from'])
    if filters['date_to']:
        adjustments = adjustments.filter(recorded_at__date__lte=filters['date_to'])

    page_obj = Paginator(adjustments, 25).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    return render(request, 'stock/loss_list.html', {
        'adjustments': page_obj.object_list,
        'page_obj': page_obj,
        'page_query': query.urlencode(),
        'totals': loss_totals(adjustments),
        'filters': filters,
        'raw': request.GET,
        'reasons': REASONS,
        'filter_product': Product.objects.filter(pk=filters['product']).first() if filters['product'] else None,
        'can_void': request.user.is_staff or request.user.is_superuser,
    })


@manager_or_admin_required
@feature_required('can_access_stock')
@require_POST
def void(request, pk):
    adjustment = get_object_or_404(StockAdjustment, pk=pk)
    try:
        void_adjustment(adjustment, user=request.user, reason=request.POST.get('reason', ''))
    except VoidBlocked as exc:
        messages.error(request, ' '.join(exc.messages + ['Fix the stock by hand instead.']))
    except StockError as exc:
        messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
    else:
        messages.success(request, 'Entry voided. Its stock change was undone.')
    return redirect('stock:loss_list')
