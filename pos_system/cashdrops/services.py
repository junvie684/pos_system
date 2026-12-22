"""Recording, voiding and totalling cash drops.

The day queries go through `CashDrop.objects`, so they only see the current store.
"""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from cashdrops.models import CashDrop


def record_drop(*, tenant_id, cashier, counter_no, amount, collected_by, recorded_by):
    """Save one drop. The caller has already checked the manager's PIN."""
    return CashDrop.all_objects.create(
        tenant_id=tenant_id, cashier=cashier, cashier_name=cashier.username,
        counter_no=counter_no, amount=amount, collected_by=collected_by,
        collected_by_name=collected_by.username, recorded_by=recorded_by)


def void_drop(drop, *, by, reason):
    reason = reason.strip()
    with transaction.atomic():
        # Lock the row so two voids can't both see it as live.
        current = CashDrop.all_objects.select_for_update().get(pk=drop.pk)
        if current.is_voided:
            raise ValueError('This drop is already voided.')
        if not reason:
            raise ValueError('Give a reason.')
        drop.voided_at = timezone.now()
        drop.voided_by = by
        drop.voided_by_name = by.username
        drop.void_reason = reason
        drop.save(update_fields=['voided_at', 'voided_by', 'voided_by_name', 'void_reason'])


def drops_on(day, cashier=None):
    """Every drop of that local day, voided ones too, newest first."""
    drops = CashDrop.objects.filter(created_at__date=day)
    if cashier is not None:
        drops = drops.filter(cashier=cashier)
    return drops


def live_drops(day, cashier=None):
    """That day's drops that count (not voided), oldest first."""
    return drops_on(day, cashier).filter(voided_at=None).order_by('created_at', 'pk')


def drops_total(day, cashier=None):
    total = live_drops(day, cashier).aggregate(total=Sum('amount'))['total']
    return (total or Decimal('0')).quantize(Decimal('0.01'))
