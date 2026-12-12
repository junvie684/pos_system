"""
Stock adjustments and counts. An adjustment records a stock change that isn't a sale,
refund or delivery (damaged, expired, missing, other, or a count correction). A count
compares what's on the shelf with the system; applying it turns the differences into
count-correction adjustments (see services.py). Nothing here is edited after the fact:
a mistaken adjustment is voided.
"""
from django.contrib.auth.models import User
from django.db import models

from products.models import Product
from tenants.base_model import TenantModel

REASONS = [
    ('damaged', 'Damaged'),
    ('expired', 'Expired'),
    ('missing', 'Missing'),
    ('other', 'Other'),
    ('count', 'Count correction'),
]
LOSS_REASONS = ('damaged', 'expired', 'missing', 'other')


class StockCount(TenantModel):
    STATUSES = [('open', 'Open'), ('applied', 'Applied'), ('cancelled', 'Cancelled')]

    name         = models.CharField(max_length=160)
    status       = models.CharField(max_length=10, choices=STATUSES, default='open')
    created_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at   = models.DateTimeField(auto_now_add=True)
    applied_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    applied_at   = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return self.name

    @property
    def is_open(self):
        return self.status == 'open'


class StockCountLine(TenantModel):
    count      = models.ForeignKey(StockCount, on_delete=models.CASCADE, related_name='lines')
    product    = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='count_lines')
    # Stock the system expected at the moment this line was counted; empty until then.
    expected   = models.PositiveIntegerField(null=True, blank=True)
    counted    = models.PositiveIntegerField(null=True, blank=True)
    counted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    counted_at = models.DateTimeField(null=True, blank=True)
    # Expiry date for a surplus found on a batch-tracked product (the new batch's expiry).
    surplus_expiry = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['product__name', 'pk']
        constraints = [
            models.UniqueConstraint('count', 'product', name='stock_one_line_per_product'),
        ]

    def __str__(self):
        return f'{self.product}: {self.counted if self.is_counted else "not counted"}'

    @property
    def is_counted(self):
        return self.counted is not None

    @property
    def difference(self):
        return None if self.counted is None or self.expected is None else self.counted - self.expected


class StockAdjustment(TenantModel):
    product         = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='adjustments')
    # Signed: losses are negative; count corrections either way. Never zero.
    quantity_change = models.IntegerField()
    reason          = models.CharField(max_length=10, choices=REASONS)
    note            = models.CharField(max_length=200, blank=True)
    # The product's cost when this was recorded (None: it had none).
    unit_cost       = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    count           = models.ForeignKey(StockCount, on_delete=models.PROTECT, null=True, blank=True,
                                        related_name='adjustments')
    recorded_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    recorded_at     = models.DateTimeField(auto_now_add=True)
    voided_at       = models.DateTimeField(null=True, blank=True)
    voided_by       = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    void_reason     = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-recorded_at', '-pk']

    def __str__(self):
        return f'{self.quantity_change:+d} {self.product} ({self.get_reason_display()})'

    @property
    def is_voided(self):
        return self.voided_at is not None

    @property
    def value(self):
        return None if self.unit_cost is None else abs(self.quantity_change) * self.unit_cost
