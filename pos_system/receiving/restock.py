"""
The restock list: every active product at or below its reorder level, grouped by
the supplier of its latest (non-voided) delivery. Unit cost is the product's own
cost throughout, so the list, its estimates, the CSV and a pre-filled delivery
agree. Three queries, however many products.
"""
from decimal import Decimal
from math import ceil

from django.db.models import OuterRef, Subquery

from products.models import Product, ProductUnit
from products.stock_levels import DEFAULT_REORDER_LEVEL, needs_reorder_filter, suggested_order
from .models import DeliveryLine, Supplier
from .services import LATEST_FIRST

ZERO = Decimal('0.00')


def restock_groups(*, supplier_id=None, out_only=False):
    """[{'supplier': Supplier | None, 'rows': [...], 'estimate': Decimal, 'uncosted': int}],
    suppliers by name, 'No supplier yet' (None) last."""
    latest = (DeliveryLine.objects.filter(product=OuterRef('pk'), delivery__voided_at__isnull=True)
              .order_by(*LATEST_FIRST))
    products = (Product.objects.filter(needs_reorder_filter())
                .annotate(last_supplier_id=Subquery(latest.values('delivery__supplier_id')[:1]),
                          last_delivered_on=Subquery(latest.values('delivery__delivered_on')[:1]))
                .order_by('name'))
    if out_only:
        products = products.filter(stock=0)
    if supplier_id:
        products = products.filter(last_supplier_id=supplier_id)
    products = list(products)

    # The unit each product is ordered in: its active receiving unit (a flag left on an
    # inactive unit is ignored).
    order_units = {}
    for unit in ProductUnit.objects.filter(product__in=products, is_active=True, for_receiving=True):
        order_units.setdefault(unit.product_id, unit)

    suppliers = Supplier.objects.in_bulk({p.last_supplier_id for p in products} - {None})
    groups = {}
    for p in products:
        group = groups.setdefault(p.last_supplier_id, {
            'supplier': suppliers.get(p.last_supplier_id), 'rows': [], 'estimate': ZERO, 'uncosted': 0,
        })
        suggested = suggested_order(p)
        order_unit = order_units.get(p.pk)
        group['rows'].append({
            'product': p,
            'stock': p.stock,
            'level': DEFAULT_REORDER_LEVEL if p.reorder_level is None else p.reorder_level,
            'level_is_default': p.reorder_level is None,
            'suggested': suggested,
            'order_unit': order_unit,
            'order_quantity': suggested if order_unit is None else ceil(suggested / order_unit.factor),
            'unit_cost': p.cost,
            'last_delivered_on': p.last_delivered_on,
        })
        if p.cost is None:
            group['uncosted'] += 1
        else:
            group['estimate'] += suggested * p.cost

    return sorted(groups.values(),
                  key=lambda g: (g['supplier'] is None, (g['supplier'].name.lower() if g['supplier'] else '')))
