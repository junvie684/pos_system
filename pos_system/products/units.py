"""Helpers for product units (case, sack...) shared by forms, sales and receiving."""
from .models import Product, ProductUnit

UNAVAILABLE = 'A unit in the sale is no longer available. Please re-add the item.'


class UnitError(Exception):
    def __init__(self, errors):
        super().__init__(errors)
        self.errors = errors


def barcode_in_use(tenant_id, code, *, exclude_product_id=None, exclude_unit_id=None):
    """Name of the product that already uses `code` in this store (as its own barcode
    or a unit's), else None. A blank code is never in use."""
    code = (code or '').strip()
    if not code:
        return None
    products = Product.all_objects.filter(tenant_id=tenant_id, barcode=code)
    if exclude_product_id:
        products = products.exclude(pk=exclude_product_id)
    owner = products.first()
    if owner:
        return owner.name
    units = ProductUnit.all_objects.filter(tenant_id=tenant_id, barcode=code).select_related('product')
    if exclude_unit_id:
        units = units.exclude(pk=exclude_unit_id)
    unit = units.first()
    return unit.product.name if unit else None


def _active_units(product):
    return list(ProductUnit.all_objects.filter(product=product, is_active=True))


def unit_payloads(product, units=None):
    """`units`: the product's active units if already fetched (e.g. prefetched for a grid)."""
    units = _active_units(product) if units is None else units
    return [{'id': u.pk, 'name': u.name, 'factor': u.factor, 'price': f'{u.price:.2f}',
             'barcode': u.barcode or ''} for u in units]


def resolve_unit(product, unit_id):
    """The active ProductUnit of `product` with this id; None means the base unit."""
    if unit_id is None:
        return None
    for unit in _active_units(product):
        if unit.pk == unit_id:
            return unit
    raise UnitError({'__all__': [UNAVAILABLE]})


def _count(n, name):
    return f'{n} {name}' if n == 1 else f'{n} {name}s'


def format_stock(product, stock=None):
    """'307 kilos · 12 sacks + 7 kilos': stock in base units, plus the largest unit's breakdown.
    A batch-tracked product's own stock also says how much of it has expired: '30 pieces (6 expired)'.
    (An explicit `stock`, e.g. a count's expected, is formatted as given.)"""
    text = _format_pieces(product, product.stock if stock is None else stock)
    if stock is None and product.track_batches:
        sellable = product.sellable_stock
        if product.stock > sellable:
            text += f' ({product.stock - sellable} expired)'
    return text


def _format_pieces(product, stock):
    base = _count(stock, product.base_unit)
    units = _active_units(product)
    if not units:
        return base
    big = max(units, key=lambda u: (u.factor, u.pk))
    whole, rest = divmod(stock, big.factor)
    if not whole:
        return base
    text = f'{base} · {_count(whole, big.name.lower())}'
    return f'{text} + {_count(rest, product.base_unit)}' if rest else text
