from products.models import Product
from products.stock_levels import needs_reorder_filter


def reorder_alerts(request):
    """`reorder_count` for the sidebar badge: products at or below their reorder
    level. Counted only for POS users with the Receiving switch (one COUNT query)."""
    user = getattr(request, 'user', None)
    session = getattr(request, 'session', None)
    if not (user and user.is_authenticated and session is not None and session.get('app_type') == 'pos'):
        return {'reorder_count': 0}
    if not getattr(getattr(user, 'profile', None), 'can_access_receiving', False):
        return {'reorder_count': 0}
    return {'reorder_count': Product.objects.filter(needs_reorder_filter()).count()}
