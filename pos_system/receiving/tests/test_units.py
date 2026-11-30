from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product, ProductUnit
from receiving.models import Delivery, DeliveryLine
from receiving.restock import restock_groups
from receiving.services import VoidBlocked, receive_delivery, void_delivery
from receiving.tests.helpers import make_delivery, make_supplier
from receiving.tests.test_new_delivery import AJAX, delivery_post
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class ReceivingUnitTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True, role='manager')
        self.cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=self.cola.pk).update(
            cost=D('20.0000'), base_unit='bottle', reorder_level=40, reorder_quantity=30)
        self.cola = Product.all_objects.get(pk=self.cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        self.other = make_product(self.tenant, 'Rice', stock=1)
        self.other_unit = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.other,
                                                         name='Sack', factor=25, price=D('1000.00'))
        self.today = timezone.localdate()
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def receive(self, qty, cost, unit='case', product=None, day=None):
        unit = self.case if unit == 'case' else unit
        return receive_delivery(supplier=self.supplier, delivered_on=day or self.today, receipt_number='',
                                notes='', lines=[(product or self.cola, unit, qty, D(cost))], user=self.user)

    def cola_now(self):
        return Product.all_objects.get(pk=self.cola.pk)

    def test_receive_cases(self):
        d = self.receive(3, '540.00')
        self.assertEqual(self.cola_now().stock, 5 + 72)
        self.assertEqual(self.cola_now().cost, D('22.5000'))
        line = DeliveryLine.all_objects.get(delivery=d)
        self.assertEqual((line.unit, line.unit_name, line.unit_factor, line.quantity, line.unit_cost),
                         (self.case, 'Case', 24, 3, D('540.00')))
        self.assertEqual(line.previous_cost, D('20.0000'))

    def test_cost_rounds_to_four_places(self):
        self.receive(1, '250.00')
        self.assertEqual(self.cola_now().cost, D('10.4167'))

    def test_void_cases(self):
        d = self.receive(3, '540.00')
        void_delivery(d, user=self.user, reason='typo')
        self.assertEqual(self.cola_now().stock, 5)
        self.assertEqual(self.cola_now().cost, D('20.0000'))

    def test_void_restores_previous_delivery_cost_per_base(self):
        self.receive(1, '250.00', day=self.today - timedelta(days=1))
        d = self.receive(3, '540.00')
        self.assertEqual(self.cola_now().cost, D('22.5000'))
        void_delivery(d, user=self.user, reason='typo')
        self.assertEqual(self.cola_now().cost, D('10.4167'))

    def test_void_blocked_when_cases_were_sold(self):
        d = self.receive(1, '540.00')
        Product.all_objects.filter(pk=self.cola.pk).update(stock=10)
        with self.assertRaises(VoidBlocked) as ctx:
            void_delivery(d, user=self.user, reason='typo')
        self.assertIn('14 of 24 already sold', ctx.exception.messages[0])

    def test_void_keeps_a_hand_edited_cost(self):
        d = self.receive(1, '540.00')
        Product.all_objects.filter(pk=self.cola.pk).update(cost=D('30.0000'))
        void_delivery(d, user=self.user, reason='typo')
        self.assertEqual(self.cola_now().cost, D('30.0000'))

    def test_base_line_unchanged(self):
        d = self.receive(10, '21.00', unit=None)
        line = DeliveryLine.all_objects.get(delivery=d)
        self.assertEqual((line.unit, line.unit_name, line.unit_factor), (None, '', 1))
        self.assertEqual((self.cola_now().stock, self.cola_now().cost), (15, D('21.0000')))

    def test_unit_must_belong_to_product(self):
        pos_login(self.client, self.user)
        data = delivery_post(self.supplier, [(self.cola, 1, '10.00')])
        data['lines-0-unit'] = str(self.other_unit.pk)
        resp = self.client.post('/receiving/new/', data, **AJAX).json()
        self.assertFalse(resp['success'])
        self.assertIn('lines-0-unit', resp['errors'])
        self.assertFalse(Delivery.all_objects.exists())

    def test_inactive_or_junk_unit_refused_and_blank_is_base(self):
        pos_login(self.client, self.user)
        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        for bad in (str(self.case.pk), 'abc', '99999'):
            data = delivery_post(self.supplier, [(self.cola, 1, '10.00')])
            data['lines-0-unit'] = bad
            self.assertIn('lines-0-unit', self.client.post('/receiving/new/', data, **AJAX).json()['errors'])
        data = delivery_post(self.supplier, [(self.cola, 2, '10.00')])
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])
        self.assertEqual(self.cola_now().stock, 7)

    def test_post_receives_in_cases(self):
        pos_login(self.client, self.user)
        data = delivery_post(self.supplier, [(self.cola, 2, '540.00')])
        data['lines-0-unit'] = str(self.case.pk)
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])
        self.assertEqual((self.cola_now().stock, self.cola_now().cost), (53, D('22.5000')))

    def test_restock_converts_to_receiving_unit(self):
        make_delivery(self.tenant, self.supplier, [(self.cola, 1, '1')])
        [group] = restock_groups(supplier_id=self.supplier.pk)
        row = group['rows'][0]
        self.assertEqual((row['suggested'], row['order_unit'], row['order_quantity']), (30, self.case, 2))
        pos_login(self.client, self.user)
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&restock=1')
        [line] = resp.context['initial_lines']
        self.assertEqual((line['unit'], line['quantity'], line['receiving_unit']), (self.case.pk, 2, self.case.pk))
        self.assertEqual(line['base_unit'], 'bottle')
        self.assertEqual(line['units'][0]['name'], 'Case')
        self.assertContains(self.client.get('/receiving/restock/'), 'order 2 Case')

    def test_restock_ignores_inactive_receiving_unit(self):
        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        make_delivery(self.tenant, self.supplier, [(self.cola, 1, "1")])
        [group] = restock_groups(supplier_id=self.supplier.pk)
        row = group['rows'][0]
        self.assertIsNone(row['order_unit'])
        self.assertEqual(row['order_quantity'], row['suggested'])

    def test_prefill_items_are_base_quantities(self):
        pos_login(self.client, self.user)
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&items={self.cola.pk}:30')
        [line] = resp.context['initial_lines']
        self.assertEqual((line['quantity'], line['unit'], line['cost']), (30, None, '20.00'))

    def test_detail_shows_units(self):
        pos_login(self.client, self.user)
        d = self.receive(3, '540.00')
        resp = self.client.get(f'/receiving/{d.pk}/')
        self.assertContains(resp, '3 Case')
        self.assertContains(resp, '= 72 bottles')
        self.assertContains(resp, 'per Case')
        self.assertContains(resp, '₱540.00')

    def test_unitless_product_with_four_dp_cost_can_be_received_at_the_prefilled_cost(self):
        self.receive(1, '250.00')                                   # cost 10.4167
        ProductUnit.all_objects.filter(pk=self.case.pk).update(is_active=False)
        pos_login(self.client, self.user)
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&items={self.cola.pk}:3')
        [line] = resp.context['initial_lines']
        self.assertEqual((line['cost'], line['units']), ('10.4167', []))
        # the screen never copies the 4 dp cost into the input; it rounds to 2 dp
        self.assertNotContains(resp, 'value="${esc(p.cost)}"')
        self.assertContains(resp, "(Number(p.cost) * (u ? u.factor : 1)).toFixed(2)")
        prefilled = f"{float(line['cost']):.2f}"
        self.assertEqual(prefilled, '10.42')
        data = delivery_post(self.supplier, [(self.cola, 3, prefilled)])
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])

    def test_product_history_shows_the_unit(self):
        pos_login(self.client, self.user)
        self.receive(3, '540.00')
        self.receive(5, '21.00', unit=None, product=self.cola, day=self.today - timedelta(days=1))
        resp = self.client.get(f'/products/{self.cola.pk}/history/')
        self.assertContains(resp, '3 Case')
        self.assertContains(resp, '₱540.00 per Case')
        self.assertNotContains(resp, '5 bottle')
        self.assertNotContains(resp, '₱21.00 per')
