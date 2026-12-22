"""
The two operations that change stock through a delivery: receiving one and
voiding one. Each runs in a single transaction with the affected product rows
locked, so a sale at the same moment can't lose an update.

Cost rule: a product's cost is the unit cost of its latest non-voided delivery
line, "latest" meaning the latest delivery date, then the latest recorded.

Delivery and SupplierReturn rows are locked with select_for_update(no_key=True)
(FOR NO KEY UPDATE): an FK check from a PurchaseEvent insert takes FOR KEY SHARE
on the Delivery, which plain FOR UPDATE would block (deadlock risk against the
return paths). See returns.py for the lock order.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from batches.models import AdjustmentBatch, Batch, SaleItemBatch
from batches.services import add_batch
from products.models import Product
from .discounts import DiscountError, DiscountStep, apply_discounts, spread
from .forms import BASE_CHANGED
from .models import (Delivery, DeliveryLine, InvoiceDiscount, PurchaseEvent, ReturnLine, SupplierReturn, cost_per_base,
                     log_event, received_lines)

LATEST_FIRST = ('-delivery__delivered_on', '-delivery__received_at', '-pk')


FOUR_PLACES = Decimal('0.0001')
CENT = Decimal('0.01')


class ReceivingError(Exception):
    """A request that can't be carried out. errors: {field: [message, ...]}."""
    def __init__(self, errors):
        super().__init__(errors)
        self.errors = errors


class VoidBlocked(Exception):
    """Voiding would take back units that were already sold. One message per product."""
    def __init__(self, messages):
        super().__init__(messages)
        self.messages = messages


def latest_line(product):
    """The product's latest received delivery line, or None."""
    return (received_lines(all_stores=True)
            .filter(tenant_id=product.tenant_id, product=product)
            .order_by(*LATEST_FIRST).first())


def with_last_price(products):
    """Annotates a Product queryset with its latest received line's price, before invoice
    discounts (last_unit_cost, per that line's unit) and that unit's factor (last_unit_factor);
    None for a product never received. Read with list_cost()."""
    latest = (received_lines(all_stores=True)
              .filter(tenant_id=OuterRef('tenant_id'), product=OuterRef('pk'))
              .order_by(*LATEST_FIRST))
    return products.annotate(last_unit_cost=Subquery(latest.values('unit_cost')[:1]),
                             last_unit_factor=Subquery(latest.values('unit_factor')[:1]))


def list_cost(product):
    """What one base unit cost on the supplier's last invoice before its discounts (4 dp),
    for pre-filling an order price: product.cost is net of discounts, and staff enter the
    invoice's discount again. Falls back to product.cost for a product never received.
    The product must come from with_last_price()."""
    if product.last_unit_cost is None:
        return product.cost
    return cost_per_base(product.last_unit_cost, product.last_unit_factor)


def list_costs(products):
    """{product id: list_cost} for these products, in one query."""
    ids = [p.pk for p in products]
    if not ids:
        return {}
    return {p.pk: list_cost(p) for p in with_last_price(Product.all_objects.filter(pk__in=ids))}


def _locked_products(tenant_id, product_ids):
    return {p.pk: p for p in Product.all_objects.select_for_update()
            .filter(tenant_id=tenant_id, pk__in=product_ids)}


def _line_data(lines):
    return [[product.pk, '' if unit is None else unit.name, quantity, str(unit_cost)]
            for product, unit, quantity, unit_cost in lines]


def _make_lines(order, lines, products):
    """Create an ordered order's lines (nothing received yet)."""
    for i, (given, unit, quantity, unit_cost) in enumerate(lines):
        product = products[given.pk]
        if unit is not None and unit.product_id != product.pk:
            raise ReceivingError({'__all__': ['A unit does not belong to its product.']})
        # Split since the line was read (kilo -> 1/2 kilo): its quantity is in the old base.
        if unit is None and given.base_unit != product.base_unit:
            raise ReceivingError({f'lines-{i}-unit': [BASE_CHANGED]})
        DeliveryLine.all_objects.create(
            tenant_id=order.tenant_id, delivery=order, product=product,
            quantity=0, unit_cost=unit_cost, unit=unit,
            unit_name='' if unit is None else unit.name,
            unit_factor=1 if unit is None else unit.factor,
            ordered_quantity=quantity, ordered_unit_cost=unit_cost,
            base_unit_at_order=product.base_unit,
        )


