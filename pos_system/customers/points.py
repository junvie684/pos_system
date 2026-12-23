"""All points math and every write to the points ledger."""
import math
from decimal import Decimal

from django.db.models import Sum

from .models import CLAIMED, EARNED, PointsEntry

# The callers pass customers they already loaded for the current store, so these
# queries filter by customer and use the unscoped manager.


def balance(customer):
    return balances([customer.pk])[customer.pk]


def balances(customer_ids):
    """{customer id: points balance} in one query; 0 for a customer with no entries."""
    totals = dict.fromkeys(customer_ids, 0)
    rows = (PointsEntry.all_objects.filter(customer_id__in=totals)
            .values_list('customer_id').annotate(total=Sum('points')).order_by())
    totals.update(rows)
    return totals


def points_for(amount, rate):
    """Whole points earned by `amount` pesos at `rate` pesos per point."""
    if rate is None or amount <= 0:
        return 0
    return math.floor(amount / rate)


def earning_amount(lines):
    """The pesos of these sale lines that count toward points, after discounts."""
    return sum((l.unit_price * l.quantity - l.discount for l in lines if l.earns_points),
               start=Decimal('0.00'))


def add_entry(customer, points, kind, *, user=None, sale=None, reason=''):
    """Write one ledger entry. A change of 0 points writes nothing and returns None."""
    if points == 0:
        return None
    return PointsEntry.all_objects.create(
        tenant_id=customer.tenant_id,
        customer=customer,
        points=points,
        kind=kind,
        sale_id=sale.pk if sale else None,
        or_number=sale.or_number if sale else None,
        reason=reason,
        created_by=user,
        created_by_name=user.get_username() if user else '',
    )


def record_sale_points(sale, items, customer, rate, user):
    """Write a completed sale's entries: what its lines earned at `rate`, and what its
    freebies used. Returns (earned, used)."""
    earned = points_for(earning_amount(items), rate)
    used = sum(item.points_used for item in items)
    add_entry(customer, earned, EARNED, user=user, sale=sale)
    add_entry(customer, -used, CLAIMED, user=user, sale=sale)
    return earned, used
