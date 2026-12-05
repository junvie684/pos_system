"""The store's "Receipts" switch (Tenant.receipts_enabled), set by the platform admin."""
from tenants.models import Tenant


def receipts_on(tenant_id):
    """True when the store shows and prints receipts (the default)."""
    value = Tenant.objects.filter(pk=tenant_id).values_list('receipts_enabled', flat=True).first()
    return value is not False
