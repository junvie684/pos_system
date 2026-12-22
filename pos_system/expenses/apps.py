from django.apps import AppConfig
from django.db.models.signals import post_save


def _seed_new_store(sender, instance, created, **kwargs):
    if created:
        from .models import seed_default_categories
        seed_default_categories(instance.id)


class ExpensesConfig(AppConfig):
    name = 'expenses'

    def ready(self):
        from tenants.models import Tenant
        post_save.connect(_seed_new_store, sender=Tenant, dispatch_uid='expenses_seed_new_store')
