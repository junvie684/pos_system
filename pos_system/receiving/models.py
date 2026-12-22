"""
Supplier deliveries. A delivery is the record of goods arriving with a supplier's
delivery receipt; saving one adds stock and sets product costs (see services.py).
Deliveries are never edited: a mistake is corrected by voiding and re-entering.
"""
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.auth.models import User
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone

from products.models import Product
from tenants.base_model import TenantModel
from tenants.middleware import get_current_tenant_id
from tenants.models import Tenant

from .discounts import KIND_CHOICES as DISCOUNT_KIND_CHOICES, step_label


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


def next_po_number(tenant_id):
    """Next PO number for a store. Locks the store row; call inside a transaction."""
    list(Tenant.objects.select_for_update(no_key=True).filter(pk=tenant_id))
    highest = Delivery.all_objects.filter(tenant_id=tenant_id).aggregate(m=models.Max('po_number'))['m']
    return (highest or 0) + 1


class Delivery(TenantModel):
    ORDERED, RECEIVED, CANCELLED, VOIDED = 'ordered', 'received', 'cancelled', 'voided'
    STATUS_CHOICES = [(ORDERED, 'Ordered'), (RECEIVED, 'Received'), (CANCELLED, 'Cancelled'), (VOIDED, 'Voided')]

    status         = models.CharField(max_length=10, choices=STATUS_CHOICES, default=ORDERED, db_index=True)
    po_number      = models.PositiveIntegerField(null=True)
    ordered_at     = models.DateTimeField(default=timezone.now)
    ordered_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    received_at    = models.DateTimeField(null=True, blank=True)
    received_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at   = models.DateTimeField(null=True, blank=True)
    cancelled_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancel_reason  = models.CharField(max_length=200, blank=True)
    supplier       = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name='deliveries')
    delivered_on   = models.DateField(null=True, blank=True)  # the date received
    receipt_number = models.CharField(max_length=60, blank=True)
    notes          = models.TextField(blank=True)
    recorded_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    recorded_at    = models.DateTimeField(auto_now_add=True)
    voided_at      = models.DateTimeField(null=True, blank=True)
    voided_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    void_reason    = models.CharField(max_length=200, blank=True)
    discount_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ['-ordered_at', '-pk']
        constraints = [
            models.UniqueConstraint('tenant_id', 'po_number', name='receiving_po_number_per_store'),
        ]

    def __str__(self):
        day = f'{self.delivered_on:%Y-%m-%d}' if self.delivered_on else ''
        return f'{self.po_label} {self.supplier} {day} {self.receipt_number}'.replace('  ', ' ').strip()

    @property
    def po_label(self):
        return f'PO-{self.po_number:04d}' if self.po_number else ''

    def save(self, *args, **kwargs):
        if self.po_number is None:
            if not self.tenant_id:
                self.tenant_id = get_current_tenant_id()
            with transaction.atomic():
                self.po_number = next_po_number(self.tenant_id)
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    @property
    def is_voided(self):
        return self.voided_at is not None


class DeliveryLine(TenantModel):
    delivery      = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='lines')
    product       = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='delivery_lines')
    quantity      = models.PositiveIntegerField(validators=[MinValueValidator(0)])  # received; 0 while Ordered
    unit_cost     = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    # The product's cost just before this delivery set it (None: it had none).
    previous_cost = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    # The unit received in (case, sack), frozen; quantity is in that unit.
    unit          = models.ForeignKey('products.ProductUnit', on_delete=models.SET_NULL, null=True, blank=True)
    unit_name     = models.CharField(max_length=30, blank=True)
    unit_factor   = models.PositiveIntegerField(default=1)
    # What was ordered, frozen at order time (quantity/unit_cost are what arrived).
    ordered_quantity   = models.PositiveIntegerField(default=0)
    ordered_unit_cost  = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    base_unit_at_order = models.CharField(max_length=30, blank=True)
    # This line's share of the invoice discounts, in pesos.
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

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
        if not self.quantity or not self.discount_amount:
            return cost_per_base(self.unit_cost, self.unit_factor)
        return (self.net_total / (self.quantity * self.unit_factor)).quantize(Decimal('0.0001'), ROUND_HALF_UP)

    @property
    def line_total(self):
        return self.quantity * self.unit_cost

    @property
    def net_total(self):
        return self.line_total - self.discount_amount

    @property
    def net_unit_cost(self):
        """The discounted price per line unit, for display."""
        if not self.quantity:
            return self.unit_cost
        return (self.net_total / self.quantity).quantize(Decimal('0.01'), ROUND_HALF_UP)


