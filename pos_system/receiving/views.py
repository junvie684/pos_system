"""Receiving pages: record a delivery, list and view deliveries, void one."""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, F, Q, Sum
from django.http import JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from products.forms import ProductForm
from products.models import Category, Product, ProductUnit
from products.units import unit_payloads
from products.views import _cost_text, _save_product
from .forms import DeliveryForm, parse_batch_details, parse_lines, parse_pk
from .models import Delivery, DeliveryLine, Supplier
from .services import ReceivingError, VoidBlocked, receive_delivery, void_delivery

PRODUCT_SEARCH_LIMIT = 20


def _money(value):
    return '' if value is None else f'{value:.2f}'


def _cents(value):
    return value.quantize(Decimal('0.01'), ROUND_HALF_UP)


def _active_units(products):
    """{product id: [active ProductUnit]} for these products, in one query."""
    units = {}
    for unit in ProductUnit.objects.filter(product__in=products, is_active=True):
        units.setdefault(unit.product_id, []).append(unit)
    return units


def _product_payloads(products):
    """What the New delivery screen needs per product. cost is per base unit, kept at
    its stored precision; receiving_unit is the unit id to default the line to."""
    products = list(products)
    by_product = _active_units(products)
    payloads = []
    for product in products:
        units = by_product.get(product.pk, [])
        receiving = next((u for u in units if u.for_receiving), None)
        payloads.append({
            'id': product.pk,
            'name': product.name,
            'barcode': product.barcode or '',
            'price': _money(product.price),
            'cost': '' if product.cost is None else _cost_text(product.cost),
            'stock': product.stock,
            'track_batches': product.track_batches,
            'base_unit': product.base_unit,
            'units': unit_payloads(product, units),
            'receiving_unit': receiving.pk if receiving else None,
        })
    return payloads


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
    quantities = dict(wanted)
    # The quantity is in base units, so the line starts on the base unit.
    return [{**payload, 'quantity': quantities[payload['id']], 'unit': None}
            for payload in _product_payloads(products[pid] for pid, _ in wanted if pid in products)]


def _restock_lines(supplier_id):
    """Every item on this supplier's restock list, at its suggested quantity, in the
    unit it is ordered in."""
    from .restock import restock_groups
    rows = [row for group in restock_groups(supplier_id=supplier_id) for row in group['rows']]
    payloads = _product_payloads(row['product'] for row in rows)
    return [{**payload, 'quantity': row['order_quantity'],
             'unit': row['order_unit'].pk if row['order_unit'] else None}
            for payload, row in zip(payloads, rows)]


@feature_required('can_access_receiving')
@require_GET
def product_lookup(request):
    """`?barcode=` is an exact match; `?q=` searches name and barcode. Active products only.
    A unit's barcode (a case) finds its product, with scan_unit set to that unit's id so the
    screen starts the line on it. Unlike the sale screen's lookup this returns cost, so it
    sits behind Receiving."""
    barcode = request.GET.get('barcode', '').strip()
    query = request.GET.get('q', '').strip()
    products = Product.objects.filter(is_active=True)
    scan_unit = None
    if barcode:
        hits = list(products.filter(barcode=barcode)[:1])
        if not hits:
            unit = (ProductUnit.objects.filter(barcode=barcode, is_active=True, product__in=products)
                    .select_related('product').first())
            if unit:
                hits, scan_unit = [unit.product], unit.pk
        products = hits
    elif query:
        products = (products.filter(Q(name__icontains=query) | Q(barcode__icontains=query))
                    .order_by('name')[:PRODUCT_SEARCH_LIMIT])
    else:
        products = []
    payloads = _product_payloads(products)
    if scan_unit:
        payloads[0]['scan_unit'] = scan_unit
    return JsonResponse({'products': payloads})


def _can_quick_add(user):
    """Managers and admins with Products access can add a product from the New delivery modal."""
    return (user.is_staff or user.is_superuser) and getattr(getattr(user, 'profile', None), 'can_access_products', False)


QUICK_ADD_FIELDS = ('name', 'category', 'price', 'barcode', 'base_unit')


