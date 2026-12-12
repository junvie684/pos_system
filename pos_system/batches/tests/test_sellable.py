from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from batches.queries import sellable_expression
from batches.tests.helpers import make_batch
from products.models import Product
from products.stock_levels import needs_reorder_filter
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

TODAY = timezone.localdate()
PAST = TODAY - timedelta(days=3)
FUTURE = TODAY + timedelta(days=30)


class SellableStockTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', 'manager')
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def tracked(self, name='Milk', good=0, expired=0):
        p = make_product(self.tenant, name, stock=good + expired)
        p.track_batches = True
        p.save()
        if good:
            make_batch(self.tenant, p, good, expiry=FUTURE)
        if expired:
            make_batch(self.tenant, p, expired, expiry=PAST)
        return p

    def test_untracked_product_sellable_is_stock(self):
        p = make_product(self.tenant, 'Soap', stock=7)
        self.assertEqual(p.sellable_stock, 7)
        self.assertEqual(p.expired_stock, 0)

    def test_tracked_sellable_excludes_expired(self):
        p = self.tracked(good=4, expired=6)
        self.assertEqual(p.sellable_stock, 4)
        self.assertEqual(p.expired_stock, 6)
        p.refresh_from_db()
        self.assertEqual(p.stock, 10)

    def test_expiry_boundary_today_is_expired_tomorrow_is_good(self):
        p = make_product(self.tenant, 'Yogurt', stock=5)
        p.track_batches = True
        p.save()
        make_batch(self.tenant, p, 2, expiry=TODAY)
        make_batch(self.tenant, p, 3, expiry=TODAY + timedelta(days=1))
        self.assertEqual(p.sellable_stock, 3)
        self.assertEqual(p.expired_stock, 2)
        self.assertEqual(Product.objects.annotate(s=sellable_expression()).get(pk=p.pk).s, 3)

    def test_expression_matches_property(self):
        t = self.tracked(good=4, expired=6)
        u = make_product(self.tenant, 'Soap', stock=7)
        empty = self.tracked('Eggs')
        for p in Product.objects.annotate(s=sellable_expression()):
            self.assertEqual(p.s, p.sellable_stock, p.name)
        by_pk = {p.pk: p.s for p in Product.objects.annotate(s=sellable_expression())}
        self.assertEqual(by_pk[t.pk], 4)
        self.assertEqual(by_pk[u.pk], 7)
        self.assertEqual(by_pk[empty.pk], 0)

    def test_band_and_reorder_use_sellable(self):
        p = self.tracked(expired=10)
        self.assertEqual(p.stock_band, 'out')
        self.assertTrue(p.needs_reorder)
        self.assertIn(p, Product.objects.filter(needs_reorder_filter()))
        ok = self.tracked('Fresh', good=50)
        self.assertEqual(ok.stock_band, 'in')
        self.assertNotIn(ok, Product.objects.filter(needs_reorder_filter()))

    def test_product_list_out_filter_includes_all_expired_product(self):
        p = self.tracked(expired=10)
        pos_login(self.client, self.manager)
        resp = self.client.get(reverse('products:product_list') + '?stock=out')
        self.assertContains(resp, p.name)
        self.assertEqual(resp.context['out_count'], 1)

    def test_price_checker_band_out_when_all_expired(self):
        p = self.tracked(expired=10)
        p.barcode = '123'
        p.save()
        resp = self.client.get(reverse('api_lookup', args=[self.tenant.slug, '123']))
        self.assertEqual(resp.json()['stock_status'], 'out')

    def test_till_payload_shows_sellable(self):
        p = self.tracked(good=4, expired=6)
        pos_login(self.client, self.manager)
        resp = self.client.get(reverse('sales:product_lookup') + '?q=Milk')
        row = resp.json()['products'][0]
        self.assertEqual(row['stock'], 4)
        self.assertEqual(row['stock'], p.sellable_stock)

    def test_till_grid_shows_sellable(self):
        self.tracked(good=4, expired=6)
        pos_login(self.client, self.manager)
        resp = self.client.get(reverse('sales:create_sale'))
        self.assertContains(resp, 'data-stock="4"')

    def test_ajax_add_and_edit_payload_carry_sellable(self):
        p = self.tracked(good=4, expired=6)
        pos_login(self.client, self.manager)
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        data = {'name': 'Milk', 'category': '', 'price': '50.00', 'cost': '', 'stock': '10', 'barcode': '', 'track_batches': 'on'}
        edited = self.client.post(f'/products/edit/{p.pk}/', data, **ajax).json()
        self.assertTrue(edited['success'], edited)
        self.assertEqual(edited['product']['stock'], 10)
        self.assertEqual(edited['product']['sellable'], 4)
        added = self.client.post('/products/add/', {**data, 'name': 'Rice', 'stock': '3'}, **ajax).json()
        self.assertEqual(added['product']['sellable'], 3)

    def test_list_row_carries_total_and_sellable(self):
        self.tracked(good=4, expired=6)
        pos_login(self.client, self.manager)
        resp = self.client.get('/products/')
        self.assertContains(resp, 'data-stock="10" data-sellable="4"')
