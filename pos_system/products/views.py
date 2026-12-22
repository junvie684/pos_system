from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Max
from django.db.models import Count, Q
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from .models import Product, Category
from .forms import ProductForm
from .images import images_on
from tenants.middleware import get_current_tenant_id
from .units import format_stock
from batches.queries import sellable_expression
from batches import services as batch_services
from batches.models import Batch
from batches.services import BatchEditError
from batches.switching import sync_after_save
from .stock_levels import level_expression
from django.core.paginator import Paginator
from django.contrib import messages
from accounts.decorators import feature_required



@feature_required('can_access_products')
def product_list(request):
    search = request.GET.get('q', '')
    show_inactive = request.GET.get('show_inactive') == '1'

    if show_inactive:
        products = Product.objects.filter(is_active=False).select_related('category').order_by('name')
    else:
        products = Product.objects.filter(is_active=True).select_related('category').order_by('name')

    if search:
        products = products.filter(
            Q(name__icontains=search) |
            Q(category__name__icontains=search)
        )

    # Stock filter chips
    stock_filter = request.GET.get('stock', '')
    # Low = at or below each product's own reorder level (blank level: 5).
    # Stock here is sellable stock: expired pieces of a batch-tracked product don't count.
    products = products.annotate(sellable=sellable_expression())
    low_level = Q(sellable__lte=level_expression())
    low_count = products.filter(low_level, sellable__gt=0).count()
    out_count = products.filter(sellable=0).count()
    all_count = products.count()
    if stock_filter == 'attention':
        products = products.filter(low_level)
    elif stock_filter == 'low':
        products = products.filter(low_level, sellable__gt=0)
    elif stock_filter == 'out':
        products = products.filter(sellable=0)
    else:
        stock_filter = ''

    max_stock = Product.objects.filter(is_active=True).aggregate(m=Max('stock'))['m'] or 1

    paginator = Paginator(products, 25)
    page_obj = paginator.get_page(request.GET.get('page'))
    categories = Category.objects.order_by('name')

    # Sales figures across every product. Revenue and profit are report
    # figures, so only users with Reports access see them. The period is
    # remembered for the session, so searching and paging keep it.
    overview = None
    if getattr(getattr(request.user, 'profile', None), 'can_access_reports', False):
        from .figures import DEFAULT_PERIOD, PERIODS, figures_by_product, period_dates
        period = request.GET.get('period') or request.session.get('products_period', DEFAULT_PERIOD)
        if period not in PERIODS:
            period = DEFAULT_PERIOD
        request.session['products_period'] = period
        start, end = period_dates(period)
        overview = {'fig': figures(start, end, include_archive=True), 'period': period,
                    'periods': list(PERIODS.items()), 'start': start, 'end': end,
                    'label': PERIODS[period]}
        # The table's Gross profit column: the same period, for this page's products.
        per_product = figures_by_product(start, end, list(page_obj), include_archive=True)
        for p in page_obj:
            p.fig = per_product[p.pk]

    return render(request, 'products/product_list.html', {
        'products': page_obj,
        'page_obj': page_obj,
        'search': search,
        'categories': categories,
        'show_inactive': show_inactive,
        'stock_filter': stock_filter,
        'low_count': low_count,
        'out_count': out_count,
        'all_count': all_count,
        'max_stock': max_stock,
        'overview': overview,
        'images_on': images_on(get_current_tenant_id()),
    })


def _save_product(form):
    """Save the product form and keep a tracked product's batches equal to its stock, in one
    transaction with the product row locked (so a sale at the same moment can't slip between)."""
    with transaction.atomic():
        before = None
        if form.instance.pk:
            before = Product.all_objects.select_for_update().get(pk=form.instance.pk)
        product = form.save()
        sync_after_save(
            product, was_tracked=bool(before and before.track_batches), old_stock=before.stock if before else 0,
            expiry_date=form.cleaned_data.get('opening_expiry'),
            batch_number=(form.cleaned_data.get('opening_batch_number') or '').strip())
    return product


