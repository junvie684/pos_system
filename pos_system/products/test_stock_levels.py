from django.test import TestCase

from products.models import Product
from products.stock_levels import needs_reorder, needs_reorder_filter, stock_band, suggested_order
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant


class StockLevelTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')

    def product(self, stock, level=None, quantity=None, active=True, name='Soap'):
        p = make_product(self.tenant, name, stock=stock)
        Product.all_objects.filter(pk=p.pk).update(reorder_level=level, reorder_quantity=quantity, is_active=active)
        return Product.all_objects.get(pk=p.pk)

    def test_default_level_matches_todays_rule(self):
        self.assertEqual(stock_band(self.product(5)), 'low')
        self.assertEqual(stock_band(self.product(6)), 'in')
        self.assertEqual(stock_band(self.product(0)), 'out')
        self.assertEqual(self.product(5).effective_reorder_level, 5)

    def test_own_level(self):
        self.assertEqual(stock_band(self.product(20, level=20)), 'low')
        self.assertEqual(stock_band(self.product(21, level=20)), 'in')

    def test_level_zero_only_when_out(self):
        one = self.product(1, level=0)
        self.assertEqual(stock_band(one), 'in')
        self.assertFalse(needs_reorder(one))
        empty = self.product(0, level=0)
        self.assertEqual(stock_band(empty), 'out')
        self.assertTrue(needs_reorder(empty))

    def test_filter_matches_helper_and_skips_inactive(self):
        products = [self.product(3, name='A'), self.product(8, level=10, name='B'), self.product(8, name='C'),
                    self.product(1, level=0, name='D'), self.product(0, level=0, name='E')]
        dead = self.product(0, active=False, name='Dead')
        self.assertFalse(needs_reorder(dead))
        with tenant_context(self.tenant.id):
            flagged = set(Product.objects.filter(needs_reorder_filter()).values_list('name', flat=True))
        self.assertEqual(flagged, {p.name for p in products if needs_reorder(p)})
        self.assertEqual(flagged, {'A', 'B', 'E'})

    def test_suggested_order(self):
        self.assertEqual(suggested_order(self.product(3, level=10, quantity=24)), 24)
        self.assertEqual(suggested_order(self.product(3, level=10)), 17)
        self.assertEqual(suggested_order(self.product(0, level=0)), 1)
        self.assertEqual(self.product(3, level=10).suggested_order, 17)