def create_order(*, supplier, lines, notes, user, log=True):
    """Place a purchase order. lines: [(product, unit, quantity, unit_cost)] as for
    receive_delivery. Changes no stock or cost. Returns the Delivery (status ordered)."""
    tenant_id = supplier.tenant_id
    with transaction.atomic():
        products = _locked_products(tenant_id, [p.pk for p, _, _, _ in lines])
        order = Delivery.all_objects.create(
            tenant_id=tenant_id, supplier=supplier, notes=notes, recorded_by=user,
            status=Delivery.ORDERED, ordered_by=user,
        )
        _make_lines(order, lines, products)
        if log:
            log_event(order, 'created', user, lines=_line_data(lines))
    return order


def _snapshot(supplier_id, notes, lines):
    return {'supplier': supplier_id, 'notes': notes, 'lines': _line_data(lines)}


def edit_order(order, *, supplier, lines, notes, user):
    """Change an ordered purchase order's supplier, notes and lines."""
    with transaction.atomic():
        order = Delivery.all_objects.select_for_update(no_key=True).get(pk=order.pk)
        if order.status != Delivery.ORDERED:
            raise ReceivingError({'__all__': ['Only an ordered purchase order can be edited.']})
        old = list(DeliveryLine.all_objects.filter(delivery=order).select_related('product', 'unit')
                   .order_by('pk'))
        before = {'supplier': order.supplier_id, 'notes': order.notes,
                  'lines': [[l.product_id, l.unit_name, l.ordered_quantity, str(l.ordered_unit_cost)]
                            for l in old]}
        products = _locked_products(order.tenant_id, [p.pk for p, _, _, _ in lines])
        DeliveryLine.all_objects.filter(delivery=order).delete()
        order.supplier = supplier
        order.notes = notes
        order.save(update_fields=['supplier', 'notes'])
        _make_lines(order, lines, products)
        log_event(order, 'edited', user, before=before, after=_snapshot(supplier.pk, notes, lines))
    return order


def _apply_received_line(product, line, delivered_on, batch_details, tenant_id):
    """Add one received line to stock, create its batch and set the product's cost."""
    factor = line.unit_factor
    newer_exists = (received_lines(all_stores=True)
                    .filter(tenant_id=tenant_id, product=product,
                            delivery__delivered_on__gt=delivered_on)
                    .exists())
    line.previous_cost = product.cost
    line.save(update_fields=['quantity', 'unit_cost', 'previous_cost', 'discount_amount'])
    product.stock += line.quantity * factor
    if product.track_batches:
        details = batch_details.get(product.pk)
        add_batch(product, line.quantity * factor, source='delivery', received_on=delivered_on,
                  expiry_date=details.expiry_date if details else None,
                  batch_number=details.batch_number if details else '',
                  unit_cost=line.cost_per_base, delivery_line=line)
    if not newer_exists:
        product.cost = line.cost_per_base
    product.save(update_fields=['stock', 'cost'])


def _discount_data(steps, amounts):
    return [[s.kind, str(s.value), str(a)] for s, a in zip(steps, amounts)]


def _stored(order):
    rows = list(InvoiceDiscount.all_objects.filter(order=order).order_by('position'))
    return [DiscountStep(r.kind, r.value) for r in rows], [r.amount for r in rows]


def _set_discounts(order, lines, steps):
    """Store the order's invoice discount steps and spread their total over the lines
    (in memory and saved). lines already hold their received quantity and unit cost."""
    steps = [DiscountStep(s.kind, Decimal(s.value).quantize(CENT, rounding=ROUND_HALF_UP))
             for s in steps]
    try:
        amounts = apply_discounts(sum((l.line_total for l in lines), Decimal('0')), steps)
        shares = spread(sum(amounts, Decimal('0.00')), [l.line_total for l in lines])
    except DiscountError as exc:
        raise ReceivingError({'discounts': [str(exc)]})
    InvoiceDiscount.all_objects.filter(order=order).delete()
    for i, (step, amount) in enumerate(zip(steps, amounts)):
        InvoiceDiscount.all_objects.create(tenant_id=order.tenant_id, order=order, position=i,
                                           kind=step.kind, value=step.value, amount=amount)
    for line, share in zip(lines, shares):
        line.discount_amount = share
        line.save(update_fields=['discount_amount'])
    order.discount_total = sum(amounts, Decimal('0.00'))
    order.save(update_fields=['discount_total'])
    return steps, amounts


