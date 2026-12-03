# price_checker/views.py
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.views.decorators.http import require_GET
from products.models import Product, ProductUnit
from products.stock_levels import stock_band
from tenants.models import Tenant

# The kiosk is public, so it shows a stock band rather than the exact count.
def stock_status(product):
    """'out', 'low' (at or below the product's reorder level) or 'in'."""
    return stock_band(product)


def kiosk(request, store_slug):
    tenant = get_object_or_404(Tenant, slug=store_slug, is_active=True)
    return render(request, 'price_checker/kiosk.html', {'store': tenant})


@require_GET
def api_lookup(request, store_slug, barcode):
    # The store comes from the URL: the kiosk is used without signing in.
    tenant = get_object_or_404(Tenant, slug=store_slug, is_active=True)

    # Use all_objects to bypass TenantManager, filter manually
    product = Product.all_objects.filter(
        barcode=barcode, is_active=True, tenant_id=tenant.id).first()
    if product is None:
        # Not a product barcode: it may be an active unit's, of an active product.
        unit = ProductUnit.all_objects.select_related('product').filter(
            barcode=barcode, is_active=True, tenant_id=tenant.id,
            product__is_active=True, product__tenant_id=tenant.id).first()
        if unit is None:
            return JsonResponse({'found': False}, status=404)
        product = unit.product

    units = ProductUnit.all_objects.filter(
        product=product, tenant_id=tenant.id, is_active=True)

    return JsonResponse({
        'found'         : True,
        'name'          : product.name,
        'price'         : str(product.price),
        'base_unit'     : product.base_unit,
        'units'         : [{'name': u.name, 'price': str(u.price)} for u in units],
        'stock_status'  : stock_status(product),
        'image'         : (request.build_absolute_uri(product.image.url)
                           if tenant.product_images and product.image else None),
        'promo_text'    : None,
    })