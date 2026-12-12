"""The Expiring page, its sidebar badge and the store's window."""
from datetime import timedelta

from django.test import RequestFactory, TestCase
from django.utils import timezone

from batches.context_processors import expiring_alerts
from batches.models import Batch
from batches.queries import expiring_batches
from batches.tests.helpers import make_batch
from products.models import Product
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import (PASSWORD, make_platform_admin, make_product, make_tenant, make_user,
                                pos_login)

TODAY = timezone.localdate()
DAY = timedelta(days=1)


class ExpiringBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.milk = make_product(self.tenant, 'Milk', stock=50)
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True)
        self.milk.refresh_from_db()

    def numbers(self):
        with tenant_context(self.tenant.id):
            return [b.batch_number for b in expiring_batches()]


class ExpiringQueryTests(ExpiringBase):
    def test_expired_and_soon_listed_soonest_first(self):
        make_batch(self.tenant, self.milk, 3, expiry=TODAY + 20 * DAY, number='soon20')
        make_batch(self.tenant, self.milk, 3, expiry=TODAY - 2 * DAY, number='old')
        make_batch(self.tenant, self.milk, 3, expiry=TODAY, number='today')
        self.assertEqual(self.numbers(), ['old', 'today', 'soon20'])

    def test_far_future_and_undated_and_empty_batches_not_listed(self):
        make_batch(self.tenant, self.milk, 3, expiry=TODAY + 31 * DAY, number='far')
        make_batch(self.tenant, self.milk, 3, expiry=None, number='undated')
        make_batch(self.tenant, self.milk, 0, expiry=TODAY - DAY, number='empty')
        self.assertEqual(self.numbers(), [])

    def test_product_override_narrows_window(self):
        make_batch(self.tenant, self.milk, 3, expiry=TODAY + 20 * DAY, number='d20')
        Product.all_objects.filter(pk=self.milk.pk).update(expiring_soon_days=10)
        self.assertEqual(self.numbers(), [])
        Product.all_objects.filter(pk=self.milk.pk).update(expiring_soon_days=25)
        self.assertEqual(self.numbers(), ['d20'])

    def test_store_setting_changes_window(self):
        make_batch(self.tenant, self.milk, 3, expiry=TODAY + 20 * DAY, number='d20')
        Tenant.objects.filter(pk=self.tenant.pk).update(expiring_soon_days=7)
        self.assertEqual(self.numbers(), [])
        Tenant.objects.filter(pk=self.tenant.pk).update(expiring_soon_days=21)
        self.assertEqual(self.numbers(), ['d20'])

    def test_untracked_product_batches_are_dormant(self):
        make_batch(self.tenant, self.milk, 3, expiry=TODAY - DAY, number='old')
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=False)
        self.assertEqual(self.numbers(), [])

    def test_other_store_not_listed(self):
        other = make_tenant('store-b')
        theirs = make_product(other, 'Milk', stock=5)
        Product.all_objects.filter(pk=theirs.pk).update(track_batches=True)
        make_batch(other, theirs, 3, expiry=TODAY - DAY, number='theirs')
        self.assertEqual(self.numbers(), [])


class ExpiringViewTests(ExpiringBase):
    def setUp(self):
        super().setUp()
        self.stockman = make_user(self.tenant, 'stock1', can_access_stock=True)
        self.cashier = make_user(self.tenant, 'cash1')
        make_batch(self.tenant, self.milk, 3, expiry=TODAY - DAY, number='OLD1')
        make_batch(self.tenant, self.milk, 4, expiry=TODAY + 5 * DAY, number='SOON1')
        self.old = Batch.all_objects.get(product=self.milk, batch_number='OLD1')

    def test_page_lists_groups_and_log_link_only_on_expired_rows(self):
        pos_login(self.client, self.stockman)
        resp = self.client.get('/stock/expiring/')
        self.assertContains(resp, 'OLD1')
        self.assertContains(resp, 'SOON1')
        self.assertContains(resp, 'Expired')
        self.assertContains(resp, 'Expiring soon')
        link = f'/stock/log/?product={self.milk.pk}&amp;batch={self.old.pk}&amp;reason=expired'
        self.assertContains(resp, link)
        self.assertEqual(resp.content.decode().count('reason=expired'), 1)

    def test_page_requires_stock_access(self):
        pos_login(self.client, self.cashier)
        self.assertNotEqual(self.client.get('/stock/expiring/').status_code, 200)

    def test_badge_count_in_context_for_stock_user_only(self):
        rf = RequestFactory()

        def run(user):
            req = rf.get('/')
            req.user, req.session = user, {'app_type': 'pos'}
            with tenant_context(self.tenant.id):
                return expiring_alerts(req)['expiring_count']

        self.assertEqual(run(self.stockman), 2)
        self.assertEqual(run(self.cashier), 0)

    def test_badge_shown_in_sidebar(self):
        pos_login(self.client, self.stockman)
        resp = self.client.get('/stock/')
        self.assertEqual(resp.context['expiring_count'], 2)


class PlatformExpiringSettingTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.url = f'/platform/store/{self.tenant.id}/settings/'

    def save(self, **fields):
        data = {'tax_type': 'vat', 'vat_rate': '12', 'default_reorder_level': '5', **fields}
        return self.client.post(self.url, data, follow=True)

    def days(self):
        return Tenant.objects.get(pk=self.tenant.pk).expiring_soon_days

    def test_platform_admin_saves_expiring_days_and_rejects_bad_values(self):
        self.assertContains(self.save(expiring_soon_days='45'), 'Store settings saved.')
        self.assertEqual(self.days(), 45)
        for bad in ('0', '366', '', 'abc', '-3', '2.5'):
            resp = self.save(expiring_soon_days=bad)
            self.assertContains(resp, 'Enter an expiring-soon window from 1 to 365 days.')
            self.assertEqual(self.days(), 45, bad)

    def test_missing_field_keeps_current_value(self):
        self.save(expiring_soon_days='45')
        self.assertContains(self.save(), 'Store settings saved.')
        self.assertEqual(self.days(), 45)

    def test_store_page_shows_the_input(self):
        self.assertContains(self.client.get(f'/platform/store/{self.tenant.id}/'), 'name="expiring_soon_days"')
