"""The VAT lines on a receipt, from the tax the sale was rung with (Sale.tax_type /
vat_rate, copied onto archived sales). Prices are VAT-inclusive, so the VAT is
broken out of the total; a non-VAT store's receipt shows no VAT lines."""
from decimal import Decimal

from tenants.models import TAX_VAT


def receipt_tax(sale):
    """{'vatable_sale', 'vat_amount', 'vat_label'} for a VAT sale, or None (non-VAT)."""
    if sale.tax_type != TAX_VAT:
        return None
    rate = sale.vat_rate
    vatable = sale.total / (1 + rate / Decimal('100'))
    return {'vatable_sale': vatable, 'vat_amount': sale.total - vatable, 'vat_label': rate_text(rate)}


def rate_text(rate):
    """12.00 → '12', 12.50 → '12.5'."""
    return format(rate.normalize(), 'f')
