from decimal import Decimal

from django.test import TestCase

from products.models import Product
from receiving.models import Delivery
from receiving.tests.helpers import make_supplier
from receiving.tests.test_new_delivery import AJAX, delivery_post
from tenants.test_utils import make_category, make_product, make_tenant, make_user, pos_login

URL = '/receiving/new/product/'


class QuickAddProductTests(TestCase):
    """New delivery modal › New product: add a product without leaving the delivery."""
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.category = make_category(self.tenant, 'Snacks')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        pos_login(self.client, self.manager)

    def add(self, **data):
        return self.client.post(URL, {'name': 'Chips', 'price': '25.00', **data}, **AJAX)

    def test_adds_a_product_ready_for_the_delivery(self):
        resp = self.add(barcode='4800016', category=str(self.category.pk), base_unit='pack', track_batches='1')
        data = resp.json()
        self.assertTrue(data['success'])
        p = data['product']
        self.assertEqual((p['name'], p['barcode'], p['price'], p['cost'], p['stock'], p['base_unit'],
                          p['track_batches'], p['units']),
                         ('Chips', '4800016', '25.00', '', 0, 'pack', True, []))
        product = Product.all_objects.get(pk=p['id'])
        self.assertEqual((product.tenant_id, product.category, product.cost, product.stock, product.is_active),
                         (self.tenant.id, self.category, None, 0, True))

        # Received on the delivery, it takes the line's cost and stock.
        data = self.client.post('/receiving/new/', delivery_post(self.supplier, [(product, 12, '18.00')]) | {
            'lines-0-expiry': '2027-06-30', 'lines-0-batch_number': ''}, **AJAX).json()
        self.assertTrue(data['success'], data)
        product.refresh_from_db()
        self.assertEqual((product.stock, product.cost), (12, Decimal('18.00')))
        self.assertEqual(Delivery.all_objects.count(), 1)

    def test_blank_unit_is_piece(self):
        p = self.add().json()['product']
        self.assertEqual(p['base_unit'], 'piece')

    def test_products_form_checks_apply(self):
        Product.all_objects.filter(pk=make_product(self.tenant, 'Soap').pk).update(barcode='4801')
        errors = self.add(barcode='4801').json()['errors']
        self.assertIn('already used by Soap', errors['barcode'][0]['message'])
        errors = self.client.post(URL, {'name': '', 'price': ''}, **AJAX).json()['errors']
        self.assertEqual(set(errors), {'name', 'price'})
        self.assertFalse(Product.all_objects.filter(name='Chips').exists())

    def test_only_managers_with_products_access(self):
        for user in (make_user(self.tenant, 'stock1', can_access_receiving=True),
                     make_user(self.tenant, 'mgr2', role='manager', can_access_products=False)):
            self.client.post('/accounts/logout/')
            pos_login(self.client, user)
            self.assertEqual(self.add().status_code, 403)
            self.assertNotContains(self.client.get('/receiving/'), 'id="rcv-qa"')
        self.assertFalse(Product.all_objects.filter(name='Chips').exists())

    def test_get_is_refused(self):
        self.assertEqual(self.client.get(URL).status_code, 405)

    def test_panel_shown_to_managers(self):
        page = self.client.get('/receiving/')
        self.assertContains(page, 'id="rcv-qa"')
        self.assertContains(page, '<option value="%d">Snacks</option>' % self.category.pk, html=False)
        self.assertNotContains(page, 'target="_blank" rel="noopener" class="btn btn-ghost btn-sm"')