def receive_order(order, *, received, delivered_on, receipt_number, notes, user,
                  batch_details=None, discounts=(), log=True, replacements=None):
    """Receive an ordered purchase order. received: {line pk: (quantity, unit_cost)} for
    every line. Quantity 0 adds nothing. batch_details: {product pk: BatchDetails}.
    replacements: {return line pk: (quantity, BatchDetails | None)} owed by this supplier;
    they add stock and batches but not this order's lines or cost."""
    from .returns import OWED_GONE, _apply_replacements, open_replacement_lines  # returns imports us
    batch_details = batch_details or {}
    replacements = replacements or {}
    with transaction.atomic():
        order = Delivery.all_objects.select_for_update(no_key=True).get(pk=order.pk)
        if order.status != Delivery.ORDERED:
            raise ReceivingError({'__all__': ['This purchase order was already received or cancelled.']})
        lines = list(DeliveryLine.all_objects.filter(delivery=order).order_by('pk'))
        owed = {}
        if replacements:
            return_ids = sorted(set(ReturnLine.all_objects.filter(pk__in=list(replacements))
                                    .values_list('supplier_return_id', flat=True)))
            list(SupplierReturn.all_objects.select_for_update(no_key=True).filter(pk__in=return_ids).order_by('pk'))
            owed = {rl.pk: rl for rl in open_replacement_lines(order.supplier).filter(pk__in=list(replacements))}
            if set(replacements) - set(owed):
                raise ReceivingError({'__all__': [OWED_GONE]})
        products = _locked_products(order.tenant_id, [l.product_id for l in lines]
                                    + [rl.product_id for rl in owed.values()])
        if any(line.pk not in received for line in lines):
            raise ReceivingError({'__all__': ['This purchase order changed while you were receiving it. '
                                              'Open it again.']})
        for line in lines:
            quantity, _ = received[line.pk]
            key = f'line-{line.pk}-quantity'
            if quantity > line.ordered_quantity:
                raise ReceivingError({key: ['Received more than ordered. '
                                            'Put extra items on a new purchase order.']})
            if line.unit_id is None and products[line.product_id].base_unit != line.base_unit_at_order:
                raise ReceivingError({key: [BASE_CHANGED]})
        order.delivered_on = delivered_on
        order.receipt_number = receipt_number
        order.notes = notes
        order.status = Delivery.RECEIVED
        order.received_at = timezone.now()
        order.received_by = user
        order.save(update_fields=['delivered_on', 'receipt_number', 'notes', 'status',
                                  'received_at', 'received_by'])
        # Status is saved first so the "newer delivery" check in _apply_received_line sees
        # only other received orders (this order's own lines still have quantity 0 or are
        # excluded by the date comparison).
        for line in lines:
            line.quantity, line.unit_cost = received[line.pk]
        steps, amounts = _set_discounts(order, lines, discounts)
        for line in lines:
            if line.quantity == 0:
                line.save(update_fields=['quantity', 'unit_cost'])
                continue
            _apply_received_line(products[line.product_id], line, delivered_on,
                                 batch_details, order.tenant_id)
        # After the lines: product.save() above writes stock from memory, this adds with F().
        replaced = _apply_replacements(owed, replacements, received_on=delivered_on, user=user,
                                       came_with=order) if owed else []
        if log:
            log_event(order, 'received', user, replacements=replaced, lines=[
                [l.product_id, l.unit_name, l.ordered_quantity, str(l.ordered_unit_cost),
                 l.quantity, str(l.unit_cost)] for l in lines],
                discounts=_discount_data(steps, amounts), discount_total=str(order.discount_total))
    return order


def cancel_order(order, *, reason, user):
    """Cancel an ordered purchase order."""
    reason = (reason or '').strip()
    if not reason:
        raise ReceivingError({'reason': ['Give a reason.']})
    with transaction.atomic():
        order = Delivery.all_objects.select_for_update(no_key=True).get(pk=order.pk)
        if order.status != Delivery.ORDERED:
            raise ReceivingError({'__all__': ['Only an ordered purchase order can be cancelled.']})
        order.status = Delivery.CANCELLED
        order.cancelled_at = timezone.now()
        order.cancelled_by = user
        order.cancel_reason = reason[:200]
        order.save(update_fields=['status', 'cancelled_at', 'cancelled_by', 'cancel_reason'])
        log_event(order, 'cancelled', user, note=reason[:200])
    return order


CHANGED_WHILE_CORRECTING = 'This purchase order changed while you were correcting it. Open it again.'


