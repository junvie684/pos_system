"""
Every stock change this app makes: logging losses, voiding an adjustment, and
running a count. Each runs in one transaction with the product rows locked in pk
order, so a sale at the same moment can't lose an update.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from batches.models import AdjustmentBatch, Batch
from batches.services import add_batch, settle_difference, take_from_batch, take_soonest
from products.models import Category, Product
from .models import LOSS_REASONS, REASONS, StockAdjustment, StockCount, StockCountLine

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

def log_losses(*, lines, user, batches=None):
    """Take lost stock off. lines: [(product, quantity >= 1, reason, note)], one per
    product. Refuses the whole entry if any line asks for more than is in stock.
    batches: {product pk: Batch} the loss is taken from, for tracked products; without
    one, a tracked product's loss comes off the soonest-expiring batch(es)."""
    batches = batches or {}
    if not lines:
        raise StockError({'__all__': ['Add at least one item.']})
    tenant_id = lines[0][0].tenant_id
    with transaction.atomic():
        products = _locked_products(tenant_id, [p.pk for p, _, _, _ in lines])
        errors = {}
        for i, (given, quantity, reason, _) in enumerate(lines):
            if reason not in LOSS_REASONS:
                errors[f'lines-{i}-reason'] = ['Choose a reason.']
            product = products[given.pk]
            chosen = batches.get(given.pk) if product.track_batches else None
            if chosen is not None:
                chosen = Batch.all_objects.select_for_update().get(pk=chosen.pk)
                if chosen.product_id != product.pk:
                    errors[f'lines-{i}-batch'] = ['Choose a batch of this product.']
                elif quantity > chosen.quantity_remaining:
                    errors[f'lines-{i}-quantity'] = [f'Only {chosen.quantity_remaining} in this batch.']
                continue
            if quantity > product.stock:
                errors[f'lines-{i}-quantity'] = [f'Only {product.stock} in stock.']
        if errors:
            raise StockError(errors)

        rows = []
        for given, quantity, reason, note in lines:
            product = products[given.pk]
            row = StockAdjustment.all_objects.create(
                tenant_id=tenant_id, product=product, quantity_change=-quantity, reason=reason,
                note=(note or '').strip()[:200], unit_cost=product.cost, recorded_by=user,
            )
            rows.append(row)
            product.stock -= quantity
            product.save(update_fields=['stock'])
            if product.track_batches:
                if given.pk in batches:
                    take_from_batch(batches[given.pk], quantity)
                    pieces = [(batches[given.pk], quantity)]
                else:
                    pieces = take_soonest(product, quantity)
                AdjustmentBatch.all_objects.bulk_create([
                    AdjustmentBatch(tenant_id=tenant_id, adjustment=row, batch=b, base_quantity=-n)
                    for b, n in pieces])
    return rows


def _undo_batches(adjustment, product):
    """Reverse an adjustment's change in the batches it touched. Blocks (VoidBlocked) when a
    batch no longer holds enough to take back a surplus; nothing is changed in that case."""
    pieces = list(AdjustmentBatch.all_objects.filter(adjustment=adjustment).order_by('pk'))
    if not pieces:
        # Made before the product was tracked: put a loss back as a new undated batch, take a surplus off the soonest.
        if adjustment.quantity_change < 0:
            add_batch(product, -adjustment.quantity_change, source='adjustment', received_on=timezone.localdate())
        else:
            take_soonest(product, adjustment.quantity_change)
        return
    locked = {b.pk: b for b in Batch.all_objects.select_for_update()
              .filter(pk__in=[p.batch_id for p in pieces]).order_by('pk')}
    problems = []
    for p in pieces:
        batch = locked[p.batch_id]
        if batch.quantity_remaining - p.base_quantity < 0:
            problems.append(f"Can't void: {product.name}: batch {batch.batch_number or batch.pk} has only "
                            f"{batch.quantity_remaining}, needs {p.base_quantity}.")
    if problems:
        raise VoidBlocked(problems)
    for p in pieces:
        batch = locked[p.batch_id]
        batch.quantity_remaining -= p.base_quantity
        batch.save(update_fields=['quantity_remaining'])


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
        if product.track_batches:
            _undo_batches(adjustment, product)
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


# ─── Counts ──────────────────────────────────────────────────

def countable_products():
    """Products a count or loss can be about: active ones, plus inactive ones that
    still have stock (discontinued items are often the expired or damaged ones).
    Scoped to the current store."""
    return Product.objects.filter(Q(is_active=True) | Q(stock__gt=0))


def _not_open(count):
    return StockError({'__all__': [f'This count is already {count.status}.']})


def _default_name(category_ids, uncategorized, all_products, product_ids):
    if all_products:
        labels = ['All products']
    else:
        labels = list(Category.objects.filter(pk__in=category_ids).order_by('name')
                      .values_list('name', flat=True))
        if uncategorized:
            labels.append('Uncategorized')
        if product_ids:
            labels.append('Selected products')
    return f'Count – {", ".join(labels)} – {timezone.localdate():%b %d, %Y}'