def received_lines(all_stores=False):
    """Lines of received (not ordered, cancelled or voided) POs that actually arrived."""
    manager = DeliveryLine.all_objects if all_stores else DeliveryLine.objects
    return manager.filter(delivery__status=Delivery.RECEIVED, quantity__gt=0)


class PurchaseEvent(TenantModel):
    KIND_CHOICES = [
        ('created', 'Ordered'), ('edited', 'Edited'), ('received', 'Received'),
        ('created_received', 'Recorded as received'), ('cancelled', 'Cancelled'), ('voided', 'Voided'),
        ('corrected', 'Prices / discount corrected'),
        ('return_created', 'Returned to supplier'), ('return_deducted', 'Return deducted'),
        ('return_replaced', 'Replacement received'), ('return_cancelled', 'Return cancelled'),
    ]
    order = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='events')
    supplier_return = models.ForeignKey('SupplierReturn', on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='events')
    kind  = models.CharField(max_length=20, choices=KIND_CHOICES)
    user  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    at    = models.DateTimeField(auto_now_add=True)
    note  = models.CharField(max_length=200, blank=True)
    data  = models.JSONField(default=dict)

    class Meta:
        ordering = ['at', 'pk']


def log_event(order, kind, user, note='', supplier_return=None, **data):
    return PurchaseEvent.all_objects.create(tenant_id=order.tenant_id, order=order, kind=kind,
                                            user=user, note=note, supplier_return=supplier_return, data=data)


class InvoiceDiscount(TenantModel):
    order    = models.ForeignKey(Delivery, on_delete=models.CASCADE, related_name='discounts')
    position = models.PositiveSmallIntegerField()
    kind     = models.CharField(max_length=10, choices=DISCOUNT_KIND_CHOICES)
    value    = models.DecimalField(max_digits=12, decimal_places=2)
    amount   = models.DecimalField(max_digits=12, decimal_places=2)  # the pesos this step took

    class Meta:
        ordering = ['position', 'pk']

    @property
    def label(self):
        return step_label(self.kind, self.value)


def next_return_number(tenant_id):
    """Next return number for a store. Locks the store row; call inside a transaction."""
    list(Tenant.objects.select_for_update(no_key=True).filter(pk=tenant_id))
    highest = SupplierReturn.all_objects.filter(tenant_id=tenant_id).aggregate(m=models.Max('number'))['m']
    return (highest or 0) + 1


