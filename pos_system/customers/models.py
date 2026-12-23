from django.contrib.auth.models import User
from django.db import models
from tenants.base_model import TenantModel

# Kinds of points ledger entry.
EARNED = 'earned'
CLAIMED = 'claimed'
EARN_BACK = 'earn_back'
CLAIM_BACK = 'claim_back'
ADJUSTMENT = 'adjustment'
KINDS = [
    (EARNED, 'Earned'),
    (CLAIMED, 'Freebie claimed'),
    (EARN_BACK, 'Refund: points taken back'),
    (CLAIM_BACK, 'Refund: freebie points returned'),
    (ADJUSTMENT, 'Adjustment'),
]


class Customer(TenantModel):
    name       = models.CharField(max_length=200)
    email      = models.EmailField(blank=True, null=True)
    phone      = models.CharField(max_length=20, blank=True)
    address    = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('tenant_id', 'email')

    def __str__(self):
        return self.name


class PointsEntry(TenantModel):
    """One change to a customer's points. The balance is the sum of the entries,
    so rows are only ever added."""
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='points_entries')
    points = models.IntegerField()   # signed
    kind = models.CharField(max_length=20, choices=KINDS)
    # The sale id and OR number are copied, not linked: sales move to the archive database.
    sale_id = models.PositiveIntegerField(null=True, blank=True)
    or_number = models.PositiveIntegerField(null=True, blank=True)
    reason = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_by_name = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['tenant_id', 'customer'], name='points_store_customer')]

    def __str__(self):
        return f'{self.points:+d} {self.get_kind_display()}'
