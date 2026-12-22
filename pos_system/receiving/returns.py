"""Returns to supplier: create, mark deducted, cancel.

Lock order: Delivery -> SupplierReturn -> Product -> Batch.
Delivery and SupplierReturn rows are locked FOR NO KEY UPDATE (no_key=True):
inserting a PurchaseEvent takes FOR KEY SHARE on its Delivery through the FK
check, which a plain FOR UPDATE would block, inverting the lock order on
PostgreSQL. SQLite ignores the option.
"""
from decimal import ROUND_HALF_UP

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from batches.models import Batch
from batches.services import add_batch, take_from_batch
from products.models import Product
from .models import (Delivery, DeliveryLine, Replacement, ReturnLine, SupplierReturn, log_event,
                     returnable)
from .services import CENT, ReceivingError, _locked_products

REASONS = dict(SupplierReturn.REASON_CHOICES)


def _summary(ret, lines):
    reason = REASONS.get(ret.reason, ret.reason)
    items = ', '.join(f'{qty} {product.base_unit} {product.name}' for product, qty in lines)
    return f'{ret.label} · {reason} · {items}'[:200]


def _line_data(return_lines):
    return [[rl.pk, rl.product_id, rl.quantity, str(rl.unit_cost), str(rl.value)] for rl in return_lines]


def create_return(order, *, method, reason, note, quantities, user):
    note = (note or '').strip()
    with transaction.atomic():
        order = Delivery.all_objects.select_for_update(no_key=True).get(pk=order.pk)
        if order.status != Delivery.RECEIVED or order.voided_at is not None:
            raise ReceivingError({'__all__': ['Only a received purchase order can have returns.']})

        lines = {l.pk: l for l in DeliveryLine.all_objects.filter(delivery=order, quantity__gt=0)}
        wanted = {}
        for pk, qty in quantities.items():
            if pk not in lines:
                raise ReceivingError({'__all__': ['A line does not belong to this purchase order.']})
            if qty and qty > 0:
                wanted[pk] = qty
        if not wanted:
            raise ReceivingError({'__all__': ['Enter a quantity to return.']})

        if reason not in REASONS:
            raise ReceivingError({'reason': ['Give a reason.']})
        if method not in (SupplierReturn.DEDUCT, SupplierReturn.REPLACEMENT):
            raise ReceivingError({'method': ['Choose how the supplier makes this good.']})
        if reason == 'other' and not note:
            raise ReceivingError({'note': ['Say what was wrong.']})
        if len(note) > 200:
            raise ReceivingError({'note': ['Use 200 characters or fewer.']})

        products = _locked_products(order.tenant_id, [lines[pk].product_id for pk in wanted])
        batches = {b.delivery_line_id: b for b in
                   Batch.all_objects.select_for_update().filter(delivery_line_id__in=list(wanted))}

        errors = {}
        for pk, qty in wanted.items():
            line, product, key = lines[pk], products[lines[pk].product_id], f'line-{pk}-quantity'
            can = returnable(line)
            batch = batches.get(pk)
            if qty > can:
                errors[key] = [f'Only {can} {product.base_unit} of this line can still be returned.']
            elif batch is not None and qty > batch.quantity_remaining:
                errors[key] = [f"{product.name}: only {batch.quantity_remaining} left in this "
                               f"purchase order's batch."]
            elif batch is None and product.track_batches:
                errors[key] = [f"{product.name}: this purchase order's items aren't in a batch, "
                               f"so they can't be returned from here."]
            elif qty > product.stock:
                errors[key] = [f'{product.name}: only {product.stock} in stock.']
        if errors:
            raise ReceivingError(errors)

        ret = SupplierReturn.all_objects.create(
            tenant_id=order.tenant_id, order=order, method=method, reason=reason, note=note,
            status=SupplierReturn.DEDUCTING if method == SupplierReturn.DEDUCT else SupplierReturn.FOR_REPLACEMENT,
            created_by=user)
        made, summary = [], []
        for pk, qty in wanted.items():
            line, product, batch = lines[pk], products[lines[pk].product_id], batches.get(pk)
            unit_cost = line.cost_per_base
            made.append(ReturnLine.all_objects.create(
                tenant_id=order.tenant_id, supplier_return=ret, delivery_line=line, product=product,
                batch=batch, quantity=qty, unit_cost=unit_cost,
                value=(qty * unit_cost).quantize(CENT, rounding=ROUND_HALF_UP)))
            Product.all_objects.filter(pk=product.pk).update(stock=F('stock') - qty)
            if batch is not None:
                take_from_batch(batch, qty)
            summary.append((product, qty))
        log_event(order, 'return_created', user, note=_summary(ret, summary), supplier_return=ret,
                  lines=_line_data(made), reason=reason, method=method)
        return ret


