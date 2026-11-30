"""Receiving pages: record a delivery, list and view deliveries, void one."""
from datetime import datetime
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from products.models import Product
from .forms import DeliveryForm, parse_lines, parse_pk
from .models import Delivery, DeliveryLine, Supplier
from .services import ReceivingError, VoidBlocked, receive_delivery, void_delivery

PRODUCT_SEARCH_LIMIT = 20


def _money(value):
    return '' if value is None else f'{value:.2f}'


def _product_payload(product):
    return {
        'id': product.pk,
        'name': product.name,
        'barcode': product.barcode or '',
        'price': _money(product.price),
        'cost': _money(product.cost),
        'stock': product.stock,
    }


MAX_PREFILL_ITEMS = 200


def _prefill_lines(raw):
    """Lines handed over by the restock list as 'pid:qty,pid:qty'. Anything that isn't
    an active product of this store with a quantity of 1 or more is dropped, and so
    is a repeat of a product already listed. Nothing is saved here."""
    wanted = []
    for item in raw.split(',')[:MAX_PREFILL_ITEMS]:
        pid, _, qty = item.partition(':')
        pid, qty = parse_pk(pid), parse_pk(qty)
        if pid and qty and pid not in {p for p, _ in wanted}:
            wanted.append((pid, qty))
    products = Product.objects.filter(is_active=True).in_bulk([pid for pid, _ in wanted])
    return [{**_product_payload(products[pid]), 'quantity': qty} for pid, qty in wanted if pid in products]


def _restock_lines(supplier_id):
    """Every item on this supplier's restock list, at its suggested quantity."""
    from .restock import restock_groups
    return [{**_product_payload(row['product']), 'quantity': row['suggested']}
            for group in restock_groups(supplier_id=supplier_id) for row in group['rows']]


@feature_required('can_access_receiving')
@require_GET
def product_lookup(request):
    """`?barcode=` is an exact match; `?q=` searches name and barcode. Active products only.
    Unlike the sale screen's lookup this returns cost, so it sits behind Receiving."""
    barcode = request.GET.get('barcode', '').strip()
    query = request.GET.get('q', '').strip()
    products = Product.objects.filter(is_active=True)
    if barcode:
        products = products.filter(barcode=barcode)[:1]
    elif query:
        products = (products.filter(Q(name__icontains=query) | Q(barcode__icontains=query))
                    .order_by('name')[:PRODUCT_SEARCH_LIMIT])
    else:
        products = []
    return JsonResponse({'products': [_product_payload(p) for p in products]})


@feature_required('can_access_receiving')
def new_delivery(request):
    if request.method != 'POST':
        suppliers = Supplier.objects.filter(is_active=True)
        supplier_id = parse_pk(request.GET.get('supplier', ''))
        return render(request, 'receiving/new_delivery.html', {
            'form': DeliveryForm(),
            'suppliers': suppliers,
            'selected_supplier': supplier_id if supplier_id and suppliers.filter(pk=supplier_id).exists() else None,
            'initial_lines': (_restock_lines(supplier_id) if request.GET.get('restock') == '1' and supplier_id
                              else _prefill_lines(request.GET.get('items', ''))),
            'is_manager': request.user.is_staff or request.user.is_superuser,
        })

    form = DeliveryForm(request.POST)
    lines, errors = parse_lines(request.POST)
    if not form.is_valid():
        errors.update({field: list(msgs) for field, msgs in form.errors.items()})
    if errors:
        return JsonResponse({'success': False, 'errors': errors})

    data = form.cleaned_data
    try:
        delivery = receive_delivery(
            supplier=data['supplier'], delivered_on=data['delivered_on'],
            receipt_number=data['receipt_number'].strip(), notes=data['notes'].strip(),
            lines=lines, user=request.user,
        )
    except ReceivingError as exc:
        return JsonResponse({'success': False, 'errors': exc.errors})
    return JsonResponse({'success': True,
                         'redirect': reverse('receiving:delivery_detail', args=[delivery.pk])})


def _parse_date(raw):
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date() if raw else None
    except ValueError:
        return None




@feature_required('can_access_receiving')
def delivery_list(request):
    filters = {
        'supplier': parse_pk(request.GET.get('supplier', '')),
        'product': parse_pk(request.GET.get('product', '')),
        'date_from': _parse_date(request.GET.get('date_from', '')),
        'date_to': _parse_date(request.GET.get('date_to', '')),
    }
    deliveries = Delivery.objects.select_related('supplier', 'recorded_by')
    if filters['supplier']:
        deliveries = deliveries.filter(supplier_id=filters['supplier'])
    if filters['product']:
        # A subquery, so the totals below still count every line of the delivery.
        deliveries = deliveries.filter(pk__in=DeliveryLine.objects.filter(product_id=filters['product'])
                                       .values('delivery_id'))
    if filters['date_from']:
        deliveries = deliveries.filter(delivered_on__gte=filters['date_from'])
    if filters['date_to']:
        deliveries = deliveries.filter(delivered_on__lte=filters['date_to'])
    deliveries = deliveries.annotate(
        item_count=Count('lines'),
        total=Sum(F('lines__quantity') * F('lines__unit_cost'),
                  output_field=DecimalField(max_digits=14, decimal_places=2)),
    ).order_by(*Delivery._meta.ordering)   # Meta ordering is dropped once a query aggregates

    page_obj = Paginator(deliveries, 25).get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    return render(request, 'receiving/delivery_list.html', {
        'deliveries': page_obj.object_list,
        'page_obj': page_obj,
        'page_query': query.urlencode(),
        'filters': filters,
        'raw': request.GET,
        'suppliers': Supplier.objects.all(),
        'filter_product': Product.objects.filter(pk=filters['product']).first() if filters['product'] else None,
    })


@feature_required('can_access_receiving')
def delivery_detail(request, pk):
    delivery = get_object_or_404(Delivery.objects.select_related('supplier', 'recorded_by', 'voided_by'), pk=pk)
    lines = list(delivery.lines.select_related('product'))
    return render(request, 'receiving/delivery_detail.html', {
        'delivery': delivery,
        'lines': lines,
        'total': sum((line.line_total for line in lines), Decimal('0.00')),
        'cost_increases': [line for line in lines
                           if line.previous_cost is not None and line.unit_cost > line.previous_cost],
        'can_void': (request.user.is_staff or request.user.is_superuser) and not delivery.is_voided,
        'can_edit_products': getattr(getattr(request.user, 'profile', None), 'can_access_products', False),
    })


@manager_or_admin_required
@require_POST
def void(request, pk):
    delivery = get_object_or_404(Delivery, pk=pk)
    try:
        void_delivery(delivery, user=request.user, reason=request.POST.get('reason', ''))
    except VoidBlocked as exc:
        messages.error(request, ' '.join(exc.messages + ['Fix the stock by hand instead.']))
    except ReceivingError as exc:
        messages.error(request, ' '.join(m for msgs in exc.errors.values() for m in msgs))
    else:
        messages.success(request, 'Delivery voided. Its items were taken back off stock.')
    return redirect('receiving:delivery_detail', pk=delivery.pk)
