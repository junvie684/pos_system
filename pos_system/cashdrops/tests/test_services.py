from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from cashdrops.models import CashDrop
from cashdrops.services import drops_on, drops_total, live_drops, record_drop, void_drop
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import PASSWORD, make_platform_admin, make_tenant, make_user


class ServiceTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier1 = make_user(self.tenant, 'cashier1')
        self.cashier2 = make_user(self.tenant, 'cashier2')
        self.manager = make_user(self.tenant, 'manager1', 'manager')

    def drop(self, amount='1500.00', cashier=None, tenant=None):
        cashier = cashier or self.cashier1
        return record_drop(tenant_id=(tenant or self.tenant).id, cashier=cashier, counter_no=1,
                           amount=Decimal(amount), collected_by=self.manager, recorded_by=cashier)

    def raw(self, **kw):
        fields = dict(tenant_id=self.tenant.id, cashier=self.cashier1, cashier_name='cashier1',
                      counter_no=1, amount=Decimal('10'), collected_by=self.manager,
                      collected_by_name='manager1', recorded_by=self.cashier1)
        with transaction.atomic():
            return CashDrop.all_objects.create(**{**fields, **kw})

    def test_record_drop_copies_names(self):
        d = CashDrop.all_objects.get(pk=self.drop().pk)
        self.assertEqual((d.cashier_name, d.collected_by_name), ('cashier1', 'manager1'))
        self.assertEqual(d.tenant_id, self.tenant.id)
        self.assertEqual(d.amount, Decimal('1500.00'))
        self.assertFalse(d.is_voided)

    def test_names_survive_user_removal(self):
        d = self.drop()
        self.cashier1.delete()
        d = CashDrop.all_objects.get(pk=d.pk)
        self.assertIsNone(d.cashier)
        self.assertEqual(d.cashier_name, 'cashier1')

    def test_amount_must_be_positive_in_db(self):
        with self.assertRaises(IntegrityError):
            self.raw(amount=Decimal('0'))

    def test_counter_range_in_db(self):
        for bad in (0, 100):
            with self.assertRaises(IntegrityError):
                self.raw(counter_no=bad)
        self.raw(counter_no=99)

    def test_void_drop_records_who_and_why(self):
        d = self.drop()
        void_drop(d, by=self.manager, reason='  miscount ')
        for row in (d, CashDrop.all_objects.get(pk=d.pk)):
            self.assertTrue(row.is_voided)
            self.assertEqual(row.void_reason, 'miscount')
            self.assertEqual((row.voided_by, row.voided_by_name), (self.manager, 'manager1'))

    def test_void_twice_refused(self):
        d = self.drop()
        stale = CashDrop.all_objects.get(pk=d.pk)
        void_drop(d, by=self.manager, reason='miscount')
        # Even a copy loaded before the first void is refused.
        with self.assertRaisesMessage(ValueError, 'This drop is already voided.'):
            void_drop(stale, by=self.manager, reason='again')
        self.assertEqual(CashDrop.all_objects.get(pk=d.pk).void_reason, 'miscount')

    def test_void_needs_reason(self):
        d = self.drop()
        with self.assertRaisesMessage(ValueError, 'Give a reason.'):
            void_drop(d, by=self.manager, reason='   ')
        self.assertFalse(CashDrop.all_objects.get(pk=d.pk).is_voided)

    def test_day_queries_and_total(self):
        today = timezone.localdate()
        first = self.drop('500')
        second = self.drop('300')
        other = self.drop('200', cashier=self.cashier2)
        voided = self.drop('1000')
        void_drop(voided, by=self.manager, reason='miscount')
        old = self.drop('50')
        CashDrop.all_objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=1))
        with tenant_context(self.tenant.id):
            self.assertEqual(drops_total(today), Decimal('1000.00'))
            self.assertEqual(drops_total(today, self.cashier1), Decimal('800.00'))
            self.assertEqual(list(drops_on(today)), [voided, other, second, first])
            self.assertEqual(list(drops_on(today, self.cashier2)), [other])
            self.assertEqual(list(live_drops(today, self.cashier1)), [first, second])
            self.assertEqual(str(drops_total(today - timedelta(days=5))), '0.00')

    def test_other_store_not_counted(self):
        theirs = self.drop(tenant=make_tenant('store-b'))
        with tenant_context(self.tenant.id):
            today = timezone.localdate()
            self.assertNotIn(theirs, drops_on(today))
            self.assertEqual(drops_total(today), Decimal('0.00'))


class DeleteStoreTests(TestCase):
    databases = {'default', 'archive'}

    def test_delete_store_removes_its_cash_drops_only(self):
        drops = {}
        for slug in ('store-a', 'store-b'):
            tenant = make_tenant(slug)
            cashier = make_user(tenant, f'cashier-{slug}')
            manager = make_user(tenant, f'manager-{slug}', 'manager')
            drops[slug] = record_drop(tenant_id=tenant.id, cashier=cashier, counter_no=1,
                                      amount=Decimal('100'), collected_by=manager, recorded_by=cashier)
        doomed = drops['store-a'].tenant_id
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{doomed}/delete/')
        self.assertFalse(Tenant.objects.filter(pk=doomed).exists())
        self.assertEqual(list(CashDrop.all_objects.all()), [drops['store-b']])
