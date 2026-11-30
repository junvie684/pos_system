from django.test import TestCase
from django.utils import timezone

from stock.models import StockAdjustment
from stock.tests.helpers import make_adjustment
from tenants.test_utils import make_product, make_tenant, make_user, pos_login


class StockIntegrationTests(TestCase):
    databases = {'default', 'archive'}   # product history reads the archive too

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soap = make_product(self.tenant, 'Soap')

    def login(self, username, **kwargs):
        pos_login(self.client, make_user(self.tenant, username, **kwargs))

    def test_sidebar_shows_stock_only_with_switch(self):
        self.login('stock1', can_access_stock=True)
        self.assertContains(self.client.get('/new/'), 'href="/stock/"')
        self.client.post('/accounts/logout/')
        self.login('till1')
        self.assertNotContains(self.client.get('/new/'), 'href="/stock/"')

    def test_product_history_lists_adjustments(self):
        self.login('manager1', role='manager')
        make_adjustment(self.tenant, self.soap, -2, 'expired', note='past date')
        voided = make_adjustment(self.tenant, self.soap, 3, 'count')
        StockAdjustment.all_objects.filter(pk=voided.pk).update(voided_at=timezone.now())
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        self.assertContains(resp, 'Expired')
        self.assertContains(resp, 'past date')
        self.assertContains(resp, '+3')
        self.assertContains(resp, 'Voided')
        self.assertContains(resp, f'href="/stock/?product={self.soap.pk}"')
        self.assertEqual(len(resp.context['adjustments']), 2)

    def test_link_hidden_without_switch(self):
        self.login('prod1', can_access_products=True)
        make_adjustment(self.tenant, self.soap, -2, 'damaged')
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        self.assertContains(resp, 'Damaged')
        self.assertNotContains(resp, 'href="/stock/')
