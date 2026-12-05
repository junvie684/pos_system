from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenants', '0010_tenant_product_images'),
    ]

    operations = [
        migrations.AddField(
            model_name='tenant',
            name='receipts_enabled',
            field=models.BooleanField(default=True),
        ),
    ]
