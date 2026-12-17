"""
The two operations that change stock through a delivery: receiving one and
voiding one. Each runs in a single transaction with the affected product rows
locked, so a sale at the same moment can't lose an update.

Cost rule: a product's cost is the unit cost of its latest non-voided delivery
line, "latest" meaning the latest delivery date, then the latest recorded.
"""
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from batches.models import AdjustmentBatch, Batch, SaleItemBatch
from batches.services import add_batch
from products.models import Product
from .forms import BASE_CHANGED
from .models import Delivery, DeliveryLine, cost_per_base, log_event, received_lines

LATEST_FIRST = ('-delivery__delivered_on', '-delivery__recorded_at', '-pk')


FOUR_PLACES = Decimal('0.0001')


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


def _locked_products(tenant_id, product_ids):
    return {p.pk: p for p in Product.all_objects.select_for_update()
            .filter(tenant_id=tenant_id, pk__in=product_ids)}


def receive_delivery(*, supplier, delivered_on, receipt_number, notes, lines, user, batch_details=None):
    """Record a delivery, add its quantities to stock and set product costs.
    lines: [(product, unit, quantity, unit_cost)], one per product; unit is a ProductUnit
    of that product (quantity and unit_cost are per that unit) or None for the base unit.
    Stock grows by quantity x factor; the product's cost is set per base unit.
    batch_details: {product pk: BatchDetails}; a line whose product tracks batches also
    creates a Batch (in base units) with that expiry and number.
    Returns the Delivery."""
    batch_details = batch_details or {}
    tenant_id = supplier.tenant_id
    with transaction.atomic():
        products = _locked_products(tenant_id, [p.pk for p, _, _, _ in lines])
        delivery = Delivery.all_objects.create(
            tenant_id=tenant_id, supplier=supplier, delivered_on=delivered_on,
            receipt_number=receipt_number, notes=notes, recorded_by=user,
            status=Delivery.RECEIVED, received_at=timezone.now(), received_by=user, ordered_by=user,
        )
        for i, (given, unit, quantity, unit_cost) in enumerate(lines):
            product = products[given.pk]
            if unit is not None and unit.product_id != product.pk:
                raise ReceivingError({'__all__': ['A unit does not belong to its product.']})
            # Split since the line was read (kilo -> ½ kilo): its quantity is in the old base.
            if unit is None and given.base_unit != product.base_unit:
                raise ReceivingError({f'lines-{i}-unit': [BASE_CHANGED]})
            factor = 1 if unit is None else unit.factor
            newer_exists = (received_lines(all_stores=True)
                            .filter(tenant_id=tenant_id, product=product,
                                    delivery__delivered_on__gt=delivered_on)
                            .exists())
            line = DeliveryLine.all_objects.create(
                tenant_id=tenant_id, delivery=delivery, product=product,
                quantity=quantity, unit_cost=unit_cost, previous_cost=product.cost,
                unit=unit, unit_name='' if unit is None else unit.name, unit_factor=factor,
                ordered_quantity=quantity, ordered_unit_cost=unit_cost,
                base_unit_at_order=product.base_unit,
            )
            product.stock += quantity * factor
            if product.track_batches:
                details = batch_details.get(product.pk)
                add_batch(product, quantity * factor, source='delivery', received_on=delivered_on,
                          expiry_date=details.expiry_date if details else None,
                          batch_number=details.batch_number if details else '',
                          unit_cost=cost_per_base(unit_cost, factor), delivery_line=line)
            if not newer_exists:
                product.cost = cost_per_base(unit_cost, factor)
            product.save(update_fields=['stock', 'cost'])
    return delivery


def void_delivery(delivery, *, user, reason):
    """Take a delivery's quantities back off stock and mark it voided. Raises
    ReceivingError (no reason, already voided) or VoidBlocked (units sold)."""
    reason = (reason or '').strip()
    if not reason:
        raise ReceivingError({'reason': ['Give a reason.']})

    with transaction.atomic():
        # Re-read under lock: another tab may have voided it a moment ago.
        delivery = Delivery.all_objects.select_for_update().get(pk=delivery.pk)
        if delivery.voided_at is not None:
            raise ReceivingError({'__all__': ['This delivery is already voided.']})
        if delivery.status != Delivery.RECEIVED:
            raise ReceivingError({'__all__': ['Only a received purchase order can be voided.']})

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
