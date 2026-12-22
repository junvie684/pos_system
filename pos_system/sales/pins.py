"""Manager discount PINs: setting, checking, and the two guessing locks.

verify_approval must be called outside the checkout transaction, so that a
wrong-PIN row is kept even though the checkout is refused.
"""
import math
import re
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import UserProfile
from sales.models import DiscountPinAttempt

CASHIER_TRIES, CASHIER_WINDOW = 5, timedelta(minutes=5)
MANAGER_TRIES, MANAGER_WINDOW = 10, timedelta(hours=24)


class ApprovalError(Exception):
    pass


def _approver_profiles(tenant_id):
    return (UserProfile.all_objects
            .filter(tenant_id=tenant_id, user__is_active=True)
            .filter(Q(user__is_staff=True) | Q(user__is_superuser=True))
            .exclude(discount_pin='')
            .select_related('user'))


def approvers(tenant_id):
    """Active managers/admins of this store who have a PIN, by name."""
    users = [p.user for p in _approver_profiles(tenant_id)]
    return sorted(users, key=lambda u: (u.get_full_name() or u.username).lower())


def set_pin(profile, raw):
    if not re.fullmatch(r'[0-9]{4,6}', raw or ''):
        raise ValueError('Use 4 to 6 digits.')
    profile.discount_pin = make_password(raw)
    profile.save(update_fields=['discount_pin'])


def clear_pin(profile):
    profile.discount_pin = ''
    profile.save(update_fields=['discount_pin'])


def _locked_minutes(cashier, tenant_id, now):
    """Minutes left on this cashier's lock, or 0 if not locked."""
    recent = list(DiscountPinAttempt.all_objects
                  .filter(tenant_id=tenant_id, cashier=cashier, succeeded=False,
                          created_at__gt=now - CASHIER_WINDOW)
                  .order_by('-created_at').values_list('created_at', flat=True)[:CASHIER_TRIES])
    if len(recent) < CASHIER_TRIES:
        return 0
    seconds = (recent[-1] + CASHIER_WINDOW - now).total_seconds()
    return max(1, math.ceil(seconds / 60))


def verify_approval(*, cashier, manager_id, pin, tenant_id, purpose='discount'):
    now = timezone.now()
    minutes = _locked_minutes(cashier, tenant_id, now)
    if minutes:
        raise ApprovalError(f'Too many wrong PINs. Try again in {minutes} minutes.')

    profile = next((p for p in _approver_profiles(tenant_id) if str(p.user_id) == str(manager_id)), None)
    if profile is None:
        raise ApprovalError('Pick a manager.')

    manager = profile.user
    if check_password(pin or '', profile.discount_pin):
        with transaction.atomic():
            DiscountPinAttempt.all_objects.create(
                tenant_id=tenant_id, cashier=cashier, manager=manager, succeeded=True,
                purpose=purpose)
        return manager

    with transaction.atomic():
        row = DiscountPinAttempt.all_objects.create(
            tenant_id=tenant_id, cashier=cashier, manager=manager, succeeded=False,
            purpose=purpose)
        # Only tries against the current PIN count: start after the last clear.
        last_clear = (DiscountPinAttempt.all_objects
                      .filter(tenant_id=tenant_id, manager=manager, pin_cleared=True)
                      .order_by('-pk').values_list('pk', flat=True).first())
        failures = DiscountPinAttempt.all_objects.filter(
            tenant_id=tenant_id, manager=manager, succeeded=False,
            created_at__gt=now - MANAGER_WINDOW, pk__gt=last_clear or 0).count()
        if failures >= MANAGER_TRIES:
            clear_pin(profile)
            row.pin_cleared = True
            row.save(update_fields=['pin_cleared'])
    raise ApprovalError('Wrong PIN.')
