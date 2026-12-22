import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('expenses', '0003_move_categories'),
    ]

    operations = [
        # A default on the old code column, so undoing this migration can add it back to
        # existing rows (0003's reverse then fills in the real codes).
        migrations.AlterField(model_name='expense', name='category',
                              field=models.CharField(default='other', max_length=20)),
        migrations.RemoveField(model_name='expense', name='category'),
        migrations.RenameField(model_name='expense', old_name='category_ref', new_name='category'),
        migrations.AlterField(
            model_name='expense',
            name='category',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='expenses',
                                    to='expenses.expensecategory'),
        ),
    ]