def _correction_data(order, lines, return_lines=()):
    return {'returns': [[r.pk, str(r.unit_cost), str(r.value)] for r in return_lines],
            'lines': [[l.pk, str(l.unit_cost), str(l.discount_amount), str(l.cost_per_base)] for l in lines],
            'discounts': _discount_data(*_stored(order)), 'discount_total': str(order.discount_total)}


def correct_order(order, *, prices, discounts, reason, user, seen_event=None):
    """Correct a received PO's actual prices and invoice discounts. prices: {line pk:
    unit_cost} for every line received with quantity > 0 (lines received as 0 are left
    alone). Stock doesn't change; batch costs follow, and so does the product's cost when
    this PO set it and it is still the latest. Past sales keep the cost they recorded.
    Lines of this PO's open returns (deducting / for replacement) are revalued at the new cost.
    seen_event: pk of the PO's latest event when the page was opened; a newer one rejects it."""
    reason = (reason or '').strip()
    if not reason:
        raise ReceivingError({'reason': ['Give a reason.']})
    with transaction.atomic():
        # Lock order: order, its open returns, products, batches (as the return paths do).
        order = Delivery.all_objects.select_for_update(no_key=True).get(pk=order.pk)
        if order.status != Delivery.RECEIVED:
            raise ReceivingError({'__all__': ['Only a received purchase order can be corrected.']})
        list(SupplierReturn.all_objects.select_for_update(no_key=True)
             .filter(order=order, status__in=SupplierReturn.OPEN).order_by('pk'))
        lines = list(DeliveryLine.all_objects.filter(delivery=order, quantity__gt=0).order_by('pk'))
        products = _locked_products(order.tenant_id, [l.product_id for l in lines])
        batches = {b.delivery_line_id: b for b in
                   Batch.all_objects.select_for_update().filter(delivery_line__in=lines)}
        if set(prices) != {l.pk for l in lines}:
            raise ReceivingError({'__all__': [CHANGED_WHILE_CORRECTING]})
        if seen_event is not None:
            newest = PurchaseEvent.all_objects.filter(order=order).order_by('-pk').values_list('pk', flat=True).first()
            if newest != seen_event:
                raise ReceivingError({'__all__': [CHANGED_WHILE_CORRECTING]})
        steps = [(s.kind, Decimal(s.value).quantize(CENT, rounding=ROUND_HALF_UP)) for s in discounts]
        stored_steps, _ = _stored(order)
        if (all(prices[l.pk] == l.unit_cost for l in lines)
                and steps == [(s.kind, s.value) for s in stored_steps]):
            raise ReceivingError({'__all__': ['Nothing changed.']})

        open_lines = list(ReturnLine.all_objects.select_related('delivery_line').filter(
            supplier_return__order=order, supplier_return__status__in=SupplierReturn.OPEN).order_by('pk'))
        before = _correction_data(order, lines, open_lines)
        old_cost = {l.pk: l.cost_per_base for l in lines}
        for line in lines:
            line.unit_cost = prices[line.pk]
            line.save(update_fields=['unit_cost'])
        _set_discounts(order, lines, discounts)
        new_cost = {l.pk: l.cost_per_base for l in lines}
        for rl in open_lines:
            rl.unit_cost = new_cost.get(rl.delivery_line_id, rl.unit_cost)
            rl.value = (rl.quantity * rl.unit_cost).quantize(CENT, rounding=ROUND_HALF_UP)
            rl.save(update_fields=['unit_cost', 'value'])
        for line in lines:
            batch = batches.get(line.pk)
            if batch is not None:
                batch.unit_cost = line.cost_per_base
                batch.save(update_fields=['unit_cost'])
            product = products[line.product_id]
            latest = latest_line(product)
            # Only a cost this PO set, and nothing newer or a hand edit has replaced.
            if (latest is not None and latest.pk == line.pk and product.cost is not None
                    and product.cost.quantize(FOUR_PLACES) == old_cost[line.pk]):
                product.cost = line.cost_per_base
                product.save(update_fields=['cost'])
        log_event(order, 'corrected', user, note=reason[:200], before=before,
                  after=_correction_data(order, lines, open_lines))
    return order


