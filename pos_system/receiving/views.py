"""Receiving pages: record a delivery, look up products for it."""
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.decorators import feature_required
from products.models import Product
from .forms import DeliveryForm, parse_lines
from .models import Delivery, Supplier
from .services import ReceivingError, receive_delivery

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
        return render(request, 'receiving/new_delivery.html', {
            'form': DeliveryForm(),
            'suppliers': Supplier.objects.filter(is_active=True),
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


@feature_required('can_access_receiving')
def delivery_list(request):
    return render(request, 'receiving/delivery_list.html', {'deliveries': Delivery.objects.all()[:25]})


@feature_required('can_access_receiving')
def delivery_detail(request, pk):
    return render(request, 'receiving/delivery_detail.html', {'delivery': get_object_or_404(Delivery, pk=pk)})
