"""Saves the product import's ready rows: all of them, or none."""
import logging

from django.db import IntegrityError, transaction

from tenants.middleware import get_current_tenant_id

from .forms import ProductForm, ProductUnitForm
from .images import images_on
from .import_check import _PACK_COLUMNS, _PRODUCT_COLUMNS, _form_reasons
from .models import Category
from .saving import save_product_form


logger = logging.getLogger(__name__)


class ImportSaveError(Exception):
    """Nothing was imported; str() is the reason."""


def import_rows(result):
    """Call inside the store's tenant context. Returns (products, categories) created."""
    try:
        with transaction.atomic():
            categories, new_count = _categories(result.new_categories)
            ready = result.ready
            photos = images_on(get_current_tenant_id())
            for row in ready:
                _save_row(row, categories, photos)
    # Handled outside the atomic block, so the rollback has already happened.
    except ImportSaveError:
        raise
    except IntegrityError as exc:
        logger.exception('Product import rolled back by a database constraint')
        raise ImportSaveError('another product or barcode changed while importing') from exc
    except Exception as exc:
        logger.exception('Product import failed while saving')
        raise ImportSaveError('something went wrong while saving') from exc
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


def _save_row(row, categories, photos):
    category = categories[row.category_name.lower()] if row.category_name else ''
    # Checked again: the store may have changed since the file was checked.
    form = ProductForm(data=row.product_data | {'category': category}, images_on=photos)
    _require_valid(form, _PRODUCT_COLUMNS, row)
    product = save_product_form(form)
    if row.pack_data:
        pack = ProductUnitForm(data=row.pack_data, product=product)
        _require_valid(pack, _PACK_COLUMNS, row)
        unit = pack.save(commit=False)      # for_receiving is off: no sibling to update
        unit.product = product
        unit.save()


def _require_valid(form, columns, row):
    """Names the sheet's column headings, as the check's reasons do."""
    if not form.is_valid():
        raise ImportSaveError(f'row {row.number}: {"; ".join(_form_reasons(form, columns))}')
