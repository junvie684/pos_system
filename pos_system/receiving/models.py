"""
Supplier deliveries. A delivery is the record of goods arriving with a supplier's
delivery receipt; saving one adds stock and sets product costs (see services.py).
Deliveries are never edited: a mistake is corrected by voiding and re-entering.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.auth.models import User
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower

from products.models import Product
from tenants.base_model import TenantModel


def cost_per_base(unit_cost, factor):
    """What one base unit cost, when `factor` of them were bought at `unit_cost`."""
    return (unit_cost / factor).quantize(Decimal('0.0001'), ROUND_HALF_UP)


# Offered as suggestions in the supplier form, along with terms already in use.
DEFAULT_PAYMENT_TERMS = ['Cash', 'GCash', 'PDC']


class Supplier(TenantModel):
    name           = models.CharField(max_length=120)
    contact_person = models.CharField('Contact person / agent', max_length=120, blank=True)
    payment_term   = models.CharField(max_length=60, blank=True)  # free text: Cash, GCash, PDC...
    phone          = models.CharField(max_length=40, blank=True)
    note           = models.TextField(blank=True)
    is_active      = models.BooleanField(default=True)
    created_at     = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(Lower('name'), 'tenant_id', name='receiving_supplier_name_per_store'),
        ]

    def __str__(self):
        return self.name


class Delivery(TenantModel):
    supplier       = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name='deliveries')
    delivered_on   = models.DateField()
    receipt_number = models.CharField(max_length=60, blank=True)
    notes          = models.TextField(blank=True)
    recorded_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    recorded_at    = models.DateTimeField(auto_now_add=True)
    voided_at      = models.DateTimeField(null=True, blank=True)
    voided_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    void_reason    = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-delivered_on', '-recorded_at', '-pk']

    def __str__(self):
        return f'{self.supplier} {self.delivered_on:%Y-%m-%d} {self.receipt_number}'.strip()

    @property
    def is_voided(self):
        return self.voided_at is not None

    @property
    def total_cost(self):
        return sum((line.line_total for line in self.lines.all()), Decimal('0.00'))


class DeliveryLine(TenantModel):
    delivery      = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='lines')
    product       = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='delivery_lines')
    quantity      = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_cost     = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    # The product's cost just before this delivery set it (None: it had none).
    previous_cost = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    # The unit received in (case, sack), frozen; quantity is in that unit.
    unit          = models.ForeignKey('products.ProductUnit', on_delete=models.SET_NULL, null=True, blank=True)
    unit_name     = models.CharField(max_length=30, blank=True)
    unit_factor   = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['pk']
        constraints = [
            models.UniqueConstraint('delivery', 'product', name='receiving_one_line_per_product'),
        ]

    def __str__(self):
        return f'{self.quantity} × {self.product} @ {self.unit_cost}'

    @property
    def base_quantity(self):
        return self.quantity * self.unit_factor

    @property
    def cost_per_base(self):
        """unit_cost per base unit, at 4 places (what the product's cost was set to)."""
        return cost_per_base(self.unit_cost, self.unit_factor)

    @property
    def line_total(self):
        return self.quantity * self.unit_cost
