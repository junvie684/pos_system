"""
The one low-stock rule. A product needs reordering when it is active and its stock
is at or below its reorder level; a product without a level uses
DEFAULT_REORDER_LEVEL (the store's old fixed rule). Every low-stock display, the
alerts and the restock list go through here.
"""
from django.db.models import F, Q, Value
from django.db.models.functions import Coalesce

DEFAULT_REORDER_LEVEL = 5


def effective_level(product):
    return DEFAULT_REORDER_LEVEL if product.reorder_level is None else product.reorder_level


def stock_band(product):
    """'out' (none left), 'low' (at or below the reorder level) or 'in'."""
    if product.stock <= 0:
        return 'out'
    return 'low' if product.stock <= effective_level(product) else 'in'


def needs_reorder(product):
    return product.is_active and product.stock <= effective_level(product)


def needs_reorder_filter():
    """The same rule as needs_reorder, for querysets."""
    return Q(is_active=True) & Q(stock__lte=Coalesce(F('reorder_level'), Value(DEFAULT_REORDER_LEVEL)))


def suggested_order(product):
    """The reorder quantity if set, else enough to reach twice the level (at least 1)."""
    if product.reorder_quantity:
        return product.reorder_quantity
    return max(2 * effective_level(product) - product.stock, 1)
