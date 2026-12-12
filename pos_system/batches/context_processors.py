from batches.queries import expiring_batches


def expiring_alerts(request):
    """`expiring_count` for the Stock badge in the sidebar: batches expired or expiring soon.
    Counted only for POS users with Stock access (one COUNT query)."""
    user = getattr(request, 'user', None)
    session = getattr(request, 'session', None)
    if not (user and user.is_authenticated and session is not None and session.get('app_type') == 'pos'):
        return {'expiring_count': 0}
    if not getattr(getattr(user, 'profile', None), 'can_access_stock', False):
        return {'expiring_count': 0}
    return {'expiring_count': expiring_batches().count()}
