"""Counts: start one, count the shelf line by line, review and apply, or cancel."""
from datetime import datetime

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from products.models import Category, Product, ProductUnit
from receiving.forms import parse_pk
from .models import StockCount, StockCountLine
from .services import (
    StockError, apply_count, cancel_count, count_summaries, count_summary, record_count, start_count,
)


def _is_manager(user):
    return user.is_staff or user.is_superuser


def _ids(values):
    return [pk for pk in (parse_pk(v) for v in values) if pk]


@feature_required('can_access_stock')
def count_list(request):
    page_obj = Paginator(StockCount.objects.select_related('created_by'), 25).get_page(request.GET.get('page'))
    counts = list(page_obj.object_list)
    summaries = count_summaries(counts)
    for count in counts:
        count.summary = summaries[count.pk]
    return render(request, 'stock/count_list.html', {'counts': counts, 'page_obj': page_obj})


@feature_required('can_access_stock')
def start(request):
    errors, picked = [], {'categories': [], 'products': [], 'uncategorized': False, 'all': False, 'name': ''}
    if request.method == 'POST':
        picked = {
            'categories': _ids(request.POST.getlist('category')),
            'products': _ids(request.POST.getlist('product')),
            'uncategorized': request.POST.get('uncategorized') == '1',
            'all': request.POST.get('all') == '1',
            'name': request.POST.get('name', '').strip(),
        }
        try:
            count = start_count(category_ids=picked['categories'], uncategorized=picked['uncategorized'],
                                all_products=picked['all'], product_ids=picked['products'],
                                name=picked['name'], user=request.user)
        except StockError as exc:
            errors = [m for msgs in exc.errors.values() for m in msgs]
        else:
            return redirect('stock:count_detail', pk=count.pk)
    return render(request, 'stock/count_start.html', {
        'categories': Category.objects.order_by('name'),
        'picked': picked,
        'picked_products': Product.objects.filter(pk__in=picked['products']).order_by('name'),
        'errors': errors,
    })


@feature_required('can_access_stock')
def count_detail(request, pk):
    count = get_object_or_404(StockCount.objects.select_related('created_by', 'applied_by', 'cancelled_by'), pk=pk)
    lines = list(count.lines.select_related('product', 'counted_by'))
    # A case's barcode jumps to its product's line too.
    codes = {}
    for product_id, code in (ProductUnit.objects.filter(product__in=[line.product_id for line in lines],
                                                        is_active=True).exclude(barcode=None)
                             .exclude(barcode='').values_list('product_id', 'barcode')):
        codes.setdefault(product_id, []).append(code)
    for line in lines:
        line.unit_barcodes = ' '.join(codes.get(line.product_id, []))
    return render(request, 'stock/count_detail.html', {
        'count': count,
        'lines': lines,
        'summary': count_summary(count),
        'adjustments': count.adjustments.select_related('product') if count.status == 'applied' else [],
        'is_manager': _is_manager(request.user),
        'can_cancel': count.is_open and (_is_manager(request.user) or count.created_by_id == request.user.pk),
    })


@feature_required('can_access_stock')
@require_POST
def record_line(request, pk, line_pk):
    count = get_object_or_404(StockCount, pk=pk)
    line = get_object_or_404(StockCountLine, pk=line_pk, count=count)
    raw = request.POST.get('counted', '').strip()
    if raw == '':
        counted = None
    else:
        counted = parse_pk(raw)
        if counted is None:
            return JsonResponse({'success': False, 'errors': {'counted': ['Enter a whole number of 0 or more.']}})
    surplus_expiry = None
    raw_date = request.POST.get('surplus_expiry', '').strip()
    if raw_date:
        try:
            surplus_expiry = datetime.strptime(raw_date, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'success': False, 'errors': {'surplus_expiry': ['Enter a valid date.']}})
    try:
        line = record_count(line, counted=counted, user=request.user, surplus_expiry=surplus_expiry)
    except StockError as exc:
        return JsonResponse({'success': False, 'errors': exc.errors})
    summary = count_summary(count)
    return JsonResponse({
        'success': True,
        'line': {'id': line.pk, 'expected': line.expected, 'counted': line.counted, 'difference': line.difference,
                 'surplus_expiry': line.surplus_expiry.isoformat() if line.surplus_expiry else ''},
        'progress': {'counted': summary['counted'], 'total': summary['total']},
    })


@manager_or_admin_required
@feature_required('can_access_stock')
def review(request, pk):
    count = get_object_or_404(StockCount, pk=pk)
    if request.method == 'POST':
        try:
            adjustments = apply_count(count, user=request.user)
        except StockError as exc:
            messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
        else:
            messages.success(request, f'Count applied: {len(adjustments)} stock correction'
                                      f'{"s" if len(adjustments) != 1 else ""} made.')
        return redirect('stock:count_detail', pk=count.pk)

    lines = list(count.lines.select_related('product'))
    differences = [line for line in lines if line.is_counted and line.difference]
    for line in differences:
        cost = line.product.cost
        line.value = None if cost is None else abs(line.difference) * cost
    return render(request, 'stock/count_review.html', {
        'count': count,
        'differences': differences,
        'not_counted': sum(1 for line in lines if not line.is_counted),
        'summary': count_summary(count),
    })


@feature_required('can_access_stock')
@require_POST
def cancel(request, pk):
    count = get_object_or_404(StockCount, pk=pk)
    if not (_is_manager(request.user) or count.created_by_id == request.user.pk):
        messages.error(request, 'Only a manager or the person who started this count can cancel it.')
        return redirect('stock:count_detail', pk=count.pk)
    try:
        cancel_count(count, user=request.user)
    except StockError as exc:
        messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
    else:
        messages.success(request, 'Count cancelled. Stock was not changed.')
    return redirect('stock:count_detail', pk=count.pk)
