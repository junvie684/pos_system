import threading
from contextlib import contextmanager

from tenants.models import Tenant

_thread_locals = threading.local()


def get_current_tenant_id():
    return getattr(_thread_locals, 'tenant_id', None)


@contextmanager
def tenant_context(tenant_id):
    """Scope TenantManager queries to one store outside a request (scripts, tests)."""
    previous = get_current_tenant_id()
    _thread_locals.tenant_id = str(tenant_id) if tenant_id else None
    try:
        yield
    finally:
        _thread_locals.tenant_id = previous


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from products.stock_levels import end_request_memo, start_request_memo  # avoids an import cycle
        _thread_locals.tenant_id = None

        # The store comes only from the signed-in session, set at POS login.
        tenant_id = request.session.get('tenant_id')

        # ✅ Kick out already-logged-in users if tenant was deactivated
        if tenant_id and request.user.is_authenticated:
            try:
                tenant = Tenant.objects.get(id=tenant_id)
                if not tenant.is_active:
                    from django.contrib.auth import logout
                    logout(request)
                    from django.shortcuts import redirect
                    return redirect('/accounts/login/?deactivated=1')
            except Tenant.DoesNotExist:
                pass

        _thread_locals.tenant_id = tenant_id
        start_request_memo()
        try:
            return self.get_response(request)
        finally:
            # Never let one request's store leak into whatever runs next on this thread.
            _thread_locals.tenant_id = None
            end_request_memo()