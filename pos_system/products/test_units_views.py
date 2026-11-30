from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from products.models import Product, ProductUnit
from stock.models import StockCountLine
from stock.tests.helpers import make_count
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


def make_unit(tenant, product, name='Sack', factor=25, price='500.00', **kw):
    return ProductUnit.all_objects.create(
        tenant_id=tenant.id, product=product, name=name, factor=factor, price=Decimal(price), **kw)


class UnitsPageTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        pos_login(self.client, self.manager)
        self.product = make_product(self.tenant, 'Rice', stock=307)
        Product.all_objects.filter(pk=self.product.pk).update(base_unit='kilo')
        self.product.refresh_from_db()
        self.url = reverse('products:units', args=[self.product.pk])

    def add(self, **fields):
        data = {'name': 'Sack', 'factor': '25', 'price': '500.00', 'barcode': '', **fields}
        return self.client.post(self.url, data)

    def test_add_unit_and_hint(self):
        resp = self.add(name='Sack')
        self.assertRedirects(resp, self.url)
        unit = ProductUnit.all_objects.get(product=self.product)
        self.assertEqual((unit.name, unit.factor, unit.price), ('Sack', 25, Decimal('500.00')))
        self.assertContains(self.client.get(self.url), '1 Sack = 25 kilos')

    def test_edit_and_toggle(self):
        unit = make_unit(self.tenant, self.product)
        resp = self.client.post(reverse('products:edit_unit', args=[unit.pk]),
                                {'name': 'Bag', 'factor': '50', 'price': '900', 'barcode': ''})
        self.assertRedirects(resp, self.url)
        unit.refresh_from_db()
        self.assertEqual((unit.name, unit.factor), ('Bag', 50))
        self.client.post(reverse('products:toggle_unit', args=[unit.pk]))
        unit.refresh_from_db()
        self.assertFalse(unit.is_active)
        self.client.post(reverse('products:toggle_unit', args=[unit.pk]))
        unit.refresh_from_db()
        self.assertTrue(unit.is_active)

    def test_toggle_needs_post(self):
        unit = make_unit(self.tenant, self.product)
        self.assertEqual(self.client.get(reverse('products:toggle_unit', args=[unit.pk])).status_code, 405)

    def test_factor_validation(self):
        for factor in ['1', '0', '10001', 'x']:
            with self.subTest(factor=factor):
                resp = self.add(factor=factor)
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.context['form'].errors['factor'])
        self.assertFalse(ProductUnit.all_objects.exists())

    def test_name_rules(self):
        resp = self.add(name='KILO')
        self.assertTrue(resp.context['form'].errors['name'])
        self.add(name='Sack')
        resp = self.add(name='sack')
        self.assertTrue(resp.context['form'].errors['name'])
        self.assertEqual(ProductUnit.all_objects.count(), 1)

    def test_editing_a_unit_can_keep_its_own_name(self):
        unit = make_unit(self.tenant, self.product)
        resp = self.client.post(reverse('products:edit_unit', args=[unit.pk]),
                                {'name': 'sack', 'factor': '25', 'price': '510', 'barcode': ''})
        self.assertRedirects(resp, self.url)

    def test_barcode_taken_by_product_and_by_unit(self):
        other = make_product(self.tenant, 'Soap')
        Product.all_objects.filter(pk=other.pk).update(barcode='111')
        resp = self.add(barcode='111')
        self.assertIn('That barcode is already used by Soap.', resp.context['form'].errors['barcode'])
        sugar = make_product(self.tenant, 'Sugar')
        make_unit(self.tenant, sugar, name='Box', barcode='222')
        resp = self.add(barcode='222')
        self.assertIn('That barcode is already used by Sugar.', resp.context['form'].errors['barcode'])
        self.assertFalse(ProductUnit.all_objects.filter(product=self.product).exists())

    def test_second_receiving_unit_unsets_the_first(self):
        self.add(name='Sack', for_receiving='on')
        self.add(name='Half', factor='10', for_receiving='on')
        flags = dict(ProductUnit.all_objects.values_list('name', 'for_receiving'))
        self.assertEqual(flags, {'Sack': False, 'Half': True})

    def test_other_stores_are_404(self):
        other = make_tenant('store-b')
        foreign = make_product(other, 'Foreign')
        unit = make_unit(other, foreign)
        self.assertEqual(self.client.get(reverse('products:units', args=[foreign.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('products:edit_unit', args=[unit.pk]), {}).status_code, 404)
        self.assertEqual(self.client.post(reverse('products:toggle_unit', args=[unit.pk])).status_code, 404)

    def test_cashier_without_products_switch_is_redirected(self):
        cashier = make_user(self.tenant, 'cash1')
        self.client.logout()
        pos_login(self.client, cashier)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp.url, self.url)


class BaseUnitFieldTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        pos_login(self.client, make_user(self.tenant, 'manager1', role='manager'))

    def post(self, url, **fields):
        data = {'name': 'Rice', 'category': '', 'price': '50.00', 'cost': '', 'stock': '10', 'barcode': '', **fields}
        return self.client.post(url, data, **AJAX).json()

    def test_base_unit_saved_and_echoed(self):
        added = self.post('/products/add/', base_unit='kilo')
        self.assertEqual(added['product']['base_unit'], 'kilo')
        pk = added['product']['pk']
        self.assertEqual(Product.all_objects.get(pk=pk).base_unit, 'kilo')
        edited = self.post(f'/products/edit/{pk}/', base_unit='bottle')
        self.assertEqual(edited['product']['base_unit'], 'bottle')

    def test_blank_or_missing_base_unit_is_piece(self):
        self.assertEqual(self.post('/products/add/', base_unit='')['product']['base_unit'], 'piece')
        self.assertEqual(self.post('/products/add/', name='X')['product']['base_unit'], 'piece')

    def test_base_unit_cannot_match_an_existing_unit(self):
        p = make_product(self.tenant, 'Rice')
        make_unit(self.tenant, p, name='Sack')
        data = self.post(f'/products/edit/{p.pk}/', base_unit='sack')
        self.assertFalse(data['success'])
        self.assertIn('base_unit', data['errors'])


class StockTextTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        pos_login(self.client, self.manager)
        self.product = make_product(self.tenant, 'Rice', stock=307)
        Product.all_objects.filter(pk=self.product.pk).update(base_unit='kilo', reorder_level=400)
        self.product.refresh_from_db()
        make_unit(self.tenant, self.product)

    def test_product_list(self):
        resp = self.client.get('/products/')
        self.assertContains(resp, 'title="307 kilos · 12 sacks + 7 kilos"')
        self.assertContains(resp, reverse('products:units', args=[self.product.pk]))

    def test_restock_list(self):
        self.assertContains(self.client.get('/receiving/restock/'), '12 sacks + 7 kilos')

    def test_product_history(self):
        self.assertContains(self.client.get(f'/products/{self.product.pk}/history/'), '12 sacks + 7 kilos')

    def test_count_screen(self):
        count = make_count(self.tenant, [self.product], user=self.manager)
        StockCountLine.all_objects.filter(count=count).update(expected=307)
        self.assertContains(self.client.get(reverse('stock:count_detail', args=[count.pk])), '12 sacks + 7 kilos')