def receive_delivery(*, supplier, delivered_on, receipt_number, notes, lines, user, batch_details=None,
                     discounts=()):
    """Record a delivery, add its quantities to stock and set product costs.
    lines: [(product, unit, quantity, unit_cost)], one per product; unit is a ProductUnit
    of that product (quantity and unit_cost are per that unit) or None for the base unit.
    Stock grows by quantity x factor; the product's cost is set per base unit.
    batch_details: {product pk: BatchDetails}; a line whose product tracks batches also
    creates a Batch (in base units) with that expiry and number.
    Shortcut for create_order + receive_order with received = ordered.
    Returns the Delivery."""
    with transaction.atomic():
        order = create_order(supplier=supplier, lines=lines, notes=notes, user=user, log=False)
        received = {l.pk: (l.ordered_quantity, l.ordered_unit_cost)
                    for l in DeliveryLine.all_objects.filter(delivery=order)}
        order = receive_order(order, received=received, delivered_on=delivered_on,
                              receipt_number=receipt_number, notes=notes, user=user,
                              batch_details=batch_details, discounts=discounts, log=False)
        log_event(order, 'created_received', user, lines=_line_data(lines),
                  discounts=_discount_data(*_stored(order)), discount_total=str(order.discount_total))
    return order


def void_delivery(delivery, *, user, reason):
    """Take a delivery's quantities back off stock and mark it voided. Raises
    ReceivingError (no reason, already voided) or VoidBlocked (units sold)."""
    reason = (reason or '').strip()
    if not reason:
        raise ReceivingError({'reason': ['Give a reason.']})

    with transaction.atomic():
        # Re-read under lock: another tab may have voided it a moment ago.
        delivery = Delivery.all_objects.select_for_update(no_key=True).get(pk=delivery.pk)
        if delivery.voided_at is not None:
            raise ReceivingError({'__all__': ['This purchase order is already voided.']})
        if delivery.status != Delivery.RECEIVED:
            raise ReceivingError({'__all__': ['Only a received purchase order can be voided.']})
        if (SupplierReturn.all_objects.filter(order=delivery)
                .exclude(status=SupplierReturn.CANCELLED).exists()):
            raise ReceivingError({'__all__': ["Can't void: this purchase order has returns. Cancel them first."]})

        lines = list(DeliveryLine.all_objects.filter(delivery=delivery).order_by('pk'))
        products = _locked_products(delivery.tenant_id, [line.product_id for line in lines])

        batches = {b.delivery_line_id: b for b in
                   Batch.all_objects.select_for_update().filter(delivery_line__in=lines)}
        short = []
        for line in lines:
            product = products[line.product_id]
            taken = line.quantity * line.unit_factor
            batch = batches.get(line.pk)
            if batch is not None:
                if batch.quantity_remaining != batch.quantity_received:
                    sold = batch.quantity_received - batch.quantity_remaining
                    short.append(f"Can't void: {product.name}: "
                                 f"{sold} of {batch.quantity_received} already sold or written off.")
                elif (SaleItemBatch.all_objects.filter(batch=batch).exists()
                      or AdjustmentBatch.all_objects.filter(batch=batch).exists()):
                    # Sold and fully put back: its history still points at the batch.
                    short.append(f"Can't void: {product.name}: its batch was already used in a sale or adjustment.")
            elif product.stock < taken:
                short.append(f"Can't void: {product.name}: "
                             f"{taken - product.stock} of {taken} already sold.")
        if short:
            raise VoidBlocked(short)

        delivery.status = Delivery.VOIDED
        delivery.voided_at = timezone.now()
        delivery.voided_by = user
        delivery.void_reason = reason[:200]
        delivery.save(update_fields=['status', 'voided_at', 'voided_by', 'void_reason'])
        log_event(delivery, 'voided', user, note=reason[:200])

        # Only cancelled returns can be left; let go of their batch so it can be deleted.
        ReturnLine.all_objects.filter(batch__in=list(batches.values())).update(batch=None)
        for batch in batches.values():
            batch.delete()   # the delivery line stays; only its batch goes
        for line in lines:
            product = products[line.product_id]
            product.stock -= line.quantity * line.unit_factor
            # Only undo the cost this delivery set; a hand edit since then stands.
            if product.cost is not None and product.cost.quantize(FOUR_PLACES) == line.cost_per_base:
                remaining = latest_line(product)
                if remaining is not None:
                    product.cost = remaining.cost_per_base
                else:
                    first = (DeliveryLine.all_objects
                             .filter(tenant_id=product.tenant_id, product=product,
                                     delivery__status__in=[Delivery.RECEIVED, Delivery.VOIDED])
                             .order_by('pk').first())
                    product.cost = first.previous_cost
            product.save(update_fields=['stock', 'cost'])
