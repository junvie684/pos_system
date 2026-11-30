"""Units page: add, edit and deactivate the extra ways to sell a product (case, sack...),
and split its base unit."""
import logging

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required, manager_or_admin_required
from .forms import ProductUnitForm
from .models import BaseUnitChange, Product, ProductUnit
from .split import apply_split_to_archive, preview, split_base_unit, split_errors
from .units import UnitError

logger = logging.getLogger(__name__)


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


def _whole(text):
    text = (text or '').strip()
    return int(text) if text.isascii() and text.isdigit() else None


def _finish_archive(product):
    """Run the archive step of every split of `product` still waiting for it. True if all done."""
    try:
        for change in BaseUnitChange.all_objects.filter(product=product, archive_done=False).order_by('pk'):
            apply_split_to_archive(change)
    except Exception:
        logger.exception('Archive step of a base unit split failed (product %s)', product.pk)
        return False
    return True


@manager_or_admin_required
@feature_required('can_access_products')
def split_base_unit_view(request, pk):
    """GET: the form, and with new_base & factor a preview. POST: apply (or retry=1: the archive step)."""
    product = get_object_or_404(Product, pk=pk)
    units_url = redirect('products:units', pk=product.pk)
    if request.method == 'POST' and request.POST.get('retry'):
        if _finish_archive(product):
            messages.success(request, 'Archived sales updated.')
            return units_url
        return redirect('products:split_base_unit', pk=product.pk)

    data = request.POST if request.method == 'POST' else request.GET
    new_base = (data.get('new_base') or '').strip()
    factor_text = (data.get('factor') or '').strip()
    factor = _whole(factor_text)
    submitted = request.method == 'POST' or 'new_base' in data
    errors = split_errors(product, new_base, factor) if submitted else {}

    if request.method == 'POST' and not errors:
        try:
            split_base_unit(product, new_base=new_base, factor=factor, user=request.user)
        except UnitError as exc:
            errors = exc.errors
        else:
            if not _finish_archive(product):
                return redirect('products:split_base_unit', pk=product.pk)
            messages.success(request, f'{product.name} is now counted in {new_base}s.')
            return units_url

    return render(request, 'products/split_base_unit.html', {
        'product': product,
        'new_base': new_base,
        'factor': factor_text,
        'errors': errors,
        'page_errors': errors.get('__all__', []),
        'after': preview(product, new_base, factor) if submitted and not errors else None,
        'archive_pending': BaseUnitChange.all_objects.filter(product=product, archive_done=False).exists(),
    })
