"""Query expressions for batch tracking."""
from django.db.models import Case, F, OuterRef, PositiveIntegerField, Q, Subquery, Sum, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from batches.models import Batch


def sellable_expression(today=None):
    """Sellable stock for querysets: a tracked product's unexpired batch pieces, else `stock`."""
    today = today or timezone.localdate()
    good = (Batch.all_objects.filter(product=OuterRef('pk'), quantity_remaining__gt=0)
            .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gt=today))
            .order_by().values('product').annotate(t=Sum('quantity_remaining')).values('t'))
    return Case(
        When(track_batches=True, then=Coalesce(Subquery(good, output_field=PositiveIntegerField()), 0)),
        default=F('stock'),
        output_field=PositiveIntegerField(),
    )


def store_expiring_days(tenant_id):
    """The store's "expiring soon" window in days (30 when there's no store)."""
    from tenants.models import Tenant
    days = Tenant.objects.filter(pk=tenant_id).values_list('expiring_soon_days', flat=True).first() if tenant_id else None
    return 30 if days is None else days


def expiring_batches(today=None):
    """The current store's batches that need attention: tracked products' batches with stock left
    and an expiry date that has passed or falls within the window (the product's own
    "expiring soon" days, else the store's). Soonest first."""
    from datetime import timedelta
    from products.models import Product
    from tenants.middleware import get_current_tenant_id
    today = today or timezone.localdate()
    store_days = store_expiring_days(get_current_tenant_id())
    overrides = set(Product.objects.filter(track_batches=True, expiring_soon_days__isnull=False)
                    .values_list('expiring_soon_days', flat=True))
    due = Q(product__expiring_soon_days__isnull=True, expiry_date__lte=today + timedelta(days=store_days))
    for days in overrides:
        due |= Q(product__expiring_soon_days=days, expiry_date__lte=today + timedelta(days=days))
    return (Batch.objects.filter(product__track_batches=True, quantity_remaining__gt=0,
                                 expiry_date__isnull=False)
            .filter(due).select_related('product').order_by('expiry_date', 'pk'))
