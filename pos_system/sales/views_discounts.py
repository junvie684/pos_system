"""Discount settings (store limits) and a manager's own discount PIN."""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters

from accounts.decorators import manager_or_admin_required, pos_login_required
from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant

from .pins import set_pin
from .views import MAX_AMOUNT


def _decimal(raw, label, low, high=None):
    try:
        value = Decimal((raw or '').strip())
    except InvalidOperation:
        raise ValueError(f'{label}: enter a number.')
    if not value.is_finite():
        raise ValueError(f'{label}: enter a number.')
    if value < low or (high is not None and value > high):
        raise ValueError(f'{label}: enter {low} to {high}.' if high is not None else f'{label}: enter {low} or more.')
    if value != value.quantize(Decimal('0.01')):
        raise ValueError(f'{label}: use at most 2 decimal places.')
    return value.quantize(Decimal('0.01'))


@manager_or_admin_required
def discount_settings(request):
    tenant = Tenant.objects.get(id=get_current_tenant_id())
    values = {'discount_limit_percent': tenant.discount_limit_percent,
              'discount_limit_amount': tenant.discount_limit_amount}
    errors = {}
    if request.method == 'POST':
        values = {k: request.POST.get(k, '') for k in values}
        cleaned = {}
        for key, label, low, high in (
                ('discount_limit_percent', 'Percent limit', Decimal('0'), Decimal('100')),
                ('discount_limit_amount', 'Amount limit', Decimal('0'), MAX_AMOUNT)):
            try:
                cleaned[key] = _decimal(values[key], label, low, high)
            except ValueError as exc:
                errors[key] = str(exc)
        if not errors:
            for key, value in cleaned.items():
                setattr(tenant, key, value)
            tenant.save(update_fields=list(cleaned))
            messages.success(request, 'Discount limits saved.')
            return redirect('sales:discount_settings')
    return render(request, 'sales/discount_settings.html', {'values': values, 'errors': errors})


@sensitive_post_parameters('pin', 'pin_again', 'current_password')
@pos_login_required
def my_pin(request):
    if not (request.user.is_staff or request.user.is_superuser):
        messages.error(request, 'Only managers and admins have a discount PIN.')
        return redirect('sales:dashboard')
    profile = request.user.profile
    error = ''
    if request.method == 'POST':
        pin, again = request.POST.get('pin', ''), request.POST.get('pin_again', '')
        if not request.user.check_password(request.POST.get('current_password', '')):
            error = 'Your password is wrong.'
        elif pin != again:
            error = "The two PINs don't match."
        else:
            try:
                set_pin(profile, pin)
            except ValueError as exc:
                error = str(exc)
            else:
                messages.success(request, 'Discount PIN saved.')
                return redirect('sales:my_pin')
    return render(request, 'sales/my_pin.html', {'error': error, 'has_pin': bool(profile.discount_pin)})
