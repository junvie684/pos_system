from django.conf import settings
from django.db import models

from tenants.base_model import TenantModel

CATEGORIES = [
    ('rent', 'Rent'),
    ('electricity', 'Electricity'),
    ('water', 'Water'),
    ('internet', 'Internet & phone'),
    ('salaries', 'Salaries & wages'),
    ('delivery', 'Delivery & shipping'),
    ('supplies', 'Supplies'),
    ('repairs', 'Repairs & maintenance'),
    ('permits', 'Permits & taxes'),
    ('other', 'Other'),
]
CATEGORY_LABELS = dict(CATEGORIES)


class Expense(TenantModel):
    """A store running cost (rent, power, wages...). Main database only, never archived."""
    date = models.DateField(db_index=True)
    category = models.CharField(max_length=20, choices=CATEGORIES)
    name = models.CharField(max_length=120)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name='expenses_added')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                   related_name='expenses_changed')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', '-pk']

    def __str__(self):
        return f'{self.name} ({self.date})'
