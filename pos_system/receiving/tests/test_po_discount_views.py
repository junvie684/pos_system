from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from products.models import Product, ProductUnit
from receiving.discounts import AMOUNT, PERCENT, DiscountStep
from receiving.forms import parse_discounts
from receiving.models import Delivery, DeliveryLine, InvoiceDiscount
from receiving.services import create_order, receive_order
from receiving.tests.test_new_delivery import AJAX, delivery_post
from receiving.tests.helpers import make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class ParseDiscountsTests(SimpleTestCase):
    def test_blank_rows_skipped_and_order_kept(self):
        steps, errors = parse_discounts({
            'discount-0-kind': 'percent', 'discount-0-value': '10',
            'discount-1-kind': 'amount', 'discount-1-value': '',
            'discount-2-kind': 'amount', 'discount-2-value': '150.5',
        })
        self.assertEqual(errors, {})
        self.assertEqual(steps, [DiscountStep(PERCENT, D('10.00')), DiscountStep(AMOUNT, D('150.50'))])


class ReceivePageTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True)
        cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('20.0000'), base_unit='bottle')
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        pos_login(self.client, self.user)

    def order(self, qty=10, cost='1350.00'):
        with tenant_context(self.tenant.id):
            return create_order(supplier=self.supplier, lines=[(self.cola, self.case, qty, D(cost))],
                                notes='', user=self.user)

    def post(self, order, qty=10, cost='1350.00', **extra):
        line = DeliveryLine.all_objects.get(delivery=order)
        data = {'delivered_on': timezone.localdate().isoformat(), 'receipt_number': 'INV-1', 'notes': '',
                f'line-{line.pk}-quantity': str(qty), f'line-{line.pk}-unit_cost': cost}
        data.update(extra)
        return self.client.post(f'/receiving/{order.pk}/receive/', data)

    def test_receive_page_has_discount_section(self):
        order = self.order()
        resp = self.client.get(f'/receiving/{order.pk}/receive/')
        self.assertContains(resp, 'Invoice discounts')
        self.assertContains(resp, 'name="discount-0-kind"')

    def test_receive_post_with_discounts(self):
        order = self.order()
        resp = self.post(order, **{'discount-0-kind': 'percent', 'discount-0-value': '10',
                                   'discount-1-kind': 'amount', 'discount-1-value': '150'})
        self.assertRedirects(resp, f'/receiving/{order.pk}/')
        order = Delivery.all_objects.get(pk=order.pk)
        self.assertEqual(order.discount_total, D('1500.00'))
        self.assertEqual(Product.all_objects.get(pk=self.cola.pk).cost, D('50.0000'))

    def test_blank_discount_rows_ignored(self):
        order = self.order()
        resp = self.post(order, **{'discount-0-kind': 'percent', 'discount-0-value': ''})
        self.assertRedirects(resp, f'/receiving/{order.pk}/')
        self.assertEqual(Delivery.all_objects.get(pk=order.pk).discount_total, 0)

    def test_bad_discount_values(self):
        pct = 'Enter a percentage above 0, up to 100.'
        cases = [('percent', '0', pct), ('percent', '101', pct),
                 ('amount', '-5', 'Enter an amount above zero.'),
                 ('amount', 'abc', 'Enter a number.'), ('x', '5', 'Choose % or ₱.')]
        for kind, value, message in cases:
            with self.subTest(kind=kind, value=value):
                order = self.order()
                resp = self.post(order, **{'discount-0-kind': kind, 'discount-0-value': value})
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, message)
                self.assertEqual(Delivery.all_objects.get(pk=order.pk).status, Delivery.ORDERED)

    def test_discount_more_than_total(self):
        order = self.order(qty=1, cost='100.00')
        resp = self.post(order, qty=1, cost='100.00',
                         **{'discount-0-kind': 'amount', 'discount-0-value': '150'})
        self.assertContains(resp, 'The discounts are more than the total.')
        self.assertEqual(Delivery.all_objects.get(pk=order.pk).status, Delivery.ORDERED)
        self.assertContains(resp, 'value="150"')


class ReceiveNowTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True)
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        pos_login(self.client, self.user)

    def post(self, action='receive', **extra):
        data = delivery_post(self.supplier, [(self.soap, 10, '100.00')], action=action)
        data.update(extra)
        return self.client.post('/receiving/new/', data, **AJAX).json()

    def test_receive_now_with_discount(self):
        resp = self.post(**{'discount-0-kind': 'percent', 'discount-0-value': '10'})
        self.assertTrue(resp['success'], resp)
        order = Delivery.all_objects.get()
        self.assertEqual(order.discount_total, D('100.00'))

    def test_save_as_ordered_ignores_discounts(self):
        resp = self.post('order', **{'discount-0-kind': 'percent', 'discount-0-value': '10'})
        self.assertTrue(resp['success'], resp)
        self.assertEqual(Delivery.all_objects.get().status, Delivery.ORDERED)
        self.assertFalse(InvoiceDiscount.all_objects.exists())

    def test_receive_now_bad_discount(self):
        resp = self.post(**{'discount-0-kind': 'percent', 'discount-0-value': 'abc'})
        self.assertFalse(resp['success'])
        self.assertIn('discount-0-value', resp['errors'])
        self.assertFalse(Delivery.all_objects.exists())

    def test_receive_now_discount_more_than_total(self):
        resp = self.post(**{'discount-0-kind': 'amount', 'discount-0-value': '5000'})
        self.assertFalse(resp['success'])
        self.assertIn('discounts', resp['errors'])
        self.assertFalse(Delivery.all_objects.exists())

    def test_modal_has_receive_only_discount_section(self):
        resp = self.client.get('/receiving/')
        self.assertContains(resp, 'rcv-discounts')


class DisplayTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True, can_access_products=True)
        cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('52.0000'), base_unit='bottle')
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        pos_login(self.client, self.user)

    def received(self, discounts=True):
        with tenant_context(self.tenant.id):
            order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 10, D('1350.00'))],
                                 notes='', user=self.user)
            line = DeliveryLine.all_objects.get(delivery=order)
            receive_order(order, received={line.pk: (10, D('1350.00'))}, delivered_on=timezone.localdate(),
                          receipt_number='INV-1', notes='', user=self.user,
                          discounts=[DiscountStep(PERCENT, D('10')), DiscountStep(AMOUNT, D('150'))]
                          if discounts else [])
        return Delivery.all_objects.get(pk=order.pk)

    def test_detail_shows_discounts(self):
        order = self.received()
        resp = self.client.get(f'/receiving/{order.pk}/')
        for text in ('Subtotal', '₱13,500.00', 'Less 10%', '₱1,350.00', 'Less ₱150.00', '₱12,000.00',
                     'After discount', '₱1,200.00'):
            self.assertContains(resp, text)

    def test_detail_without_discounts_has_no_discount_rows(self):
        order = self.received(discounts=False)
        resp = self.client.get(f'/receiving/{order.pk}/')
        self.assertNotContains(resp, 'After discount')
        self.assertNotContains(resp, 'Less ')
        self.assertContains(resp, '₱13,500.00')

    def test_list_total_is_after_discount(self):
        self.received()
        resp = self.client.get('/receiving/')
        self.assertContains(resp, '₱12,000.00')
        self.assertNotContains(resp, '₱13,500.00')

    def test_cost_went_up_uses_discounted_cost(self):
        order = self.received()
        self.assertEqual(Product.all_objects.get(pk=self.cola.pk).cost, D('50.0000'))
        resp = self.client.get(f'/receiving/{order.pk}/')
        self.assertNotContains(resp, 'Cost went up')

    def test_product_history_shows_discounted_price(self):
        self.received()
        resp = self.client.get(f'/products/{self.cola.pk}/history/')
        self.assertContains(resp, '₱1,350.00')
        self.assertContains(resp, 'after discount ₱1,200.00')
