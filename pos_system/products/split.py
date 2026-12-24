"""Split a product's base unit (kilo -> ½ kilo, factor n): rescale its numbers and history.

The main database changes in one transaction; the archive database gets the same xn as a
second, retryable step (apply_split_to_archive), since it can't share the transaction.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import DatabaseError, transaction
from django.db.models import F

from archive.models import ArchivedRefundItem, ArchivedSaleItem
from archive.routers import ARCHIVE_DB
from batches.models import AdjustmentBatch, Batch, SaleItemBatch
from receiving.models import DeliveryLine, Replacement, ReturnLine
from sales.models import RefundItem, Sale, SaleItem
from stock.models import StockAdjustment, StockCountLine

from .forms import MAX_FACTOR
from .models import BaseUnitChange, Product, ProductUnit
from .units import UnitError

OPEN_COUNT = '{product} is on the open count "{count}". Apply or cancel it first.'
ARCHIVE_DOWN = "The archive can't be reached; nothing was changed. Try again later."
CENT, TEN_THOUSANDTH = Decimal('0.01'), Decimal('0.0001')


def _times(value, n):
    return None if value is None else value * n


def _divided(value, n, places):
    return None if value is None else (value / n).quantize(places, ROUND_HALF_UP)


def _divide_each(rows, field, n):
    """rows.<field> / n to 4 dp, half up, row by row (None stays None)."""
    for row in rows.exclude(**{f'{field}__isnull': True}).only('pk', field):
        setattr(row, field, _divided(getattr(row, field), n, TEN_THOUSANDTH))
        row.save(update_fields=[field])


def split_errors(product, new_base, factor):
    """{field: [message]} for a split of `product` into `new_base` x `factor`; {} if allowed.
    `factor` is an int, or None when what was typed isn't a whole number."""
    errors = {}
    new_base = (new_base or '').strip()
    if not new_base:
        errors['new_base'] = ['Enter the new base unit.']
    elif len(new_base) > 30:
        errors['new_base'] = ['Use 30 characters or fewer.']
    elif new_base.lower() == product.base_unit.lower():
        errors['new_base'] = [f'That is already the base unit ({product.base_unit}).']
    elif ProductUnit.all_objects.filter(product=product, name__iexact=new_base).exists():
        errors['new_base'] = ['This product already has a unit with that name.']
    if factor is None or not 2 <= factor <= MAX_FACTOR:
        errors['factor'] = [f'Enter a whole number from 2 to {MAX_FACTOR}.']
    else:
        biggest = ProductUnit.all_objects.filter(product=product).order_by('-factor').first()
        if biggest and biggest.factor * factor > MAX_FACTOR:
            errors['factor'] = [f'Too big: 1 {biggest.name} would hold {biggest.factor * factor} '
                                f'{new_base or "new unit"}s, and a unit can hold at most {MAX_FACTOR}.']
    line = (StockCountLine.all_objects.filter(product=product, count__status='open')
            .select_related('count').first())
    if line:
        errors['__all__'] = [OPEN_COUNT.format(product=product.name, count=line.count.name)]
    return errors


def preview(product, new_base, factor):
    """The product's numbers after the split, for the confirmation page."""
    return {
        'stock': product.stock * factor,
        'price': _divided(product.price, factor, CENT),
        'cost': _divided(product.cost, factor, TEN_THOUSANDTH),
        'reorder_level': _times(product.reorder_level, factor),
        'reorder_quantity': _times(product.reorder_quantity, factor),
        'units': [(u, u.factor * factor) for u in ProductUnit.all_objects.filter(product=product)],
    }


