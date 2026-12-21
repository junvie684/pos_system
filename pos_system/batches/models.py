"""
Batch tracking. A batch is a lot of one product received together, with its own expiry
date and remaining quantity. Products with `track_batches` sell their stock
first-expiring-first; SaleItemBatch and AdjustmentBatch record which batches a sale line
or stock adjustment drew from, so refunds and voids can put pieces back where they came from.
"""
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from products.models import Product
from tenants.base_model import TenantModel


class Batch(TenantModel):
    SOURCES = [('delivery', 'Delivery'), ('opening', 'Opening stock'), ('adjustment', 'Adjustment'),
               ('replacement', 'Replacement')]

    product            = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='batches')
    batch_number       = models.CharField(max_length=60, blank=True)
    expiry_date        = models.DateField(null=True, blank=True)
    received_on        = models.DateField()
    quantity_received  = models.PositiveIntegerField()
    quantity_remaining = models.PositiveIntegerField()
    unit_cost          = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    source             = models.CharField(max_length=12, choices=SOURCES)
    delivery_line      = models.OneToOneField('receiving.DeliveryLine', on_delete=models.PROTECT,
                                              null=True, blank=True, related_name='batch')
    created_at         = models.DateTimeField(auto_now_add=True)
    edited_by          = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    edited_at          = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['pk']

    def __str__(self):
        return f'{self.product} {self.batch_number or "#" + str(self.pk)}'

    @property
    def is_expired(self):
        return self.expiry_date is not None and self.expiry_date <= timezone.localdate()


class SaleItemBatch(TenantModel):
    """Pieces of a sale line taken from a batch (in base units)."""
    sale_item         = models.ForeignKey('sales.SaleItem', on_delete=models.CASCADE, related_name='batch_pieces')
    batch             = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name='+')
    base_quantity     = models.PositiveIntegerField()
    refunded_quantity = models.PositiveIntegerField(default=0)


class AdjustmentBatch(TenantModel):
    """Pieces of a stock adjustment applied to a batch; signed like the adjustment."""
    adjustment    = models.ForeignKey('stock.StockAdjustment', on_delete=models.CASCADE, related_name='batch_pieces')
    batch         = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name='+')
    base_quantity = models.IntegerField()
