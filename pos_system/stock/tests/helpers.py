"""Test fixtures for stock. Rows only: they don't change product stock."""
from decimal import Decimal

from stock.models import StockAdjustment, StockCount, StockCountLine


def make_adjustment(tenant, product, change, reason='damaged', cost=None, user=None, count=None, note=''):
    return StockAdjustment.all_objects.create(
        tenant_id=tenant.id, product=product, quantity_change=change, reason=reason, note=note,
        unit_cost=None if cost is None else Decimal(str(cost)), recorded_by=user, count=count,
    )


def make_count(tenant, products, user=None, name='Test count'):
    count = StockCount.all_objects.create(tenant_id=tenant.id, name=name, created_by=user)
    for product in products:
        StockCountLine.all_objects.create(tenant_id=tenant.id, count=count, product=product)
    return count
