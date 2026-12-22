from django.conf import settings
from django.db import models

from tenants.base_model import TenantModel


class CashDrop(TenantModel):
    """Cash taken out of a till and handed to a manager. Never deleted, only voided.
    Main database only, never archived.

    The *_name copies keep the record readable after a user is removed."""
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                related_name='cash_drops')
    cashier_name = models.CharField(max_length=150)
    counter_no = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    collected_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                     related_name='cash_drops_collected')
    collected_by_name = models.CharField(max_length=150)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                    related_name='+')
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name='+')
    voided_by_name = models.CharField(max_length=150, blank=True)
    void_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='cashdrop_amount_positive'),
            models.CheckConstraint(condition=models.Q(counter_no__gte=1, counter_no__lte=99),
                                   name='cashdrop_counter_range'),
        ]

    def __str__(self):
        return f'{self.cashier_name}: {self.amount} (counter {self.counter_no})'

    @property
    def is_voided(self):
        return self.voided_at is not None