def _product_json(product, form):
    return {
        'pk': product.pk,
        'name': product.name,
        'category': product.category.name if product.category else None,
        'category_id': product.category.pk if product.category else None,
        'price': f'{product.price:.2f}',
        'cost': '' if product.cost is None else _cost_text(product.cost),
        'stock': product.stock,
        'sellable': product.sellable_stock,
        'expired_stock': product.expired_stock,
        'track_batches': product.track_batches,
        'expiring_soon_days': '' if product.expiring_soon_days is None else product.expiring_soon_days,
        'stock_text': format_stock(product),
        'base_unit': product.base_unit,
        'reorder_level': '' if product.reorder_level is None else product.reorder_level,
        'reorder_quantity': '' if product.reorder_quantity is None else product.reorder_quantity,
        'effective_level': product.effective_reorder_level,
        'barcode': product.barcode or '',
        'is_active': product.is_active,
        'image': product.image.url if form.images_on and product.image else '',
    }


@feature_required('can_access_products')
def add_product(request):
    if request.method == 'POST':
        form = ProductForm(request.POST, request.FILES)
        if form.is_valid():
            product = _save_product(form)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': True, 'product': _product_json(product, form)})
            messages.success(request, 'Product added successfully.')
            return redirect('products:product_list')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
        messages.error(request, 'Failed to add product.')
        return redirect('products:product_list')
    return redirect('products:product_list')


def _cost_text(cost):
    """Cost at its stored precision, but never fewer than 2 decimals (32.50, 10.4167)."""
    cost = cost.normalize()
    if cost.as_tuple().exponent > -2:
        cost = cost.quantize(Decimal('0.01'))
    return format(cost, 'f')


STALE_EDIT_MESSAGE = ("This product's stock or cost changed since you opened it (a purchase order received or a sale). "
                      "Reload and try again.")


def _changed_since_opened(product, data):
    """True when the edit form says it was opened with a different stock or cost
    than the product has now, e.g. a delivery was saved meanwhile. Saving would
    write the old numbers back over it. Forms that don't send the originals skip this."""
    if 'original_stock' in data and data['original_stock'].strip() != str(product.stock):
        return True
    if 'original_cost' in data:
        raw = data['original_cost'].strip()
        try:
            opened_with = Decimal(raw) if raw else None
        except InvalidOperation:
            return True
        if opened_with != product.cost:
            return True
    return False


@feature_required('can_access_products')
def edit_product(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == 'POST':
        if _changed_since_opened(product, request.POST):
            return JsonResponse({'success': False, 'errors': {'__all__': [
                {'message': STALE_EDIT_MESSAGE, 'code': 'stale'}]}})
        form = ProductForm(request.POST, request.FILES, instance=product)
        if form.is_valid():
            _save_product(form)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return JsonResponse({'success': True, 'product': _product_json(product, form)})
            messages.success(request, 'Product updated successfully.')
            return redirect('products:product_list')
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
        messages.error(request, 'Failed to update product.')
        return redirect('products:product_list')
    return redirect('products:product_list')


@feature_required('can_access_products')
def delete_product(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == 'POST':
        name = product.name
        product.is_active = False  # ← SOFT DELETE: DEACTIVATE INSTEAD
        product.save()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'name': name})
        messages.success(request, f'Product "{name}" deactivated.')
        return redirect('products:product_list')
    return redirect('products:product_list')