def mark_deducted(ret, *, deducted_on, reference, user):
    reference = (reference or '').strip()
    with transaction.atomic():
        ret = SupplierReturn.all_objects.select_for_update(no_key=True).get(pk=ret.pk)
        if ret.status != SupplierReturn.DEDUCTING:
            raise ReceivingError({'__all__': ['Only a return that is still Deducting can be marked deducted.']})
        if deducted_on > timezone.localdate():
            raise ReceivingError({'deducted_on': ["The date can't be in the future."]})
        if len(reference) > 60:
            raise ReceivingError({'reference': ['Use 60 characters or fewer.']})
        ret.status = SupplierReturn.DEDUCTED
        ret.deducted_on, ret.deduct_reference = deducted_on, reference
        ret.deducted_by, ret.deducted_at = user, timezone.now()
        ret.save()
        return_lines = list(ReturnLine.all_objects.filter(supplier_return=ret))
        log_event(ret.order, 'return_deducted', user,
                  note=f'{ret.label} · {REASONS.get(ret.reason, ret.reason)} · deducted'
                       + (f' · {reference}' if reference else ''),
                  supplier_return=ret, reference=reference, reason=ret.reason,
                  lines=_line_data(return_lines))
        return ret


def cancel_return(ret, *, reason, user):
    reason = (reason or '').strip()
    if not reason:
        raise ReceivingError({'reason': ['Give a reason.']})
    if len(reason) > 200:
        raise ReceivingError({'reason': ['Use 200 characters or fewer.']})
    with transaction.atomic():
        ret = SupplierReturn.all_objects.select_for_update(no_key=True).get(pk=ret.pk)
        if ret.status not in SupplierReturn.OPEN:
            raise ReceivingError({'__all__': ['Only a return still Deducting or For replacement can be cancelled.']})
        return_lines = list(ReturnLine.all_objects.filter(supplier_return=ret).order_by('pk'))
        _locked_products(ret.tenant_id, [rl.product_id for rl in return_lines])
        if any(rl.batch_id for rl in return_lines):
            list(Batch.all_objects.select_for_update().filter(pk__in=[rl.batch_id for rl in return_lines if rl.batch_id]))
        for rl in return_lines:
            back = rl.remaining
            if back <= 0:
                continue
            Product.all_objects.filter(pk=rl.product_id).update(stock=F('stock') + back)
            if rl.batch_id:
                Batch.all_objects.filter(pk=rl.batch_id).update(quantity_remaining=F('quantity_remaining') + back)
        ret.status = SupplierReturn.CANCELLED
        ret.cancelled_at, ret.cancelled_by, ret.cancel_reason = timezone.now(), user, reason
        ret.save()
        log_event(ret.order, 'return_cancelled', user, note=f'{ret.label} · {reason}'[:200],
                  supplier_return=ret, reason=reason, lines=_line_data(return_lines))
        return ret


OWED_GONE = 'A replacement on this page was already recorded or cancelled. Open the page again.'


def open_replacement_lines(supplier):
    """Lines still owed a replacement by this supplier."""
    return (ReturnLine.all_objects
            .filter(supplier_return__order__supplier=supplier,
                    supplier_return__status=SupplierReturn.FOR_REPLACEMENT,
                    replaced_quantity__lt=F('quantity'))
            .select_related('supplier_return', 'product', 'delivery_line')
            .order_by('supplier_return__number', 'pk'))