def start_count(*, category_ids, uncategorized, all_products, product_ids, name, user):
    """Open a count over the chosen section(s). Refused if the selection is empty or
    any product is already on another open count."""
    category_ids, product_ids = list(category_ids), list(product_ids)
    if not (all_products or uncategorized or category_ids or product_ids):
        raise StockError({'__all__': ['Choose at least one category or product.']})

    products = countable_products()
    if not all_products:
        chosen = Q(pk__in=product_ids) | Q(category_id__in=category_ids)
        if uncategorized:
            chosen |= Q(category__isnull=True)
        products = products.filter(chosen)

    with transaction.atomic():
        products = list(products.select_for_update().order_by('pk'))
        if not products:
            raise StockError({'__all__': ['No products to count in that selection.']})
        clashes = list(StockCountLine.objects.filter(count__status='open', product__in=products)
                       .select_related('count').order_by('count_id', 'pk'))
        if clashes:
            n = len({line.product_id for line in clashes})
            raise StockError({'__all__': [f'{n} of these products are already on the open count '
                                          f'"{clashes[0].count.name}".']})

        name = (name or '').strip() or _default_name(category_ids, uncategorized, all_products, product_ids)
        count = StockCount.objects.create(name=name[:160], created_by=user)
        StockCountLine.objects.bulk_create(
            [StockCountLine(tenant_id=count.tenant_id, count=count, product=p) for p in products])
    return count


def record_count(line, *, counted, user, surplus_expiry=None):
    """Set (or with counted=None, clear) what was found on the shelf for one line.
    The expected stock is taken at this moment, so later sales don't skew it.
    surplus_expiry: for a batch-tracked product found to have more than expected, the expiry
    date of the extra stock (blank = none); it is dropped when there is no surplus."""
    if counted is not None and counted < 0:
        raise StockError({'counted': ['Enter a whole number of 0 or more.']})
    with transaction.atomic():
        # Lock the count first, as apply and cancel do, so an entry can't land on
        # a count that is being (or was just) applied.
        count = StockCount.all_objects.select_for_update().get(pk=line.count_id)
        if not count.is_open:
            raise _not_open(count)
        line = StockCountLine.all_objects.select_for_update().get(pk=line.pk)
        if counted is None:
            line.expected = line.counted = line.counted_by = line.counted_at = line.surplus_expiry = None
        else:
            product = _locked_products(line.tenant_id, [line.product_id])[line.product_id]
            line.expected, line.counted = product.stock, counted
            line.counted_by, line.counted_at = user, timezone.now()
            line.surplus_expiry = surplus_expiry if product.track_batches and counted > product.stock else None
        line.save(update_fields=['expected', 'counted', 'counted_by', 'counted_at', 'surplus_expiry'])
    return line


def cancel_count(count, *, user):
    with transaction.atomic():
        count = StockCount.all_objects.select_for_update().get(pk=count.pk)
        if not count.is_open:
            raise _not_open(count)
        count.status, count.cancelled_by, count.cancelled_at = 'cancelled', user, timezone.now()
        count.save(update_fields=['status', 'cancelled_by', 'cancelled_at'])


def _empty_summary():
    return {'total': 0, 'counted': 0, 'short_items': 0, 'short_value': ZERO,
            'over_items': 0, 'over_value': ZERO, 'uncosted_items': 0}


def count_summaries(counts):
    """{count_id: summary} for several counts in one query (see count_summary)."""
    summaries = {count.pk: _empty_summary() for count in counts}
    rows = (StockCountLine.all_objects.filter(count_id__in=list(summaries))
            .values_list('count_id', 'counted', 'expected', 'product__cost'))
    for count_id, counted, expected, cost in rows:
        summary = summaries[count_id]
        summary['total'] += 1
        if counted is None:
            continue
        summary['counted'] += 1
        diff = counted - expected
        if not diff:
            continue
        units = abs(diff)
        if cost is None:
            summary['uncosted_items'] += units
        key = 'short' if diff < 0 else 'over'
        summary[f'{key}_items'] += units
        summary[f'{key}_value'] += ZERO if cost is None else units * cost
    return summaries


def count_summary(count):
    """Progress and differences, valued at each product's current cost. Short and
    over are kept apart, never netted."""
    return count_summaries([count])[count.pk]


def apply_count(count, *, user):
    """Turn each counted line's difference into a count-correction adjustment.
    Uncounted lines are left alone; stock never goes below zero."""
    with transaction.atomic():
        # Re-read under lock: another tab may have applied or cancelled it.
        count = StockCount.all_objects.select_for_update().get(pk=count.pk)
        if not count.is_open:
            raise _not_open(count)
        lines = list(StockCountLine.all_objects.filter(count=count, counted__isnull=False).order_by('pk'))
        products = _locked_products(count.tenant_id, [line.product_id for line in lines])
        adjustments = []
        for line in lines:
            product = products[line.product_id]
            difference = line.counted - line.expected
            applied = max(difference, -product.stock)
            if applied == 0:
                continue
            note = ('' if applied == difference else
                    f'Clipped: counted {line.counted}, expected {line.expected}, only {product.stock} in stock')
            adjustment = StockAdjustment.all_objects.create(
                tenant_id=count.tenant_id, product=product, quantity_change=applied, reason='count',
                note=note, unit_cost=product.cost, count=count, recorded_by=user,
            )
            adjustments.append(adjustment)
            product.stock += applied
            product.save(update_fields=['stock'])
            if product.track_batches:
                AdjustmentBatch.all_objects.bulk_create([
                    AdjustmentBatch(tenant_id=count.tenant_id, adjustment=adjustment, batch=b, base_quantity=n)
                    for b, n in settle_difference(product, applied, expiry_date=line.surplus_expiry)])
        count.status, count.applied_by, count.applied_at = 'applied', user, timezone.now()
        count.save(update_fields=['status', 'applied_by', 'applied_at'])
    return adjustments