class SupplierReturn(TenantModel):
    DEDUCT, REPLACEMENT = 'deduct', 'replacement'
    DEDUCTING, DEDUCTED, FOR_REPLACEMENT, REPLACED, CANCELLED = (
        'deducting', 'deducted', 'for_replacement', 'replaced', 'cancelled')
    OPEN = (DEDUCTING, FOR_REPLACEMENT)
    METHOD_CHOICES = [(DEDUCT, 'Deduct'), (REPLACEMENT, 'Replacement')]
    STATUS_CHOICES = [(DEDUCTING, 'Deducting'), (DEDUCTED, 'Deducted'), (FOR_REPLACEMENT, 'For replacement'),
                      (REPLACED, 'Replaced'), (CANCELLED, 'Cancelled')]
    REASON_CHOICES = [('damaged', 'Damaged'), ('lacking', 'Lacking / short delivery'),
                      ('defective', 'Defective'), ('other', 'Other')]

    number  = models.PositiveIntegerField(null=True)
    order   = models.ForeignKey(Delivery, on_delete=models.PROTECT, related_name='returns')
    method  = models.CharField(max_length=12, choices=METHOD_CHOICES)
    status  = models.CharField(max_length=16, choices=STATUS_CHOICES, db_index=True)
    reason  = models.CharField(max_length=12, choices=REASON_CHOICES)
    note    = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    deducted_on      = models.DateField(null=True, blank=True)
    deduct_reference = models.CharField(max_length=60, blank=True)
    deducted_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    deducted_at      = models.DateTimeField(null=True, blank=True)
    cancelled_at     = models.DateTimeField(null=True, blank=True)
    cancelled_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancel_reason    = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint('tenant_id', 'number', name='receiving_return_number_per_store'),
        ]

    def __str__(self):
        return self.label

    @property
    def label(self):
        return f'RET-{self.number:04d}' if self.number else ''

    @property
    def total(self):
        return sum((line.value for line in ReturnLine.all_objects.filter(supplier_return=self)), Decimal('0.00'))

    def save(self, *args, **kwargs):
        if self.number is None:
            if not self.tenant_id:
                self.tenant_id = get_current_tenant_id()
            with transaction.atomic():
                self.number = next_return_number(self.tenant_id)
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)


class ReturnLine(TenantModel):
    supplier_return = models.ForeignKey(SupplierReturn, on_delete=models.CASCADE, related_name='lines')
    delivery_line   = models.ForeignKey(DeliveryLine, on_delete=models.PROTECT, related_name='return_lines')
    product         = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='+')
    batch           = models.ForeignKey('batches.Batch', on_delete=models.PROTECT, null=True, blank=True,
                                        related_name='+')
    quantity        = models.PositiveIntegerField()  # base units
    unit_cost       = models.DecimalField(max_digits=12, decimal_places=4)
    value           = models.DecimalField(max_digits=12, decimal_places=2)
    replaced_quantity = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['pk']

    @property
    def remaining(self):
        return self.quantity - self.replaced_quantity


class Replacement(TenantModel):
    return_line = models.ForeignKey(ReturnLine, on_delete=models.CASCADE, related_name='replacements')
    quantity    = models.PositiveIntegerField()  # base units
    received_on = models.DateField()
    came_with   = models.ForeignKey(Delivery, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    batch       = models.OneToOneField('batches.Batch', on_delete=models.PROTECT, null=True, blank=True,
                                       related_name='replacement')
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    recorded_at = models.DateTimeField(auto_now_add=True)


def returnable(line):
    """Base units of a received line that can still be returned (replacements don't restore it)."""
    returned = (ReturnLine.all_objects.filter(delivery_line=line)
                .exclude(supplier_return__status=SupplierReturn.CANCELLED)
                .aggregate(t=models.Sum('quantity'))['t'] or 0)
    return line.quantity * line.unit_factor - returned


def shows_amount_to_pay(order, returns=None):
    """Amount to pay is shown (PO page and its return pages) only for a received PO with a
    deduct return that isn't cancelled. returns: the PO's returns if already loaded."""
    if order.status != Delivery.RECEIVED:
        return False
    if returns is None:
        return (SupplierReturn.all_objects.filter(order=order, method=SupplierReturn.DEDUCT)
                .exclude(status=SupplierReturn.CANCELLED).exists())
    return any(r.method == SupplierReturn.DEDUCT and r.status != SupplierReturn.CANCELLED for r in returns)


def amount_to_pay(order):
    """What is owed on a PO: lines less invoice discounts less returns taken off the bill."""
    gross = sum((line.line_total for line in DeliveryLine.all_objects.filter(delivery=order)), Decimal('0.00'))
    deducted = ReturnLine.all_objects.filter(
        supplier_return__order=order,
        supplier_return__status__in=(SupplierReturn.DEDUCTING, SupplierReturn.DEDUCTED),
    ).aggregate(t=models.Sum('value'))['t'] or Decimal('0.00')
    return gross - order.discount_total - deducted
