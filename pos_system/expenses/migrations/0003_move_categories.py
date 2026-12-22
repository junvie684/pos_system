"""Every store gets the starting categories, and each expense moves from its old
fixed code to its store's category of the same name (an unknown code to Other)."""
from django.db import migrations

DEFAULTS = [
    ('rent', 'Rent'), ('electricity', 'Electricity'), ('water', 'Water'), ('internet', 'Internet & phone'),
    ('salaries', 'Salaries & wages'), ('delivery', 'Delivery & shipping'), ('supplies', 'Supplies'),
    ('repairs', 'Repairs & maintenance'), ('permits', 'Permits & taxes'), ('other', 'Other'),
]
LABELS = dict(DEFAULTS)


def forwards(apps, schema_editor):
    Tenant = apps.get_model('tenants', 'Tenant')
    Expense = apps.get_model('expenses', 'Expense')
    ExpenseCategory = apps.get_model('expenses', 'ExpenseCategory')

    stores = set(Tenant.objects.values_list('id', flat=True)) | set(
        Expense.objects.values_list('tenant_id', flat=True).distinct())
    for tenant_id in stores:
        by_name = {}
        for _, label in DEFAULTS:
            by_name[label], _ = ExpenseCategory.objects.get_or_create(tenant_id=tenant_id, name=label)
        for expense in Expense.objects.filter(tenant_id=tenant_id):
            expense.category_ref = by_name[LABELS.get(expense.category, 'Other')]
            expense.save(update_fields=['category_ref'])


def backwards(apps, schema_editor):
    Expense = apps.get_model('expenses', 'Expense')
    codes = {label: code for code, label in DEFAULTS}
    for expense in Expense.objects.select_related('category_ref'):
        expense.category = codes.get(expense.category_ref.name, 'other') if expense.category_ref else 'other'
        expense.save(update_fields=['category'])


class Migration(migrations.Migration):

    dependencies = [
        ('expenses', '0002_expensecategory'),
        ('tenants', '0012_tenant_expiring_soon_days'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
