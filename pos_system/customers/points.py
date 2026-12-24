"""All points math and every write to the points ledger."""
import math
from decimal import Decimal

from django.db.models import Sum

from .models import CLAIM_BACK, CLAIMED, EARN_BACK, EARNED, Customer, PointsEntry

# The callers pass customers they already loaded for the current store, so the
# single-customer queries filter by customer and use the unscoped manager.


def balance(customer):
    return PointsEntry.all_objects.filter(customer=customer).aggregate(
        total=Sum('points'))['total'] or 0


def balances(customer_ids):
    """{customer id: points balance} in one query; 0 for a customer with no entries.
    Sums the current store's entries, so only call it while serving a request."""
    totals = dict.fromkeys(customer_ids, 0)
    # The whole store's sums rather than an IN list as long as its customer list.
    rows = PointsEntry.objects.values_list('customer_id').annotate(total=Sum('points')).order_by()
    totals.update((pk, total) for pk, total in rows if pk in totals)
    return totals


def receipt_points(sale):
    """What this sale's customer earned and used on it, with their balance as of now; None
    for a walk-in, a deleted customer or a sale that moved no points. Takes a live or an
    archived sale. Scoped to the current store, so only call it while serving a request."""
    customer = Customer.objects.filter(pk=sale.customer_id).first() if sale.customer_id else None
    if customer is None:
        return None
    moved = dict(PointsEntry.objects.filter(sale_id=sale.pk, customer=customer,
                                            kind__in=(EARNED, CLAIMED))
                 .values_list('kind').annotate(total=Sum('points')).order_by())
    if not moved:
        return None
    return {'earned': moved.get(EARNED, 0), 'used': -moved.get(CLAIMED, 0),
            'balance': balance(customer)}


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


def refund_points(sale, refund, user):
    """Write the entries for a refund of `sale`, once its RefundItems are saved: take back
    points the sale no longer earns and return the points of refunded freebies. Returns
    (taken_back, given_back), taken_back being 0 or negative.

    The caller holds the lock on the sale, so two refunds of it can't both count."""
    customer = sale.customer
    if customer is None:
        return 0, 0
    given_back = sum(r.sale_item.points_used // r.sale_item.quantity * r.quantity
                     for r in refund.items.select_related('sale_item'))
    taken_back = 0
    if sale.points_rate is not None:
        # What is left of the sale after all its refunds, this one included.
        left = Decimal('0.00')
        for item in sale.items.prefetch_related('refund_items'):
            if item.earns_points:
                back = item.refund_items.all()
                left += (item.unit_price * (item.quantity - sum(r.quantity for r in back))
                         - (item.discount - sum(r.discount for r in back)))
        earned_so_far = PointsEntry.all_objects.filter(
            customer=customer, sale_id=sale.pk, kind__in=(EARNED, EARN_BACK)).aggregate(total=Sum('points'))['total'] or 0
        taken_back = min(0, points_for(left, sale.points_rate) - earned_so_far)
    add_entry(customer, taken_back, EARN_BACK, user=user, sale=sale)
    add_entry(customer, given_back, CLAIM_BACK, user=user, sale=sale)
    return taken_back, given_back
