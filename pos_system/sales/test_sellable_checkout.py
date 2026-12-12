"""Checkout pre-check counts only sellable (unexpired) stock of batch-tracked products."""
from datetime import timedelta

from django.contrib.messages import get_messages
from django.test import TestCase
from django.utils import timezone

from batches.tests.helpers import make_batch
from products.models import Product
from sales.models import Sale
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
TODAY = timezone.localdate()


class SellableCheckoutTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash')
        self.product = make_product(self.tenant, name='Milk', price='10.00', stock=10)
        Product.all_objects.filter(pk=self.product.pk).update(track_batches=True)
        make_batch(self.tenant, self.product, 4, expiry=TODAY + timedelta(days=30))
        make_batch(self.tenant, self.product, 6, expiry=TODAY - timedelta(days=2))
        pos_login(self.client, self.cashier)

    def data(self, qty):
        return sale_post([(self.product, qty, '10.00')], cash_tendered='1000.00')

    def stock(self):
        return Product.all_objects.get(pk=self.product.pk).stock

    def test_more_than_sellable_is_refused_with_sellable_count(self):
        resp = self.client.post('/new/', self.data(5))
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 10)
        self.assertTrue(any('only 4 in stock' in str(m) for m in get_messages(resp.wsgi_request)))

    def test_ajax_refusal_flags_the_line_with_sellable_stock(self):
        resp = self.client.post('/new/', self.data(5), **AJAX)
        self.assertFalse(resp.json()['success'])
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 10)
        line = self.client.session['preserved_cart'][0]
        self.assertTrue(line['has_error'])
        self.assertEqual(line['stock'], 4)

    def test_sellable_quantity_is_accepted(self):
        resp = self.client.post('/new/', self.data(4), **AJAX)
        self.assertTrue(resp.json()['success'], resp.json())
        self.assertEqual(Sale.all_objects.count(), 1)
