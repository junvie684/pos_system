"""Test fixtures for receiving. Test-only code."""
from datetime import date
from decimal import Decimal

from receiving.models import Delivery, DeliveryLine, Supplier


def make_supplier(tenant, name='Acme Trading', is_active=True):
    return Supplier.all_objects.create(tenant_id=tenant.id, name=name, is_active=is_active)


def make_delivery(tenant, supplier, lines, user=None, delivered_on=None, receipt_number=''):
    """Rows only: doesn't touch stock or cost. lines: [(product, qty, unit_cost)]."""
    delivery = Delivery.all_objects.create(
        tenant_id=tenant.id, supplier=supplier, delivered_on=delivered_on or date.today(),
        receipt_number=receipt_number, recorded_by=user, status=Delivery.RECEIVED,
    )
    for product, qty, cost in lines:
        DeliveryLine.all_objects.create(tenant_id=tenant.id, delivery=delivery, product=product,
                                        quantity=qty, unit_cost=Decimal(str(cost)),
                                        ordered_quantity=qty, ordered_unit_cost=Decimal(str(cost)))
    return delivery
