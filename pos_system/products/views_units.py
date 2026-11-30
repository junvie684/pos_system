"""Units page: add, edit and deactivate the extra ways to sell a product (case, sack...)."""
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required
from .forms import ProductUnitForm
from .models import Product, ProductUnit


def _render(request, product, form, editing=None):
    return render(request, 'products/units.html', {
        'product': product,
        'units': ProductUnit.objects.filter(product=product),
        'form': form,
        'editing': editing,
    })


def _save(form, product):
    with transaction.atomic():
        unit = form.save(commit=False)
        unit.product = product
        unit.save()
        if unit.for_receiving:
            ProductUnit.objects.filter(product=product).exclude(pk=unit.pk).update(for_receiving=False)
    return unit


@feature_required('can_access_products')
def units(request, pk):
    product = get_object_or_404(Product, pk=pk)
    form = ProductUnitForm(request.POST or None, product=product)
    if request.method == 'POST' and form.is_valid():
        unit = _save(form, product)
        messages.success(request, f'Added {unit.name}.')
        return redirect('products:units', pk=product.pk)
    return _render(request, product, form)


@feature_required('can_access_products')
def edit_unit(request, unit_pk):
    unit = get_object_or_404(ProductUnit.objects.select_related('product'), pk=unit_pk)
    product = unit.product
    form = ProductUnitForm(request.POST or None, instance=unit, product=product)
    if request.method == 'POST' and form.is_valid():
        _save(form, product)
        messages.success(request, f'Saved {unit.name}.')
        return redirect('products:units', pk=product.pk)
    return _render(request, product, form, editing=unit)


@feature_required('can_access_products')
@require_POST
def toggle_unit(request, unit_pk):
    unit = get_object_or_404(ProductUnit, pk=unit_pk)
    unit.is_active = not unit.is_active
    unit.save(update_fields=['is_active'])
    messages.success(request, f'{unit.name} {"reactivated" if unit.is_active else "deactivated"}.')
    return redirect('products:units', pk=unit.product_id)
