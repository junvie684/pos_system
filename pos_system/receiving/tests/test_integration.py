from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from receiving.models import Delivery
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.test_utils import make_product, make_tenant, make_user, pos_login


class IntegrationTests(TestCase):
    databases = {'default', 'archive'}   # product history reads the archive too

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soap = make_product(self.tenant, 'Soap')
        self.supplier = make_supplier(self.tenant, 'Acme Trading')

    def login(self, username, **kwargs):
        user = make_user(self.tenant, username, **kwargs)
        pos_login(self.client, user)
        return user

    def test_sidebar_shows_receiving_only_with_switch(self):
        self.login('stock1', can_access_receiving=True)
        self.assertContains(self.client.get('/new/'), 'href="/receiving/"')
        self.client.post('/accounts/logout/')
        self.login('till1')
        self.assertNotContains(self.client.get('/new/'), 'href="/receiving/"')

    def test_product_history_lists_deliveries(self):
        self.login('manager1', role='manager')
        kept = make_delivery(self.tenant, self.supplier, [(self.soap, 24, '12.00')])
        voided = make_delivery(self.tenant, self.supplier, [(self.soap, 6, '11.00')],
                               delivered_on=timezone.localdate() - timedelta(days=2))
        Delivery.all_objects.filter(pk=voided.pk).update(voided_at=timezone.now(), status=Delivery.VOIDED)
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        self.assertContains(resp, 'Acme Trading')
        self.assertContains(resp, '₱12.00')
        self.assertContains(resp, 'Voided')
        self.assertContains(resp, f'href="/receiving/{kept.pk}/"')
        self.assertEqual([line.delivery_id for line in resp.context['deliveries']], [kept.pk, voided.pk])

    def test_delivery_link_hidden_without_receiving(self):
        self.login('prod1', can_access_products=True)
        make_delivery(self.tenant, self.supplier, [(self.soap, 24, '12.00')])
        resp = self.client.get(f'/products/{self.soap.pk}/history/')
        self.assertContains(resp, 'Acme Trading')
        self.assertNotContains(resp, 'href="/receiving/')
