from unittest.mock import patch

from django.db import IntegrityError, connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from products.barcodes import ean_check_digit
from products.models import Product, ProductUnit
from products.store_codes import assign_store_codes, next_store_code
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant

FIRST = '2000000000015'
SECOND = '2000000000022'


class StoreCodeTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant()
        context = tenant_context(self.tenant.id)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def product(self, barcode=None, tenant=None, name='Soap'):
        product = make_product(tenant or self.tenant, name)
        Product.all_objects.filter(pk=product.pk).update(barcode=barcode)
        product.barcode = barcode
        return product

    def stored(self, product):
        return Product.all_objects.get(pk=product.pk).barcode

    def test_first_code(self):
        self.assertEqual(next_store_code(), FIRST)

    def test_follows_highest_in_any_store(self):
        self.product(FIRST, tenant=make_tenant('store-b'))
        self.assertEqual(next_store_code(), SECOND)

    def test_ignores_other_shapes(self):
        for barcode in ('29', '4800016644115', '20000000000150'):
            self.product(barcode)
        self.assertEqual(next_store_code(), FIRST)

    def test_skips_unit_barcodes(self):
        ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=self.product(), name='case', factor=12,
            price='500.00', barcode=FIRST)
        self.assertEqual(next_store_code(), SECOND)

    def test_assigns_only_blank(self):
        none, spaces, kept = self.product(None), self.product('  '), self.product('10')
        self.assertEqual(assign_store_codes([none, spaces, kept]), 2)
        self.assertEqual([self.stored(p) for p in (none, spaces, kept)], [FIRST, SECOND, '10'])
        self.assertEqual([p.barcode for p in (none, spaces, kept)], [FIRST, SECOND, '10'])

    def test_retries_after_a_clash(self):
        self.product('4800016644115')
        product = self.product()
        with patch('products.store_codes.next_store_code',
                   side_effect=['4800016644115', FIRST]):
            self.assertEqual(assign_store_codes([product]), 1)
        self.assertEqual(self.stored(product), FIRST)
        self.assertEqual(product.barcode, FIRST)

    def test_gives_up_after_five_clashes(self):
        self.product('4800016644115')
        product = self.product()
        with patch('products.store_codes.next_store_code',
                   return_value='4800016644115') as next_code:
            with self.assertRaises(IntegrityError):
                assign_store_codes([product])
        self.assertEqual(next_code.call_count, 5)
        self.assertIsNone(self.stored(product))

    def test_wraps_to_lowest_free_code_at_the_top_of_the_range(self):
        self.product('2999999999999', tenant=make_tenant('store-b'))
        self.assertEqual(next_store_code(), FIRST)
        self.product(FIRST)
        self.assertEqual(next_store_code(), SECOND)

    def test_assigns_distinct_codes_at_the_top_of_the_range(self):
        self.product('2999999999999', tenant=make_tenant('store-b'))
        first, second = self.product(), self.product()
        self.assertEqual(assign_store_codes([first, second]), 2)
        self.assertEqual([self.stored(first), self.stored(second)], [FIRST, SECOND])

    def test_keeps_a_barcode_set_after_loading(self):
        product = self.product()
        Product.all_objects.filter(pk=product.pk).update(barcode='10')
        self.assertEqual(assign_store_codes([product]), 0)
        self.assertEqual(self.stored(product), '10')
        self.assertEqual(product.barcode, '10')

    def test_assigns_when_stored_blank_differs_from_loaded(self):
        product = self.product()
        Product.all_objects.filter(pk=product.pk).update(barcode='')
        self.assertEqual(assign_store_codes([product]), 1)
        self.assertEqual(self.stored(product), FIRST)

    def test_one_lookup_for_many_products(self):
        products = [self.product(name=f'Soap {i}') for i in range(50)]
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(assign_store_codes(products), 50)
        lookups = [q['sql'] for q in queries.captured_queries
                   if q['sql'].startswith('SELECT') and 'products_product' in q['sql']]
        self.assertLessEqual(len(lookups), 2, lookups)  # highest store code, unit barcodes
        self.assertEqual([self.stored(p) for p in products],
                         [f'{body}{ean_check_digit(str(body))}'
                          for body in range(200000000001, 200000000051)])
