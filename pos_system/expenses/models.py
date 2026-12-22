from django.conf import settings
from django.db import models

from tenants.base_model import TenantModel

# What every store starts with; each store then adds, renames and deletes its own
# (Data Management › Expense Categories). The codes are only for the one-time move
# from the old fixed list (migration 0003).
DEFAULT_CATEGORIES = [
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


class ExpenseCategory(TenantModel):
    """A store's own expense category. Names are unique within a store (any case)."""
    name = models.CharField(max_length=60)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(fields=['tenant_id', 'name'], name='expense_category_unique_name'),
        ]

    def __str__(self):
        return self.name


def seed_default_categories(tenant_id):
    """Give a store the starting categories (a new store, see apps.py)."""
    have = {n.lower() for n in ExpenseCategory.all_objects.filter(tenant_id=tenant_id).values_list('name', flat=True)}
    ExpenseCategory.all_objects.bulk_create([
        ExpenseCategory(tenant_id=tenant_id, name=label) for _, label in DEFAULT_CATEGORIES
        if label.lower() not in have])


class Expense(TenantModel):
    """A store running cost (rent, power, wages...). Main database only, never archived."""
    date = models.DateField(db_index=True)
    # PROTECT: a category in use can't be deleted, so past statements never shift.
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name='expenses')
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
