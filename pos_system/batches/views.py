"""Stock > Expiring: what has expired or is about to."""
from django.shortcuts import render
from django.utils import timezone

from accounts.decorators import feature_required
from .queries import expiring_batches, store_expiring_days
from tenants.middleware import get_current_tenant_id


@feature_required('can_access_stock')
def expiring(request):
    today = timezone.localdate()
    expired, soon = [], []
    for batch in expiring_batches(today):
        batch.days_left = (batch.expiry_date - today).days
        (expired if batch.expiry_date <= today else soon).append(batch)
    return render(request, 'stock/expiring.html', {
        'expired': expired, 'soon': soon, 'store_days': store_expiring_days(get_current_tenant_id()),
        'is_manager': request.user.is_staff or request.user.is_superuser,
    })
