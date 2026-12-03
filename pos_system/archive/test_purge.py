"""Deleting old archived sales: off unless the platform admin turns it on for a store,
never before 5 years, and only that store's archived sales past its archive retention."""
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase
from django.utils import timezone

from archive.models import (ArchivedRefund, ArchivedRefundItem, ArchivedSale, ArchivedSaleDiscount,
                            ArchivedSaleItem)
from archive.services import purge_archive, retention_status
from tenants.models import Tenant
from tenants.test_utils import PASSWORD, make_platform_admin, make_tenant, make_user, pos_login

BOTH_DBS = {'default', 'archive'}
_next_id = [1000]


def archived_sale(store, days_old):
    """An archived sale `days_old` days old, with a line, a discount and a refund."""
    _next_id[0] += 1
    when = timezone.now() - timedelta(days=days_old)
    sale = ArchivedSale.all_objects.create(id=_next_id[0], tenant_id=store.id, status='completed',
                                           payment_method='cash', total=Decimal('90.00'), created_at=when)
    ArchivedSaleItem.all_objects.create(tenant_id=store.id, sale=sale, product_name='Pandesal',
                                        quantity=2, unit_price=Decimal('50.00'), discount=Decimal('10.00'))
    ArchivedSaleDiscount.all_objects.create(tenant_id=store.id, sale=sale, kind='amount', value=Decimal('10.00'),
                                            amount=Decimal('10.00'), reason='promo', created_at=when)
    refund = ArchivedRefund.all_objects.create(tenant_id=store.id, sale=sale, refunded_at=when,
                                               total=Decimal('45.00'))
    ArchivedRefundItem.all_objects.create(tenant_id=store.id, refund=refund, product_name='Pandesal',
                                          quantity=1, unit_price=Decimal('50.00'))
    return sale


def settings(store, **fields):
    Tenant.objects.filter(pk=store.pk).update(**fields)
    store.refresh_from_db()


class PurgeServiceTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.store = make_tenant('store-a')
        self.other = make_tenant('store-b')
        self.old = archived_sale(self.store, 1826)      # just past 5 years
        self.recent = archived_sale(self.store, 1824)   # just inside
        self.elsewhere = archived_sale(self.other, 4000)

    def remaining(self, store):
        return set(ArchivedSale.all_objects.filter(tenant_id=store.id).values_list('pk', flat=True))

    def test_off_by_default_deletes_nothing(self):
        self.assertFalse(self.store.purge_archive)
        self.assertEqual(purge_archive(self.store), 0)
        self.assertEqual(self.remaining(self.store), {self.old.pk, self.recent.pk})

    def test_deletes_only_sales_past_the_cutoff_with_everything_attached(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        self.assertEqual(purge_archive(self.store), 1)
        self.assertEqual(self.remaining(self.store), {self.recent.pk})
        for model, field in [(ArchivedSaleItem, 'sale_id'), (ArchivedSaleDiscount, 'sale_id'),
                             (ArchivedRefund, 'sale_id'), (ArchivedRefundItem, 'refund__sale_id')]:
            self.assertFalse(model.all_objects.filter(**{field: self.old.pk}).exists(), model.__name__)
            self.assertTrue(model.all_objects.filter(**{field: self.recent.pk}).exists(), model.__name__)
        self.store.refresh_from_db()
        self.assertEqual(self.store.last_purge_count, 1)
        self.assertIsNotNone(self.store.last_purged_at)

    def test_other_stores_are_untouched(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        purge_archive(self.store)
        self.assertEqual(self.remaining(self.other), {self.elsewhere.pk})

    def test_never_before_five_years_whatever_is_stored(self):
        settings(self.store, purge_archive=True, archive_keep_days=30)
        purge_archive(self.store)
        self.assertIn(self.recent.pk, self.remaining(self.store))

    def test_longer_retention_keeps_more(self):
        settings(self.store, purge_archive=True, archive_keep_days=3650)
        self.assertEqual(purge_archive(self.store), 0)

    def test_deletes_in_batches(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        for _ in range(4):
            archived_sale(self.store, 2000)
        self.assertEqual(purge_archive(self.store, batch_size=2), 5)
        self.assertEqual(self.remaining(self.store), {self.recent.pk})

    def test_status_figures(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        status = retention_status(self.store)
        self.assertEqual(status['purge_waiting'], 1)
        self.assertEqual(status['purge_oldest'], self.old.created_at)

    def test_nightly_job_deletes_for_stores_with_it_on(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        out = StringIO()
        call_command('archive_sales', store='store-a', stdout=out)
        self.assertIn('deleted 1 archived sale(s)', out.getvalue())
        self.assertEqual(self.remaining(self.store), {self.recent.pk})

    def test_nightly_job_dry_run_deletes_nothing(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        out = StringIO()
        call_command('archive_sales', store='store-a', dry_run=True, stdout=out)
        self.assertIn('1 archived sale(s) would be deleted', out.getvalue())
        self.assertEqual(self.remaining(self.store), {self.old.pk, self.recent.pk})