def _apply_replacements(lines_by_pk, entries, *, received_on, user, came_with):
    """Record replacements for return lines. The returns and their products must already be
    locked. entries: {return line pk: (quantity, BatchDetails | None)}. Returns
    [[return line pk, quantity], ...]."""
    entries = {pk: (qty, details) for pk, (qty, details) in entries.items() if qty and qty > 0}
    for pk, (qty, _) in entries.items():
        if qty > lines_by_pk[pk].remaining:
            raise ReceivingError({f'owed-{pk}-quantity': [f'Only {lines_by_pk[pk].remaining} still owed.']})
    done, per_return = [], {}
    for pk, (qty, details) in entries.items():
        rl = lines_by_pk[pk]
        product = rl.product
        batch = None
        if product.track_batches:
            batch = add_batch(product, qty, source='replacement', received_on=received_on,
                              expiry_date=details.expiry_date if details else None,
                              batch_number=details.batch_number if details else '',
                              unit_cost=rl.unit_cost)
        Replacement.all_objects.create(
            tenant_id=rl.tenant_id, return_line=rl, quantity=qty, received_on=received_on,
            came_with=came_with, batch=batch, recorded_by=user)
        Product.all_objects.filter(pk=product.pk).update(stock=F('stock') + qty)
        rl.replaced_quantity += qty
        ReturnLine.all_objects.filter(pk=rl.pk).update(replaced_quantity=rl.replaced_quantity)
        done.append([pk, qty])
        per_return.setdefault(rl.supplier_return_id, (rl.supplier_return, []))[1].append(rl)
    for ret, got in per_return.values():
        full = not ReturnLine.all_objects.filter(supplier_return=ret,
                                                 replaced_quantity__lt=F('quantity')).exists()
        if full:
            ret.status = SupplierReturn.REPLACED
            ret.save(update_fields=['status'])
        items = ', '.join(f'{entries[rl.pk][0]} {rl.product.base_unit} {rl.product.name}' for rl in got)
        event = log_event(ret.order, 'return_replaced', user,
                  note=f'{ret.label} · replacement received · {items}'[:200], supplier_return=ret,
                  lines=[[rl.pk, rl.product_id, entries[rl.pk][0], str(rl.unit_cost),
                          str((entries[rl.pk][0] * rl.unit_cost).quantize(CENT, rounding=ROUND_HALF_UP))]
                         for rl in got],
                  came_with=came_with.pk if came_with else None, full=full)
        event.data['supplier_return'] = ret.pk   # log_event's own keyword is the FK
        event.save(update_fields=['data'])
    return done


def record_replacement(ret, *, entries, received_on, user):
    """A replacement that came on its own. entries: {return line pk: (quantity, BatchDetails | None)}."""
    with transaction.atomic():
        ret = SupplierReturn.all_objects.select_for_update(no_key=True).get(pk=ret.pk)
        if ret.status != SupplierReturn.FOR_REPLACEMENT:
            raise ReceivingError({'__all__': ['This return is not waiting for a replacement.']})
        if not any(qty and qty > 0 for qty, _ in entries.values()):
            raise ReceivingError({'__all__': ['Enter how many came.']})
        if received_on > timezone.localdate():
            raise ReceivingError({'received_on': ["The date can't be in the future."]})
        lines = {rl.pk: rl for rl in ReturnLine.all_objects.filter(supplier_return=ret)
                 .select_related('product', 'supplier_return').order_by('pk')}
        if any(pk not in lines for pk in entries):
            raise ReceivingError({'__all__': ['A line does not belong to this return.']})
        _locked_products(ret.tenant_id, [rl.product_id for rl in lines.values()])
        _apply_replacements(lines, entries, received_on=received_on, user=user, came_with=None)
        return SupplierReturn.all_objects.get(pk=ret.pk)
