"""
Every stock change this app makes: logging losses, voiding an adjustment, and
running a count. Each runs in one transaction with the product rows locked in pk
order, so a sale at the same moment can't lose an update.
"""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from products.models import Product
from .models import LOSS_REASONS, REASONS, StockAdjustment

ZERO = Decimal('0.00')
REASON_LABELS = dict(REASONS)


class StockError(Exception):
    """A request that can't be carried out. errors: {field: [message, ...]}."""
    def __init__(self, errors):
        super().__init__(errors)
        self.errors = errors


class VoidBlocked(Exception):
    """Voiding would push stock below zero. One message per product."""
    def __init__(self, messages):
        super().__init__(messages)
        self.messages = messages


def _locked_products(tenant_id, product_ids):
    return {p.pk: p for p in Product.all_objects.select_for_update()
            .filter(tenant_id=tenant_id, pk__in=product_ids).order_by('pk')}


# ─── Losses ──────────────────────────────────────────────────

def log_losses(*, lines, user):
    """Take lost stock off. lines: [(product, quantity >= 1, reason, note)], one per
    product. Refuses the whole entry if any line asks for more than is in stock."""
    if not lines:
        raise StockError({'__all__': ['Add at least one item.']})
    tenant_id = lines[0][0].tenant_id
    with transaction.atomic():
        products = _locked_products(tenant_id, [p.pk for p, _, _, _ in lines])
        errors = {}
        for i, (given, quantity, reason, _) in enumerate(lines):
            if reason not in LOSS_REASONS:
                errors[f'lines-{i}-reason'] = ['Choose a reason.']
            stock = products[given.pk].stock
            if quantity > stock:
                errors[f'lines-{i}-quantity'] = [f'Only {stock} in stock.']
        if errors:
            raise StockError(errors)

        rows = []
        for given, quantity, reason, note in lines:
            product = products[given.pk]
            rows.append(StockAdjustment.all_objects.create(
                tenant_id=tenant_id, product=product, quantity_change=-quantity, reason=reason,
                note=(note or '').strip()[:200], unit_cost=product.cost, recorded_by=user,
            ))
            product.stock -= quantity
            product.save(update_fields=['stock'])
    return rows


def void_adjustment(adjustment, *, user, reason):
    """Undo an adjustment's stock change and mark it voided."""
    reason = (reason or '').strip()
    if not reason:
        raise StockError({'reason': ['Give a reason.']})
    with transaction.atomic():
        # Re-read under lock: another tab may have voided it a moment ago.
        adjustment = StockAdjustment.all_objects.select_for_update().get(pk=adjustment.pk)
        if adjustment.voided_at is not None:
            raise StockError({'__all__': ['This entry is already voided.']})
        product = _locked_products(adjustment.tenant_id, [adjustment.product_id])[adjustment.product_id]
        new_stock = product.stock - adjustment.quantity_change
        if new_stock < 0:
            raise VoidBlocked([f"Can't void: {product.name}: only {product.stock} in stock, "
                               f"needs {adjustment.quantity_change}."])
        product.stock = new_stock
        product.save(update_fields=['stock'])
        adjustment.voided_at = timezone.now()
        adjustment.voided_by = user
        adjustment.void_reason = reason[:200]
        adjustment.save(update_fields=['voided_at', 'voided_by', 'void_reason'])


def loss_totals(adjustments):
    """Totals over non-voided adjustments. Lost (negative changes) and found (positive
    count corrections) are kept apart, never netted. Units without a cost are counted
    in uncosted_items and left out of the values."""
    by_reason = {code: {'reason': code, 'label': REASON_LABELS[code], 'items': 0, 'value': ZERO}
                 for code in (*LOSS_REASONS, 'count')}
    totals = {'lost_items': 0, 'lost_value': ZERO, 'found_items': 0, 'found_value': ZERO, 'uncosted_items': 0}
    for change, reason, cost in adjustments.filter(voided_at__isnull=True).values_list(
            'quantity_change', 'reason', 'unit_cost'):
        units = abs(change)
        value = ZERO if cost is None else units * cost
        if cost is None:
            totals['uncosted_items'] += units
        if change < 0:
            totals['lost_items'] += units
            totals['lost_value'] += value
            by_reason[reason]['items'] += units
            by_reason[reason]['value'] += value
        else:
            totals['found_items'] += units
            totals['found_value'] += value
    totals['by_reason'] = list(by_reason.values())
    return totals
