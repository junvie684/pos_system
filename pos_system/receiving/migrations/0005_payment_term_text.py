"""Payment term becomes free text on the supplier: each supplier keeps its term's name,
and the store-managed PaymentTerm list goes away."""
from django.db import migrations, models


def copy_names(apps, schema_editor):
    Supplier = apps.get_model('receiving', 'Supplier')
    for s in Supplier.objects.exclude(payment_term=None).select_related('payment_term'):
        s.payment_term_text = s.payment_term.name
        s.save(update_fields=['payment_term_text'])


class Migration(migrations.Migration):

    dependencies = [
        ('receiving', '0004_seed_payment_terms'),
    ]

    operations = [
        migrations.AddField('supplier', 'payment_term_text', models.CharField(max_length=60, blank=True, default='')),
        migrations.RunPython(copy_names, migrations.RunPython.noop),
        migrations.RemoveField('supplier', 'payment_term'),
        migrations.DeleteModel('PaymentTerm'),
        migrations.RenameField('supplier', 'payment_term_text', 'payment_term'),
        migrations.AlterField('supplier', 'payment_term', models.CharField(max_length=60, blank=True)),
    ]
