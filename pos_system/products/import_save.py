"""Saves the product import's ready rows: all of them, or none."""
from django.db import transaction

from .forms import ProductForm, ProductUnitForm
from .models import Category
from .saving import save_product_form


class ImportSaveError(Exception):
    """Nothing was imported; str() is the reason."""


def import_rows(result):
    """Call inside the store's tenant context. Returns (products, categories) created."""
    try:
        with transaction.atomic():
            categories, new_count = _categories(result.new_categories)
            ready = result.ready
            for row in ready:
                _save_row(row, categories)
    except Exception as exc:
        # Raised outside the atomic block, so the rollback has already happened.
        raise ImportSaveError(str(exc)) from exc
    return len(ready), new_count


def _categories(new_names):
    """(lower-cased name -> pk, how many were created)."""
    categories = {name.strip().lower(): pk
                  for pk, name in Category.objects.values_list('pk', 'name')}
    created = 0
    for name in new_names:
        # One may have been added by hand since the file was checked.
        if name.lower() not in categories:
            categories[name.lower()] = Category.objects.create(name=name).pk
            created += 1
    return categories, created


def _save_row(row, categories):
    category = categories[row.category_name.lower()] if row.category_name else ''
    # Checked again: the store may have changed since the file was checked.
    form = ProductForm(data=row.product_data | {'category': category})
    _require_valid(form, row)
    product = save_product_form(form)
    if row.pack_data:
        pack = ProductUnitForm(data=row.pack_data, product=product)
        _require_valid(pack, row)
        unit = pack.save(commit=False)      # for_receiving is off: no sibling to update
        unit.product = product
        unit.save()


def _require_valid(form, row):
    if not form.is_valid():
        errors = '; '.join(f'{field}: {" ".join(messages)}' for field, messages in form.errors.items())
        raise ImportSaveError(f'row {row.number}: {errors}')
