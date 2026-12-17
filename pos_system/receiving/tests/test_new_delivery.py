from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product
from receiving.models import Delivery
from receiving.tests.helpers import make_supplier
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
D = Decimal


def delivery_post(supplier, lines, delivered_on=None, receipt_number='DR-1001', notes='', action='receive'):
    """lines: [(product_or_pk, quantity, unit_cost)] as the screen would send them.
    action 'receive' is the Receive now shortcut; 'order' saves an ordered PO."""
    data = {
        'action': action,
        'supplier': str(getattr(supplier, 'pk', supplier)),
        'delivered_on': (delivered_on or timezone.localdate()).isoformat(),
        'receipt_number': receipt_number,
        'notes': notes,
        'lines-TOTAL_FORMS': str(len(lines)),
    }
    for i, (product, qty, cost) in enumerate(lines):
        data[f'lines-{i}-product'] = str(getattr(product, 'pk', product))
        data[f'lines-{i}-quantity'] = str(qty)
        data[f'lines-{i}-unit_cost'] = str(cost)
    return data


class NewDeliveryTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        self.soap.barcode = '4801'
        self.soap.save()
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('10.00'))
        self.rice = make_product(self.tenant, 'Rice', stock=5)
        self.stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        pos_login(self.client, self.stockman)

    def post(self, data):
        return self.client.post('/receiving/new/', data, **AJAX)

    def assertNothingSaved(self):
        self.assertFalse(Delivery.all_objects.exists())
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 10)

    def test_stockman_records_a_delivery(self):
        data = self.post(delivery_post(self.supplier, [(self.soap, 24, '12.00'), (self.rice, 3, '40.50')])).json()
        self.assertTrue(data['success'])
        delivery = Delivery.all_objects.get()
        self.assertEqual(data['redirect'], f'/receiving/{delivery.pk}/')
        self.assertEqual(delivery.receipt_number, 'DR-1001')
        soap = Product.all_objects.get(pk=self.soap.pk)
        self.assertEqual((soap.stock, soap.cost), (34, D('12.00')))
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).stock, 8)

    def test_cashier_without_switch_is_refused(self):
        cashier = make_user(self.tenant, 'till1')
        self.client.post('/accounts/logout/')
        pos_login(self.client, cashier)
        resp = self.post(delivery_post(self.supplier, [(self.soap, 1, '1.00')]))
        self.assertEqual(resp.status_code, 403)
        self.assertNothingSaved()
        self.assertEqual(self.client.get('/receiving/new/').status_code, 302)

    def test_lookup_returns_cost_only_with_switch(self):
        data = self.client.get('/receiving/api/products/?barcode=4801').json()
        self.assertEqual(data['products'][0]['cost'], '10.00')
        self.assertEqual(data['products'][0]['price'], '50.00')
        by_name = self.client.get('/receiving/api/products/?q=ric').json()
        self.assertEqual([p['name'] for p in by_name['products']], ['Rice'])
        self.assertEqual(by_name['products'][0]['cost'], '')
        cashier = make_user(self.tenant, 'till1')
        self.client.post('/accounts/logout/')
        pos_login(self.client, cashier)
        self.assertEqual(self.client.get('/receiving/api/products/?barcode=4801', **AJAX).status_code, 403)

    def test_rejects_bad_lines(self):
        cases = [('0', '1.00', 'lines-0-quantity'), ('-1', '1.00', 'lines-0-quantity'),
                 ('abc', '1.00', 'lines-0-quantity'), ('1', '-1', 'lines-0-unit_cost'),
                 ('1', '1.234', 'lines-0-unit_cost'), ('1', 'x', 'lines-0-unit_cost')]
        for qty, cost, key in cases:
            with self.subTest(qty=qty, cost=cost):
                data = self.post(delivery_post(self.supplier, [(self.soap, qty, cost)])).json()
                self.assertFalse(data['success'])
                self.assertIn(key, data['errors'])
                self.assertNothingSaved()

    def test_rejects_duplicate_product(self):
        data = self.post(delivery_post(self.supplier, [(self.soap, 1, '1.00'), (self.soap, 2, '1.00')])).json()
        self.assertEqual(data['errors']['lines-1-product'], ['This product is already on the purchase order.'])
        self.assertNothingSaved()

    def test_rejects_other_store_and_inactive(self):
        other = make_tenant('store-b')
        theirs = make_product(other, 'Theirs')
        data = self.post(delivery_post(self.supplier, [(theirs, 1, '1.00')])).json()
        self.assertEqual(data['errors']['lines-0-product'], ['Unknown product.'])
        for supplier in (make_supplier(other, 'Bolt'), make_supplier(self.tenant, 'Gone', is_active=False)):
            with self.subTest(supplier=supplier.name):
                data = self.post(delivery_post(supplier, [(self.soap, 1, '1.00')])).json()
                self.assertIn('supplier', data['errors'])
        self.assertNothingSaved()

    def test_rejects_future_date_and_empty_delivery(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        data = self.post(delivery_post(self.supplier, [(self.soap, 1, '1.00')], delivered_on=tomorrow)).json()
        self.assertEqual(data['errors']['delivered_on'], ["The received-on date can't be in the future."])
        data = self.post(delivery_post(self.supplier, [])).json()
        self.assertEqual(data['errors']['__all__'], ['Add at least one item.'])
        self.assertNothingSaved()

    def test_new_product_link_only_for_managers(self):
        self.assertNotContains(self.client.get('/receiving/new/'), 'New product')
        manager = make_user(self.tenant, 'manager1', role='manager')
        self.client.post('/accounts/logout/')
        pos_login(self.client, manager)
        self.assertContains(self.client.get('/receiving/new/'), 'New product')

    def test_odd_digit_characters_are_unknown_products(self):
        data = self.post(delivery_post(self.supplier, [('²', 1, '1.00')])).json()
        self.assertEqual(data['errors']['lines-0-product'], ['Unknown product.'])
        self.assertNothingSaved()

    def test_rejects_deactivated_product(self):
        Product.all_objects.filter(pk=self.rice.pk).update(is_active=False)
        data = self.post(delivery_post(self.supplier, [(self.rice, 1, '1.00')])).json()
        self.assertEqual(data['errors']['lines-0-product'], ['Unknown product.'])
        self.assertNothingSaved()

    def test_prefill_from_restock_list(self):
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&items={self.soap.pk}:17,{self.rice.pk}:4')
        self.assertEqual(resp.status_code, 200)
        lines = resp.context['initial_lines']
        self.assertEqual([(l['id'], l['quantity']) for l in lines], [(self.soap.pk, 17), (self.rice.pk, 4)])
        self.assertEqual(lines[0]['cost'], '10.00')
        self.assertContains(resp, f'<option value="{self.supplier.pk}" selected>')
        self.assertContains(resp, 'id="rcv-initial"')
        self.assertFalse(Delivery.all_objects.exists())

    def test_form_is_a_modal_on_the_deliveries_page(self):
        listed = self.client.get('/receiving/')
        self.assertTemplateUsed(listed, 'receiving/_new_delivery_form.html')
        self.assertContains(listed, 'id="modal-new-delivery"')
        self.assertContains(listed, 'data-open-new-delivery')
        self.assertNotContains(listed, 'data-open="1"')
        self.assertNotContains(listed, 'Needs: suppliers_for_new')   # template notes stay hidden
        self.assertNotContains(listed, 'New delivery</a>')   # no tab: the button opens the modal
        # A link to the form (restock list, product pages) opens the same page with the modal open.
        opened = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}')
        self.assertTemplateUsed(opened, 'receiving/delivery_list.html')
        self.assertContains(opened, 'data-open="1"')
        self.assertEqual(opened.context['filters']['supplier'], None)   # not a list filter

    def test_prefill_ignores_bad_items(self):
        theirs = make_product(make_tenant('store-b'), 'Theirs')
        gone = make_product(self.tenant, 'Gone')
        Product.all_objects.filter(pk=gone.pk).update(is_active=False)
        gone_supplier = make_supplier(self.tenant, 'Gone Co', is_active=False)
        items = ','.join([f'{theirs.pk}:1', f'{gone.pk}:1', '²:1', f'{self.rice.pk}:0',
                          f'{self.rice.pk}:99999999999', 'garbage', f'{self.soap.pk}:3', f'{self.soap.pk}:9'])
        resp = self.client.get(f'/receiving/new/?supplier={gone_supplier.pk}&items={items}')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual([(l['id'], l['quantity']) for l in resp.context['initial_lines']], [(self.soap.pk, 3)])
        self.assertNotContains(resp, ' selected>')
        self.assertFalse(Delivery.all_objects.exists())
