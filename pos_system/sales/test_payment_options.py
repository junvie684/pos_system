"""Payment options: the platform admin turns a store's non-cash payment methods on or off."""
from django.test import TestCase

from sales.models import Refund, Sale, SaleItem
from sales.payments import enabled_methods
from tenants.models import Tenant
from tenants.test_utils import (PASSWORD, make_platform_admin, make_product, make_sale, make_tenant,
                                make_user, pos_login, sale_post)


class PlatformPaymentOptionsTests(TestCase):
    databases = {'default', 'archive'}   # the store page shows archive figures

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.other = make_tenant('store-b')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.url = f'/platform/store/{self.tenant.id}/payments/'

    def test_every_method_starts_on(self):
        self.assertEqual([c for c, _ in enabled_methods(self.tenant)],
                         ['cash', 'gcash', 'maya', 'grabpay', 'bank_transfer', 'credit_card', 'debit_card'])

    def test_store_page_shows_the_switches(self):
        resp = self.client.get(f'/platform/store/{self.tenant.id}/')
        self.assertContains(resp, 'Payment options')
        self.assertContains(resp, 'value="grabpay"')
        self.assertContains(resp, 'Always on')
        self.assertNotContains(resp, 'id="pay-cash"')

    def test_saving_turns_unticked_methods_off(self):
        resp = self.client.post(self.url, {'method': ['gcash', 'credit_card']})
        self.assertEqual(resp.status_code, 302)
        self.tenant.refresh_from_db()
        self.assertEqual([c for c, _ in enabled_methods(self.tenant)], ['cash', 'gcash', 'credit_card'])
        # Another store is untouched.
        self.assertEqual(len(enabled_methods(Tenant.objects.get(pk=self.other.pk))), 7)

    def test_cash_cannot_be_switched_off_and_junk_is_ignored(self):
        self.client.post(self.url, {'method': ['bogus']})
        self.tenant.refresh_from_db()
        self.assertEqual([c for c, _ in enabled_methods(self.tenant)], ['cash'])
        self.assertNotIn('cash', self.tenant.disabled_payment_methods)

    def test_store_users_cannot_change_it(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))
        self.client.post(self.url, {'method': []})
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.disabled_payment_methods, [])


class TillPaymentOptionsTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash1')
        self.product = make_product(self.tenant, price='50.00', stock=20)
        pos_login(self.client, self.cashier)

    def switch_off(self, *codes):
        Tenant.objects.filter(pk=self.tenant.pk).update(disabled_payment_methods=list(codes))

    def test_till_hides_buttons_that_are_off(self):
        self.switch_off('grabpay', 'maya')
        resp = self.client.get('/new/')
        self.assertContains(resp, 'data-pm="cash"')
        self.assertContains(resp, 'data-pm="gcash"')
        self.assertNotContains(resp, 'data-pm="grabpay"')
        self.assertNotContains(resp, 'data-pm="maya"')

    def test_checkout_refuses_a_method_that_is_off(self):
        self.switch_off('grabpay')
        resp = self.client.post('/new/', sale_post([(self.product, 1, '50.00')], payment_method='grabpay',
                                                      reference_number='REF1'), follow=True)
        self.assertFalse(Sale.all_objects.filter(tenant_id=self.tenant.id).exists())
        self.assertContains(resp, 'GrabPay isn&#x27;t accepted at this store')

    def test_methods_still_on_go_through(self):
        self.switch_off('grabpay')
        self.client.post('/new/', sale_post([(self.product, 1, '50.00')], payment_method='gcash',
                                               reference_number='REF1'))
        self.assertEqual(Sale.all_objects.get(tenant_id=self.tenant.id).payment_method, 'gcash')

    def test_old_sale_paid_with_a_method_now_off_can_still_be_refunded(self):
        sale = make_sale(self.tenant, self.cashier, self.product, qty=1)
        Sale.all_objects.filter(pk=sale.pk).update(payment_method='grabpay')
        self.switch_off('grabpay')
        manager = make_user(self.tenant, 'mgr', role='manager')
        self.client.logout()
        pos_login(self.client, manager)
        item = SaleItem.all_objects.get(sale=sale)
        self.client.post(f'/refund/{sale.pk}/', {f'qty_{item.pk}': '1'})
        self.assertTrue(Refund.all_objects.filter(sale=sale).exists())


class TillDraftTests(TestCase):
    """The sale in progress is kept in the tab's sessionStorage so a refresh doesn't lose it."""

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash1')
        self.product = make_product(self.tenant, price='50.00', stock=20)
        pos_login(self.client, self.cashier)

    def test_plain_visit_restores_the_draft_for_this_user(self):
        resp = self.client.get('/new/')
        self.assertContains(resp, f"const DRAFT_KEY = 'safepos-till-draft-{self.cashier.pk}';")
        self.assertContains(resp, 'Sale restored after refresh')

    def test_resumed_held_sale_skips_the_draft(self):
        pending = make_sale(self.tenant, self.cashier, self.product, qty=2, status='pending')
        resp = self.client.get(f'/pending/{pending.pk}/resume/')
        self.assertContains(resp, 'const DRAFT_KEY')
        self.assertNotContains(resp, 'Sale restored after refresh')
