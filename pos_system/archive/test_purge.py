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


class PlatformArchiveRetentionTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.store = make_tenant('store-a')
        settings(self.store, retention_days=365)
        self.old = archived_sale(self.store, 2000)
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.page = f'/platform/store/{self.store.id}/'

    def save(self, **fields):
        data = {'retention_days': '365', 'archive_every_days': '1', 'archive_hour': '2', 'auto_archive': '1',
                'purge_archive': '1', 'archive_keep_days': '1825', **fields}
        return self.client.post(f'{self.page}retention/', data, HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()

    def test_card_shows_the_setting(self):
        resp = self.client.get(self.page)
        self.assertContains(resp, 'Delete old archived sales')
        self.assertContains(resp, 'Off · archived sales are kept')

    def test_saving_turns_it_on(self):
        data = self.save(archive_keep_days='2555')
        self.assertTrue(data['success'])
        self.assertEqual((data['purge_archive'], data['archive_keep_days'], data['purge_waiting']), (True, 2555, 0))
        self.store.refresh_from_db()
        self.assertEqual((self.store.purge_archive, self.store.archive_keep_days), (True, 2555))

    def test_under_five_years_is_refused(self):
        data = self.save(archive_keep_days='1824')
        self.assertFalse(data['success'])
        self.assertIn('1,825 days (5 years)', data['errors']['archive_keep_days'])
        self.store.refresh_from_db()
        self.assertFalse(self.store.purge_archive)

    def test_must_be_longer_than_main_retention(self):
        data = self.save(retention_days='3000', archive_keep_days='2000')
        self.assertFalse(data['success'])
        self.assertIn('more than 3,000 days', data['errors']['archive_keep_days'])

    def test_off_ignores_a_bad_days_box(self):
        data = self.save(purge_archive='false', archive_keep_days='oops', retention_days='400')
        self.assertTrue(data['success'])
        self.store.refresh_from_db()
        self.assertEqual((self.store.purge_archive, self.store.archive_keep_days, self.store.retention_days),
                         (False, 3650, 400))

    def delete_now(self, name):
        return self.client.post(f'{self.page}archive/purge/', {'confirm_name': name}, follow=True)

    def test_delete_now_needs_the_store_name(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        resp = self.delete_now('wrong')
        self.assertContains(resp, "The store name didn&#x27;t match. Nothing was deleted.")
        self.assertTrue(ArchivedSale.all_objects.filter(pk=self.old.pk).exists())

    def test_delete_now_needs_deletion_on(self):
        resp = self.delete_now(self.store.name)
        self.assertContains(resp, 'Nothing was deleted.')
        self.assertTrue(ArchivedSale.all_objects.filter(pk=self.old.pk).exists())

    def test_delete_now_deletes_and_returns_to_the_tab(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        resp = self.client.post(f'{self.page}archive/purge/', {'confirm_name': self.store.name})
        self.assertEqual(resp['Location'], f'{self.page}#data')
        self.assertFalse(ArchivedSale.all_objects.filter(pk=self.old.pk).exists())

    def test_delete_now_with_archive_down_deletes_nothing(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        with mock.patch('tenants.admin_views.purge_archive', side_effect=DatabaseError):
            resp = self.delete_now(self.store.name)
        self.assertContains(resp, "the archive database isn&#x27;t reachable")

    def test_store_staff_cannot(self):
        settings(self.store, purge_archive=True, archive_keep_days=1825)
        self.client.logout()
        pos_login(self.client, make_user(self.store, 'mgr', role='manager'))
        self.client.post(f'{self.page}archive/purge/', {'confirm_name': self.store.name})
        self.client.post(f'{self.page}retention/', {'retention_days': '365', 'purge_archive': '1',
                                                    'archive_keep_days': '1825'})
        self.assertTrue(ArchivedSale.all_objects.filter(pk=self.old.pk).exists())