def split_base_unit(product, *, new_base, factor, user):
    """Make `new_base` (1/factor of the old base) the product's base unit. Raises UnitError."""
    new_base = (new_base or '').strip()
    with transaction.atomic():
        # Lock the product's sales (by pk), then the product: the same Sale -> Product order
        # as refunds, held-sale completion and the archive job, so none of them deadlock with
        # us, and the archive job can't copy unscaled lines between our archive-id read and
        # our commit. of=('self',) leaves the SaleItem rows unlocked.
        list(Sale.all_objects.select_for_update(of=('self',))
             .filter(tenant_id=product.tenant_id,
                     pk__in=SaleItem.all_objects.filter(product_id=product.pk).values('sale_id'))
             .order_by('pk').values_list('pk', flat=True))
        product = Product.all_objects.select_for_update().get(pk=product.pk)
        errors = split_errors(product, new_base, factor)
        if errors:
            raise UnitError(errors)
        n, tenant_id = factor, product.tenant_id
        old_base, old_price, barcode = product.base_unit, product.price, product.barcode
        after = preview(product, new_base, n)

        product.stock = after['stock']
        product.price = after['price']
        product.cost = after['cost']
        product.reorder_level = after['reorder_level']
        product.reorder_quantity = after['reorder_quantity']
        product.base_unit = new_base
        product.barcode = None
        # Its points price was for one of the old, bigger unit.
        product.is_freebie = False
        product.freebie_points = None
        # Saved before the new unit exists, so the barcode is only ever on one of them.
        product.save()

        mine = {'tenant_id': tenant_id, 'product': product}
        ProductUnit.all_objects.filter(**mine).update(factor=F('factor') * n)
        old_unit = ProductUnit.all_objects.create(tenant_id=tenant_id, product=product, name=old_base,
                                                  factor=n, price=old_price, barcode=barcode)
        # Lines in the old base now name the unit it became (so a held sale resumes as kilos).
        for model in (SaleItem, DeliveryLine):
            model.all_objects.filter(**mine, unit__isnull=True, unit_factor=1).update(
                unit=old_unit, unit_name=old_base)
        SaleItem.all_objects.filter(**mine).update(
            unit_factor=F('unit_factor') * n, base_quantity=F('base_quantity') * n)
        RefundItem.all_objects.filter(tenant_id=tenant_id, sale_item__product=product).update(
            base_quantity=F('base_quantity') * n)
        DeliveryLine.all_objects.filter(**mine).update(unit_factor=F('unit_factor') * n)
        # Returns to supplier: pieces x n, cost / n, so each line's value stays the same.
        ReturnLine.all_objects.filter(**mine).update(
            quantity=F('quantity') * n, replaced_quantity=F('replaced_quantity') * n)
        _divide_each(ReturnLine.all_objects.filter(**mine), 'unit_cost', n)
        Replacement.all_objects.filter(tenant_id=tenant_id, return_line__product=product).update(
            quantity=F('quantity') * n)
        StockAdjustment.all_objects.filter(**mine).update(quantity_change=F('quantity_change') * n)
        # Per-base costs in history follow the base, so their money (qty x cost) stays the same.
        _divide_each(StockAdjustment.all_objects.filter(**mine), 'unit_cost', n)
        _divide_each(DeliveryLine.all_objects.filter(**mine), 'previous_cost', n)
        StockCountLine.all_objects.filter(**mine).update(
            expected=F('expected') * n, counted=F('counted') * n)
        # Batches (kept even while tracking is off) and the rows that point at them: pieces x n,
        # cost per base unit / n, so stock still equals the batches' sum.
        Batch.all_objects.filter(**mine).update(
            quantity_received=F('quantity_received') * n, quantity_remaining=F('quantity_remaining') * n)
        _divide_each(Batch.all_objects.filter(**mine), 'unit_cost', n)
        SaleItemBatch.all_objects.filter(tenant_id=tenant_id, sale_item__product=product).update(
            base_quantity=F('base_quantity') * n, refunded_quantity=F('refunded_quantity') * n)
        AdjustmentBatch.all_objects.filter(tenant_id=tenant_id, adjustment__product=product).update(
            base_quantity=F('base_quantity') * n)

        # Read last, just before commit: archive rows already there now hold old-base
        # numbers; anything archived later is copied from the rows scaled above.
        archived = {'tenant_id': tenant_id, 'product_id': product.pk}
        try:
            item_ids = sorted(ArchivedSaleItem.all_objects.using(ARCHIVE_DB)
                              .filter(**archived).values_list('pk', flat=True))
            refund_item_ids = sorted(ArchivedRefundItem.all_objects.using(ARCHIVE_DB)
                                     .filter(**archived).values_list('pk', flat=True))
        except DatabaseError:
            raise UnitError({'__all__': [ARCHIVE_DOWN]})  # rolls the whole split back
        return BaseUnitChange.all_objects.create(
            tenant_id=tenant_id, product=product, old_base=old_base, new_base=new_base,
            factor=n, changed_by=user, archived_item_ids=item_ids, archived_refund_item_ids=refund_item_ids,
        )


def apply_split_to_archive(change):
    """Scale the archived rows `change` recorded by its factor, once. Returns rows updated."""
    with transaction.atomic():
        change = BaseUnitChange.all_objects.select_for_update().get(pk=change.pk)
        if change.archive_done:
            return 0
        n = change.factor
        with transaction.atomic(using=ARCHIVE_DB):
            updated = ArchivedSaleItem.all_objects.filter(pk__in=change.archived_item_ids).update(
                unit_factor=F('unit_factor') * n, base_quantity=F('base_quantity') * n)
            updated += ArchivedRefundItem.all_objects.filter(pk__in=change.archived_refund_item_ids).update(
                base_quantity=F('base_quantity') * n)
            # Saved inside the archive transaction: only if the main commit failed right after
            # the archive commit (a tiny window) could a retry scale these rows twice.
            change.archive_done = True
            change.save(update_fields=['archive_done'])
    return updated
