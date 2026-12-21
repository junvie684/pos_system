"""Returns to supplier: create, mark deducted, cancel.

Lock order: Delivery -> SupplierReturn -> Product -> Batch.
"""
from decimal import ROUND_HALF_UP

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from batches.models import Batch
from batches.services import take_from_batch
from products.models import Product
from .models import Delivery, DeliveryLine, ReturnLine, SupplierReturn, log_event, returnable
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
        order = Delivery.all_objects.select_for_update().get(pk=order.pk)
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
                errors[key] = [f"{product.name}: this purchase order's batch is gone, "
                               f"so it can't be returned from here."]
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
        ret = SupplierReturn.all_objects.select_for_update().get(pk=ret.pk)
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
        ret = SupplierReturn.all_objects.select_for_update().get(pk=ret.pk)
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