@feature_required('can_access_receiving')
@require_POST
def quick_add_product(request):
    """Add a product from the New delivery modal, through the Products form and its checks
    (duplicate barcode, price...). Only what receiving needs: cost and stock come from the
    delivery line when the delivery is saved, so it starts with no cost and no stock.
    Answers with the product as the delivery screen's lookup gives it."""
    if not _can_quick_add(request.user):
        return JsonResponse({'success': False, 'errors': {'__all__': [{'message': "You can't add products."}]}},
                            status=403)
    data = {k: request.POST.get(k, '') for k in QUICK_ADD_FIELDS}
    data.update(stock='0', cost='', reorder_level='', reorder_quantity='', expiring_soon_days='')
    if request.POST.get('track_batches'):
        data['track_batches'] = 'on'
    form = ProductForm(data)
    if not form.is_valid():
        return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
    product = _save_product(form)
    return JsonResponse({'success': True, 'product': _product_payloads([product])[0]})


@feature_required('can_access_receiving')
def new_delivery(request):
    if request.method != 'POST':
        # The form lives in a modal on the Deliveries page: open it there, prefilled.
        return _render_delivery_list(request, QueryDict(), _new_delivery_context(request, opened=True))

    form = DeliveryForm(request.POST)
    lines, errors = parse_lines(request.POST)
    batch_details = {}
    if lines:
        batch_details, batch_errors = parse_batch_details(request.POST, lines)
        errors.update(batch_errors)
    if not form.is_valid():
        errors.update({field: list(msgs) for field, msgs in form.errors.items()})
    if errors:
        return JsonResponse({'success': False, 'errors': errors})

    data = form.cleaned_data
    try:
        delivery = receive_delivery(
            supplier=data['supplier'], delivered_on=data['delivered_on'],
            receipt_number=data['receipt_number'].strip(), notes=data['notes'].strip(),
            lines=lines, user=request.user, batch_details=batch_details,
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




def _new_delivery_context(request, opened=False):
    """What the New delivery modal needs. Opened from a link, the link's supplier and
    items (or the supplier's restock list) prefill it."""
    suppliers = Supplier.objects.filter(is_active=True)
    supplier_id = parse_pk(request.GET.get('supplier', '')) if opened else None
    return {
        'suppliers_for_new': suppliers,
        'selected_supplier': supplier_id if supplier_id and suppliers.filter(pk=supplier_id).exists() else None,
        'initial_lines': ((_restock_lines(supplier_id) if request.GET.get('restock') == '1' and supplier_id
                           else _prefill_lines(request.GET.get('items', ''))) if opened else []),
        'is_manager': request.user.is_staff or request.user.is_superuser,
        'can_quick_add': _can_quick_add(request.user),
        'categories': Category.objects.all() if _can_quick_add(request.user) else [],
        'open_new_delivery': opened,
    }


@feature_required('can_access_receiving')
def delivery_list(request):
    return _render_delivery_list(request, request.GET, _new_delivery_context(request))


def _render_delivery_list(request, params, extra):
    filters = {
        'supplier': parse_pk(params.get('supplier', '')),
        'product': parse_pk(params.get('product', '')),
        'date_from': _parse_date(params.get('date_from', '')),
        'date_to': _parse_date(params.get('date_to', '')),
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

    page_obj = Paginator(deliveries, 25).get_page(params.get('page'))
    query = params.copy()
    query.pop('page', None)
    return render(request, 'receiving/delivery_list.html', {
        'deliveries': page_obj.object_list,
        'page_obj': page_obj,
        'page_query': query.urlencode(),
        'filters': filters,
        'raw': params,
        'suppliers': Supplier.objects.all(),
        'filter_product': Product.objects.filter(pk=filters['product']).first() if filters['product'] else None,
        **extra,
    })


@feature_required('can_access_receiving')
def delivery_detail(request, pk):
    delivery = get_object_or_404(Delivery.objects.select_related('supplier', 'recorded_by', 'voided_by'), pk=pk)
    lines = list(delivery.lines.select_related('product', 'batch'))
    return render(request, 'receiving/delivery_detail.html', {
        'delivery': delivery,
        'lines': lines,
        'total': sum((line.line_total for line in lines), Decimal('0.00')),
        # Compared as shown (2 dp): 10.4167 -> 10.42 is no visible rise.
        'cost_increases': [line for line in lines if line.previous_cost is not None
                           and _cents(line.cost_per_base) > _cents(line.previous_cost)],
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
