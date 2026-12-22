"""
Batch engine. Every function assumes the caller already holds the product row lock and is
inside transaction.atomic(). They change batches only, never Product.stock.
"""
from django.db.models import F, Q, Sum
from django.utils import timezone

from batches.models import Batch


class BatchEditError(Exception):
    """A batch edit that isn't allowed; the message is shown to the user."""


class NotEnoughGoodStock(Exception):
    def __init__(self, good, expired):
        self.good = good
        self.expired = expired
        super().__init__(f'Only {good} unexpired available ({expired} expired).')


def sell_order(qs):
    return qs.order_by(F('expiry_date').asc(nulls_last=True), 'received_on', 'pk')


def _with_stock(product):
    return Batch.all_objects.filter(tenant_id=product.tenant_id, product=product, quantity_remaining__gt=0)


def _good(product, today):
    return _with_stock(product).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gt=today))


def good_batches(product, today=None):
    today = today or timezone.localdate()
    return sell_order(_good(product, today))


def _sum(qs):
    return qs.aggregate(t=Sum('quantity_remaining'))['t'] or 0


def sellable_total(product, today=None):
    return _sum(_good(product, today or timezone.localdate()))


def expired_total(product, today=None):
    today = today or timezone.localdate()
    return _sum(_with_stock(product).filter(expiry_date__lte=today))


def generate_batch_number(product, on_date):
    prefix = on_date.strftime('%Y%m%d') + '-'
    top = 0
    for n in Batch.all_objects.filter(tenant_id=product.tenant_id, product=product,
                                      batch_number__startswith=prefix).values_list('batch_number', flat=True):
        tail = n[len(prefix):]
        if tail.isdigit():
            top = max(top, int(tail))
    return f'{prefix}{top + 1:02d}'


def add_batch(product, quantity, *, source, received_on, expiry_date=None, batch_number='',
              unit_cost=None, delivery_line=None):
    return Batch.all_objects.create(
        tenant_id=product.tenant_id, product=product,
        batch_number=batch_number or generate_batch_number(product, received_on),
        expiry_date=expiry_date, received_on=received_on,
        quantity_received=quantity, quantity_remaining=quantity,
        unit_cost=unit_cost, source=source, delivery_line=delivery_line,
    )


def _take(batches, quantity):
    """Decrement locked `batches` (already ordered) by `quantity`; positive pieces."""
    pieces, left = [], quantity
    for b in batches:
        if left <= 0:
            break
        n = min(left, b.quantity_remaining)
        b.quantity_remaining -= n
        b.save(update_fields=['quantity_remaining'])
        pieces.append((b, n))
        left -= n
    return pieces, left


def take_for_sale(product, base_quantity, today=None):
    today = today or timezone.localdate()
    batches = list(sell_order(_good(product, today)).select_for_update())
    good = sum(b.quantity_remaining for b in batches)
    if good < base_quantity:
        raise NotEnoughGoodStock(good, expired_total(product, today))
    pieces, _ = _take(batches, base_quantity)
    return pieces


def take_soonest(product, quantity):
    batches = list(sell_order(_with_stock(product)).select_for_update())
    if sum(b.quantity_remaining for b in batches) < quantity:
        raise ValueError('Batches hold fewer pieces than requested.')
    pieces, _ = _take(batches, quantity)
    return pieces


def take_from_batch(batch, quantity):
    b = Batch.all_objects.select_for_update().get(pk=batch.pk)
    if quantity > b.quantity_remaining:
        raise ValueError('Batch holds fewer pieces than requested.')
    b.quantity_remaining -= quantity
    b.save(update_fields=['quantity_remaining'])
    batch.quantity_remaining = b.quantity_remaining


def return_to_pieces(pieces, base_quantity):
    left = base_quantity
    for piece in sorted(pieces, key=lambda p: p.pk):
        if left <= 0:
            break
        n = min(left, piece.base_quantity - piece.refunded_quantity)
        if n <= 0:
            continue
        Batch.all_objects.filter(pk=piece.batch_id).update(quantity_remaining=F('quantity_remaining') + n)
        piece.refunded_quantity += n
        piece.save(update_fields=['refunded_quantity'])
        left -= n


def settle_difference(product, difference, *, expiry_date=None, received_on=None):
    """Signed pieces: surplus -> [(new_batch, +qty)]; shortage -> [(batch, -qty), ...]."""
    if difference > 0:
        b = add_batch(product, difference, source='adjustment',
                      received_on=received_on or timezone.localdate(), expiry_date=expiry_date)
        return [(b, difference)]
    if difference < 0:
        return [(b, -n) for b, n in take_soonest(product, -difference)]
    return []


def batch_total(product):
    return _sum(Batch.all_objects.filter(tenant_id=product.tenant_id, product=product))


def assert_in_sync(product):
    total = batch_total(product)
    if total != product.stock:
        raise AssertionError(f'Batch total {total} != product stock {product.stock} for {product}')


def edit_batch(batch, *, user, batch_number, expiry_date, allow_expired_date=False):
    """Correct a batch's number and/or expiry date after the fact. A blank number leaves the
    current one. An expired batch's date can't change (an edit must not un-expire stock);
    its number still can. Any other batch may be given any date, even one that expires it.
    allow_expired_date lifts the lock, for a manager correcting a date that was entered wrong."""
    from django.db import transaction
    number = (batch_number or '').strip()
    if len(number) > 60:
        raise BatchEditError('Keep the batch number under 60 characters.')
    with transaction.atomic():
        locked = Batch.all_objects.select_for_update().get(pk=batch.pk)
        if locked.is_expired and expiry_date != locked.expiry_date and not allow_expired_date:
            raise BatchEditError("This batch has expired; its date can't be changed.")
        if number:
            locked.batch_number = number
        locked.expiry_date = expiry_date
        locked.edited_by, locked.edited_at = user, timezone.now()
        locked.save(update_fields=['batch_number', 'expiry_date', 'edited_by', 'edited_at'])
    return locked
