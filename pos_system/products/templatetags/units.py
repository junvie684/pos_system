from django import template

from products.units import format_stock

register = template.Library()


@register.filter
def stock_text(product, stock=None):
    """'307 kilos · 12 sacks + 7 kilos'. `stock` overrides the product's own (e.g. a count's expected)."""
    return format_stock(product, stock)
