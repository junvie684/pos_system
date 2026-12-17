"""Every existing store starts with Cash, GCash and PDC (new stores get them in apps.py)."""
from django.db import migrations

DEFAULTS = ['Cash', 'GCash', 'PDC']


def forwards(apps, schema_editor):
    Tenant = apps.get_model('tenants', 'Tenant')
    PaymentTerm = apps.get_model('receiving', 'PaymentTerm')
    for tenant_id in Tenant.objects.values_list('id', flat=True):
        have = {n.lower() for n in PaymentTerm.objects.filter(tenant_id=tenant_id).values_list('name', flat=True)}
        PaymentTerm.objects.bulk_create([PaymentTerm(tenant_id=tenant_id, name=n) for n in DEFAULTS if n.lower() not in have])


class Migration(migrations.Migration):

    dependencies = [
        ('receiving', '0003_payment_terms'),
        ('tenants', '0012_tenant_expiring_soon_days'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
