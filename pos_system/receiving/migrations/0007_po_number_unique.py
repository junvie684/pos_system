from django.db import migrations, models


class Migration(migrations.Migration):
    """Separate from 0006: on PostgreSQL the data step there leaves pending foreign-key trigger
    events, which block ALTER TABLE in the same transaction."""

    dependencies = [
        ('receiving', '0006_purchase_orders'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='delivery',
            constraint=models.UniqueConstraint(models.F('tenant_id'), models.F('po_number'), name='receiving_po_number_per_store'),
        ),
    ]
