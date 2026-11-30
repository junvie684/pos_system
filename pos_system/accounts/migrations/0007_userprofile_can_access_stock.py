from django.db import migrations, models
from django.db.models import Q


def grant_to_admins_and_managers(apps, schema_editor):
    """Admins and managers can log losses and count from day one; cashiers need the switch."""
    UserProfile = apps.get_model('accounts', 'UserProfile')
    (UserProfile._base_manager
        .filter(Q(user__is_staff=True) | Q(user__is_superuser=True))
        .update(can_access_stock=True))


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0006_userprofile_can_access_receiving'),
    ]

    operations = [
        migrations.AddField(
            model_name='userprofile',
            name='can_access_stock',
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(grant_to_admins_and_managers, migrations.RunPython.noop),
    ]
