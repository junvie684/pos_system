"""
The one low-stock rule. A product needs reordering when it is active and its stock
is at or below its reorder level; a product without a level uses its store's
default level (Tenant.default_reorder_level, set by the platform admin; 5 unless
changed). Every low-stock display, the alerts and the restock list go through here.
"""
import threading

from django.db.models import F, Q, Value
from django.db.models.functions import Coalesce
from django.db.models.lookups import LessThanOrEqual

from tenants.middleware import get_current_tenant_id
from tenants.models import DEFAULT_REORDER_LEVEL, Tenant

# Per-request memo of store id -> default level, so a page of products costs one
# query. TenantMiddleware opens and closes it around each request; outside a
# request (scripts, tests) every call reads the store afresh.
_memo = threading.local()


def start_request_memo():
    _memo.levels = {}


def end_request_memo():
    _memo.levels = None


def store_default_level(tenant_id):
    """The store's default reorder level (the old fixed 5 when there's no store)."""
    if not tenant_id:
        return DEFAULT_REORDER_LEVEL
    key = str(tenant_id)
    levels = getattr(_memo, 'levels', None)
    if levels is not None and key in levels:
        return levels[key]
    level = Tenant.objects.filter(pk=tenant_id).values_list('default_reorder_level', flat=True).first()
    if level is None:   # no such store
        level = DEFAULT_REORDER_LEVEL
    if levels is not None:
        levels[key] = level
    return level


def effective_level(product, default=None):
    """The product's own level, else `default` (pass the store's default when looping
    over many products), else the product's store default."""
    if product.reorder_level is not None:
        return product.reorder_level
    return store_default_level(product.tenant_id) if default is None else default


def stock_band(product):
    """'out' (none left), 'low' (at or below the reorder level) or 'in'."""
    sellable = product.sellable_stock
    if sellable <= 0:
        return 'out'
    return 'low' if sellable <= effective_level(product) else 'in'


def needs_reorder(product):
    return product.is_active and product.sellable_stock <= effective_level(product)


def level_expression(default=None):
    """A product's reorder level for querysets: its own, else the current store's default."""
    if default is None:
        default = store_default_level(get_current_tenant_id())
    return Coalesce(F('reorder_level'), Value(default))


def needs_reorder_filter(default=None):
    """The same rule as needs_reorder, for querysets (scoped to the current store)."""
    from batches.queries import sellable_expression
    return Q(is_active=True) & Q(LessThanOrEqual(sellable_expression(), level_expression(default)))


def suggested_order(product, default=None):
    """The reorder quantity if set, else enough to reach twice the level (at least 1)."""
    if product.reorder_quantity:
        return product.reorder_quantity
    return max(2 * effective_level(product, default) - product.sellable_stock, 1)
