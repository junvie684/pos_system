"""The platform admin's "Receipts" switch: on (the default) shows and prints receipts; off
hides every way to a receipt and the receipt pages answer 404, while sales are still recorded."""
from django.test import TestCase

from sales.models import Sale
from tenants.models import Tenant
from tenants.test_utils import (PASSWORD, make_platform_admin, make_product, make_tenant, make_user,
                                pos_login, sale_post)

BOTH_DBS = {'default', 'archive'}
AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


class ReceiptsSwitchTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.product = make_product(self.tenant, price='50.00', stock=20)
        pos_login(self.client, make_user(self.tenant, 'cash1'))

    def turn_off(self):
        Tenant.objects.filter(pk=self.tenant.pk).update(receipts_enabled=False)

    def ring(self, **extra):
        return self.client.post('/new/', sale_post([(self.product, 1, '50.00')], cash_tendered='50.00',
                                                    change_given='0.00'), **extra)

    def test_on_by_default_and_receipt_opens(self):
        self.assertTrue(self.tenant.receipts_enabled)
        self.ring()
        sale = Sale.all_objects.get()
        self.assertEqual(self.client.get(f'/receipt/{sale.pk}/').status_code, 200)
        self.assertContains(self.client.get('/new/'), 'openReceiptModal(data.sale_id)')
        self.assertContains(self.client.get('/history/'), 'View receipt for sale')

    def test_off_still_records_the_sale_but_skips_the_receipt(self):
        self.turn_off()
        resp = self.ring()
        sale = Sale.all_objects.get()
        self.assertEqual(sale.status, 'completed')
        self.assertRedirects(resp, '/new/', fetch_redirect_response=False)
        self.assertEqual(self.ring(**AJAX).json()['success'], True)

    def test_off_receipt_page_is_404(self):
        self.ring()
        sale = Sale.all_objects.get()
        self.turn_off()
        self.assertEqual(self.client.get(f'/receipt/{sale.pk}/').status_code, 404)

    def test_off_hides_the_till_window_and_history_links(self):
        self.ring()
        self.turn_off()
        self.assertNotContains(self.client.get('/new/'), 'openReceiptModal(data.sale_id)')
        self.assertNotContains(self.client.get('/history/'), 'View receipt for sale')

    def test_off_archived_receipt_is_404(self):
        self.turn_off()
        self.assertEqual(self.client.get('/archive/1/receipt/').status_code, 404)


class PlatformReceiptsSwitchTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.url = f'/platform/store/{self.tenant.id}/settings/'
        self.base = {'tax_type': 'vat', 'vat_rate': '12', 'default_reorder_level': '5'}

    def test_card_shows_the_switch(self):
        self.assertContains(self.client.get(f'/platform/store/{self.tenant.id}/'), 'name="receipts_enabled"')

    def test_switch_turns_off_and_on(self):
        self.client.post(self.url, self.base)
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.receipts_enabled)
        self.client.post(self.url, {**self.base, 'receipts_enabled': '1'})
        self.tenant.refresh_from_db()
        self.assertTrue(self.tenant.receipts_enabled)

    def test_store_staff_cannot_change_it(self):
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))
        self.client.post(self.url, self.base)
        self.tenant.refresh_from_db()
        self.assertTrue(self.tenant.receipts_enabled)
