"""Customer points: the store's settings."""
from django.contrib import messages
from django.shortcuts import redirect, render

from accounts.decorators import manager_or_admin_required
from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant

MAX_RATE = 100000
BAD_RATE = f'Pesos per point: enter a whole number from 1 to {MAX_RATE}.'


def _rate(raw):
    """The typed pesos per point as an int, or None if it isn't allowed."""
    text = raw.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 6):
        return None
    return int(text) if 1 <= int(text) <= MAX_RATE else None


@manager_or_admin_required
def points_settings(request):
    tenant = Tenant.objects.get(id=get_current_tenant_id())
    values = {'points_enabled': tenant.points_enabled, 'peso_per_point': tenant.peso_per_point}
    error = ''
    if request.method == 'POST':
        values = {'points_enabled': 'points_enabled' in request.POST,
                  'peso_per_point': request.POST.get('peso_per_point', '')}
        rate = _rate(values['peso_per_point'])
        if rate is None:
            error = BAD_RATE
        else:
            tenant.points_enabled, tenant.peso_per_point = values['points_enabled'], rate
            tenant.save(update_fields=['points_enabled', 'peso_per_point'])
            messages.success(request, 'Customer points settings saved.')
            return redirect('customers:points_settings')
    return render(request, 'customers/points_settings.html', {'values': values, 'error': error})
