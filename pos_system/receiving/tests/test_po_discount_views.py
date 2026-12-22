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

    def test_detail_with_zero_discount_rows_uses_plain_footer(self):
        # Every line received at ₱0 with a % step: a ₱0 discount row is stored, discount_total 0.
        with tenant_context(self.tenant.id):
            order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 10, D('0.00'))],
                                 notes='', user=self.user)
            line = DeliveryLine.all_objects.get(delivery=order)
            receive_order(order, received={line.pk: (10, D('0.00'))}, delivered_on=timezone.localdate(),
                          receipt_number='INV-1', notes='', user=self.user,
                          discounts=[DiscountStep(PERCENT, D('10'))])
        self.assertTrue(InvoiceDiscount.all_objects.filter(order=order).exists())
        self.assertEqual(Delivery.all_objects.get(pk=order.pk).discount_total, 0)
        resp = self.client.get(f'/receiving/{order.pk}/')
        self.assertNotContains(resp, 'After discount')
        self.assertNotContains(resp, 'Subtotal')
        self.assertContains(resp, '<span>Total</span>')


class ListPriceTests(TestCase):
    """Prefilled order prices are what the supplier last charged before invoice discounts,
    so entering the invoice's "Less 10%" again doesn't discount twice."""
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True, role='manager')
        cola = make_product(self.tenant, 'Cola', stock=0)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('52.0000'), base_unit='bottle', reorder_level=500,
                                                      barcode='4800')
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        with tenant_context(self.tenant.id):
            order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 10, D('1350.00'))],
                                 notes='', user=self.user)
            line = DeliveryLine.all_objects.get(delivery=order)
            receive_order(order, received={line.pk: (10, D('1350.00'))}, delivered_on=timezone.localdate(),
                          receipt_number='INV-1', notes='', user=self.user,
                          discounts=[DiscountStep(PERCENT, D('10'))])
        self.assertEqual(Product.all_objects.get(pk=self.cola.pk).cost, D('50.6250'))
        pos_login(self.client, self.user)

    def test_lookup_gives_undiscounted_price(self):
        [p] = self.client.get('/receiving/api/products/?barcode=4800').json()['products']
        self.assertEqual(p['list_cost'], '56.25')
        self.assertEqual(p['cost'], '50.625')
        self.assertEqual(f"{D(p['list_cost']) * 24:.2f}", '1350.00')

    def test_no_received_line_falls_back_to_cost(self):
        soap = make_product(self.tenant, 'Soap', stock=0)
        Product.all_objects.filter(pk=soap.pk).update(cost=D('10.4167'), barcode='4801')
        [p] = self.client.get('/receiving/api/products/?barcode=4801').json()['products']
        self.assertEqual(p['list_cost'], '10.4167')
        rice = make_product(self.tenant, 'Rice', stock=0)
        Product.all_objects.filter(pk=rice.pk).update(cost=None, barcode='4802')
        [p] = self.client.get('/receiving/api/products/?barcode=4802').json()['products']
        self.assertEqual(p['list_cost'], '')

    def test_lookup_query_count_flat(self):
        for i in range(5):
            make_product(self.tenant, f'Cola {i}', stock=0)
        many = self.lookup_queries('Cola')
        self.assertEqual(many, self.lookup_queries('Cola 0'))

    def lookup_queries(self, q):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            self.client.get('/receiving/api/products/', {'q': q})
        return len(ctx.captured_queries)

    def test_restock_prefill_and_row_use_undiscounted_price(self):
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&restock=1')
        [line] = resp.context['initial_lines']
        self.assertEqual((line['list_cost'], line['unit']), ('56.25', self.case.pk))
        from receiving.restock import restock_groups
        with tenant_context(self.tenant.id):
            [group] = restock_groups()
        [row] = group['rows']
        self.assertEqual(row['unit_cost'], D('56.2500'))
        self.assertEqual(group['estimate'], row['suggested'] * D('56.2500'))

    def test_restock_falls_back_to_cost_without_received_line(self):
        soap = make_product(self.tenant, 'Soap', stock=0)
        Product.all_objects.filter(pk=soap.pk).update(cost=D('12.50'), reorder_level=5)
        from receiving.restock import restock_groups
        with tenant_context(self.tenant.id):
            row = next(r for g in restock_groups() for r in g['rows'] if r['product'].pk == soap.pk)
        self.assertEqual(row['unit_cost'], D('12.50'))