@feature_required('can_access_products')
def reactivate_product(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == 'POST':
        product.is_active = True
        product.save()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': True, 'name': product.name})
        messages.success(request, f'Product "{product.name}" reactivated.')
        return redirect('products:product_list')
    return redirect('products:product_list')


# ─── Categories ──────────────────────────────────────────────
@feature_required('can_access_categories')
def category_list(request):
    categories = Category.objects.annotate(product_count=Count('product')).order_by('name')
    return render(request, 'products/category_list.html', {'categories': categories})


@feature_required('can_access_categories')
def add_category(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if not name:
            return JsonResponse({'ok': False, 'error': 'Category name is required.'})
        cat, created = Category.objects.get_or_create(name=name)
        if created:
            return JsonResponse({'ok': True, 'id': cat.pk, 'name': cat.name})
        return JsonResponse({'ok': False, 'error': 'Category already exists.'})
    return JsonResponse({'ok': False, 'error': 'Invalid request.'})


@feature_required('can_access_categories')
def edit_category(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if not name:
            return JsonResponse({'ok': False, 'error': 'Category name is required.'})
        category.name = name
        category.save()
        return JsonResponse({'ok': True, 'id': category.pk, 'name': category.name})
    return JsonResponse({'ok': False, 'error': 'Invalid request.'})


@feature_required('can_access_categories')
def delete_category(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        name = category.name
        category.delete()
        return JsonResponse({'ok': True, 'name': name})
    return JsonResponse({'ok': False, 'error': 'Invalid request.'})


# ─── Product Sale History ───────────────

import csv
from datetime import datetime, timedelta
from decimal import Decimal
from django.db.models import Sum, Count, F, Q
from django.db.models.functions import TruncDate, TruncMonth
from django.shortcuts import render, redirect, get_object_or_404

from django.http import JsonResponse, HttpResponse
from django.core.paginator import Paginator
from django.contrib import messages
from accounts.decorators import feature_required
from .figures import figures
from .models import Product, Category
from .forms import ProductForm

from receiving.models import Delivery, DeliveryLine
from receiving.services import LATEST_FIRST
from sales.money import line_net
from stock.models import StockAdjustment
from sales.models import SaleItem


@feature_required('can_access_stock')
def edit_batch(request, pk):
    """POST batch_number and expiry_date (blank = no date) for one batch. JSON {success, errors}."""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'errors': {'__all__': ['POST only.']}}, status=405)
    batch = get_object_or_404(Batch, pk=pk)
    raw_date = request.POST.get('expiry_date', '').strip()
    try:
        expiry = datetime.strptime(raw_date, '%Y-%m-%d').date() if raw_date else None
    except ValueError:
        return JsonResponse({'success': False, 'errors': {'expiry_date': ['Enter a valid date.']}})
    try:
        batch = batch_services.edit_batch(batch, user=request.user, batch_number=request.POST.get('batch_number', ''),
                                          expiry_date=expiry,
                                          allow_expired_date=request.user.is_staff or request.user.is_superuser)
    except BatchEditError as exc:
        return JsonResponse({'success': False, 'errors': {'__all__': [str(exc)]}})
    return JsonResponse({'success': True, 'batch': {
        'id': batch.pk, 'number': batch.batch_number, 'expiry': batch.expiry_date.isoformat() if batch.expiry_date else '',
        'expired': batch.is_expired}})


@feature_required('can_access_products')
def product_sales_history(request, product_id):
    product = get_object_or_404(Product, pk=product_id)

    # --- Date range filter ---
    today = datetime.now().date()
    default_from = today - timedelta(days=30)

    date_from_str = request.GET.get('date_from')
    date_to_str = request.GET.get('date_to')
    group_by = request.GET.get('group_by', 'daily')  # 'daily' or 'monthly'

    try:
        date_from = datetime.strptime(date_from_str, '%Y-%m-%d').date() if date_from_str else default_from
    except ValueError:
        date_from = default_from

    try:
        date_to = datetime.strptime(date_to_str, '%Y-%m-%d').date() if date_to_str else today
    except ValueError:
        date_to = today

    # Base queryset
    items = SaleItem.objects.filter(
        product=product,
        sale__status='completed',
        sale__created_at__date__gte=date_from,
        sale__created_at__date__lte=date_to
    )

    # Group by date
    if group_by == 'monthly':
        history = items.annotate(
            period=TruncMonth('sale__created_at')
        ).values('period').annotate(
            units_sold=Sum('base_quantity'),
            revenue=Sum(line_net()),
            transactions=Count('sale', distinct=True)
        ).order_by('period')

        for entry in history:
            entry['label'] = entry['period'].strftime('%b %Y')
    else:
        history = items.annotate(
            period=TruncDate('sale__created_at')
        ).values('period').annotate(
            units_sold=Sum('base_quantity'),
            revenue=Sum(line_net()),
            transactions=Count('sale', distinct=True)
        ).order_by('period')

        for entry in history:
            entry['label'] = entry['period'].strftime('%b %d, %Y')

    # Calculate averages per row, and each period's bar height for the chart
    for entry in history:
        entry['avg_per_sale'] = entry['units_sold'] / entry['transactions'] if entry['transactions'] > 0 else 0
    peak_units = max((entry['units_sold'] or 0 for entry in history), default=0) or 1
    for entry in history:
        entry['pct'] = round((entry['units_sold'] or 0) / peak_units * 100, 1)

    # Totals
    totals = items.aggregate(
        total_units=Sum('base_quantity'),
        total_revenue=Sum(line_net()),
        total_transactions=Count('sale', distinct=True)
    )

    # Calculate total average
    totals['avg_per_sale'] = totals['total_units'] / totals['total_transactions'] if totals[
                                                                                         'total_transactions'] > 0 else 0

    # Cost (COGS) and gross profit, by the rules in figures.py. Main database
    # only, like the chart and table on this page.
    fig = figures(date_from, date_to, product=product)
    totals.update(total_cost=fig.total_cost, cost_note=fig.cost_note,
                  gross_profit=fig.gross_profit, gross_profit_abs=fig.gross_profit_abs,
                  margin=fig.margin, profit_note=fig.profit_note)

    # --- CSV Export ---
    if request.GET.get('export') == 'csv':
        response = HttpResponse(content_type='text/csv')
        response[
            'Content-Disposition'] = f'attachment; filename="product_history_{product.id}_{date_from}_{date_to}.csv"'
        writer = csv.writer(response)
        writer.writerow(['Period', 'Units Sold', 'Revenue', 'Transactions', 'Avg per Sale'])
        for entry in history:
            writer.writerow([
                entry['label'],
                entry['units_sold'],
                entry['revenue'],
                entry['transactions'],
                round(entry['avg_per_sale'], 1)
            ])
        writer.writerow([])
        writer.writerow([
            'TOTAL',
            totals['total_units'],
            totals['total_revenue'],
            totals['total_transactions'],
            round(totals['avg_per_sale'], 1)
        ])
        if totals['total_cost'] is not None:
            writer.writerow([])
            writer.writerow(['Total cost (COGS)', f"{totals['total_cost']:.2f}", totals['cost_note']])
            writer.writerow(['Gross profit', f"{totals['gross_profit']:.2f}",
                             '' if totals['margin'] is None else f"{totals['margin']}% margin",
                             totals['profit_note']])
        return response

    return render(request, 'products/product_history.html', {
        'product': product,
        'history': history,
        'totals': totals,
        'date_from': date_from.strftime('%Y-%m-%d'),
        'date_to': date_to.strftime('%Y-%m-%d'),
        'group_by': group_by,
        'has_data': len(history) > 0,
        'no_chart': len(history) == 0,
        'fig': fig,
        'deliveries': (DeliveryLine.objects.filter(product=product, quantity__gt=0,
                                                    delivery__status__in=[Delivery.RECEIVED, Delivery.VOIDED])
                       .select_related('delivery__supplier')
                       .order_by(*LATEST_FIRST)[:20]),
        'batches': sorted(Batch.objects.filter(product=product),
                          key=lambda b: (b.quantity_remaining == 0, b.expiry_date is None, b.expiry_date or b.received_on, b.pk)),
        'can_edit_batches': request.user.profile.can_access_stock,
        'adjustments': StockAdjustment.objects.filter(product=product).select_related('recorded_by')[:20],
        'unit_changes': product.base_unit_changes.select_related('changed_by'),
    })