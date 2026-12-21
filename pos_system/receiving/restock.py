"""
The restock list: every active product at or below its reorder level, grouped by
the supplier of its latest (non-voided) delivery. Unit cost is the product's list
cost throughout (services.list_cost: its last invoice price before discounts, else its
cost), so the list, its estimates, the CSV and a pre-filled order agree. Four queries
(one is the store's default level), however many products.
"""
from decimal import Decimal
from math import ceil

from django.db.models import F, IntegerField, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce

from products.models import Product, ProductUnit
from batches.queries import sellable_expression
from products.stock_levels import effective_level, needs_reorder_filter, store_default_level, suggested_order
from tenants.middleware import get_current_tenant_id
from .models import Delivery, DeliveryLine, ReturnLine, Supplier, SupplierReturn, received_lines
from .services import LATEST_FIRST, list_cost, with_last_price

ZERO = Decimal('0.00')


def restock_groups(*, supplier_id=None, out_only=False):
    """[{'supplier': Supplier | None, 'rows': [...], 'estimate': Decimal, 'uncosted': int}],
    suppliers by name, 'No supplier yet' (None) last."""
    latest = (received_lines().filter(product=OuterRef('pk'))
              .order_by(*LATEST_FIRST))
    on_order = (DeliveryLine.objects.filter(product=OuterRef('pk'), delivery__status=Delivery.ORDERED)
                .order_by().values('product')
                .annotate(units=Sum(F('ordered_quantity') * F('unit_factor'))).values('units'))
    owed = (ReturnLine.objects.filter(product=OuterRef('pk'),
                                      supplier_return__status=SupplierReturn.FOR_REPLACEMENT)
            .order_by().values('product')
            .annotate(units=Sum(F('quantity') - F('replaced_quantity'))).values('units'))
    default = store_default_level(get_current_tenant_id())   # read once, not per product
    products = (with_last_price(Product.objects.filter(needs_reorder_filter(default)))
                .annotate(sellable=sellable_expression(),
                          on_order=(Coalesce(Subquery(on_order, output_field=IntegerField()), 0)
                                    + Coalesce(Subquery(owed, output_field=IntegerField()), 0)),
                          last_supplier_id=Subquery(latest.values('delivery__supplier_id')[:1]),
                          last_delivered_on=Subquery(latest.values('delivery__delivered_on')[:1]))
                .order_by('name'))
    if out_only:
        products = products.filter(sellable=0)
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
        suggested = max(0, suggested_order(p, default) - p.on_order)
        order_unit = order_units.get(p.pk)
        unit_cost = list_cost(p)
        group['rows'].append({
            'product': p,
            'stock': p.sellable_stock,
            'level': effective_level(p, default),
            'level_is_default': p.reorder_level is None,
            'on_order': p.on_order,
            'suggested': suggested,
            'order_unit': order_unit,
            'order_quantity': suggested if order_unit is None else ceil(suggested / order_unit.factor),
            'unit_cost': unit_cost,
            'last_delivered_on': p.last_delivered_on,
        })
        if unit_cost is None:
            group['uncosted'] += 1
        else:
            group['estimate'] += suggested * unit_cost

    return sorted(groups.values(),
                  key=lambda g: (g['supplier'] is None, (g['supplier'].name.lower() if g['supplier'] else '')))
