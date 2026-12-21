from datetime import date
from decimal import Decimal

from django.test import TestCase

from batches.models import Batch
from products.models import Product, ProductUnit
from receiving.discounts import DiscountStep
from receiving.models import Delivery, DeliveryLine, InvoiceDiscount, PurchaseEvent, cost_per_base
from receiving.services import (ReceivingError, create_order, receive_delivery, receive_order,
                                void_delivery)
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user

D = Decimal


class ModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.product = make_product(self.tenant, name='Cola')
        self.delivery = make_delivery(self.tenant, make_supplier(self.tenant),
                                      lines=[(self.product, 10, '1350.00')])
        pk = DeliveryLine.all_objects.get(delivery=self.delivery).pk
        DeliveryLine.all_objects.filter(pk=pk).update(unit_factor=24)
        self.pk = pk

    def line(self, **update):
        if update:
            DeliveryLine.all_objects.filter(pk=self.pk).update(**update)
        return DeliveryLine.all_objects.get(pk=self.pk)

    def test_discounted_line_cost(self):
        line = self.line(discount_amount=D('1500.00'))
        self.assertEqual(line.net_total, D('12000.00'))
        self.assertEqual(line.cost_per_base, D('50.0000'))
        self.assertEqual(line.net_unit_cost, D('1200.00'))

    def test_no_discount_keeps_old_cost(self):
        line = self.line()
        self.assertEqual(line.discount_amount, 0)
        self.assertEqual(line.cost_per_base, D('56.2500'))
        self.assertEqual(line.net_unit_cost, D('1350.00'))

    def test_zero_quantity_with_discount_guards_division(self):
        line = self.line(quantity=0, discount_amount=D('5.00'))
        self.assertEqual(line.cost_per_base, cost_per_base(line.unit_cost, 24))
        self.assertEqual(line.net_unit_cost, line.unit_cost)

    def test_discount_label_and_order(self):
        InvoiceDiscount.all_objects.create(tenant_id=self.tenant.id, order=self.delivery,
                                           position=1, kind='amount', value=D('50'), amount=D('50'))
        pct = InvoiceDiscount.all_objects.create(tenant_id=self.tenant.id, order=self.delivery,
                                                 position=0, kind='percent', value=D('10'), amount=D('1350'))
        self.assertEqual(pct.label, 'Less 10%')
        self.assertEqual([d.position for d in InvoiceDiscount.all_objects.filter(order=self.delivery)], [0, 1])
        self.assertEqual(self.delivery.discount_total, 0)


class ReceiveDiscountTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True, role='manager')
        cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('20.0000'), base_unit='bottle')
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def now(self, product):
        return Product.all_objects.get(pk=product.pk)

    def chips(self):
        chips = make_product(self.tenant, 'Chips', stock=0)
        Product.all_objects.filter(pk=chips.pk).update(cost=D('25.0000'), base_unit='pack')
        return Product.all_objects.get(pk=chips.pk)

    def order(self, qty=10, cost='1350.00'):
        return create_order(supplier=self.supplier, lines=[(self.cola, self.case, qty, D(cost))],
                            notes='', user=self.user)

    def receive(self, order, received=None, discounts=(), **kw):
        if received is None:
            received = {l.pk: (l.ordered_quantity, l.ordered_unit_cost) for l in order.lines.all()}
        args = dict(received=received, delivered_on=date(2026, 12, 1), receipt_number='R1',
                    notes='', user=self.user, discounts=discounts)
        args.update(kw)
        return receive_order(order, **args)

    TWO = [DiscountStep('percent', D('10')), DiscountStep('amount', D('150'))]

    def test_receive_with_two_steps(self):
        o = self.receive(self.order(), discounts=self.TWO)
        o = Delivery.all_objects.get(pk=o.pk)
        self.assertEqual(o.discount_total, D('1500.00'))
        line = o.lines.get()
        self.assertEqual(line.discount_amount, D('1500.00'))
        self.assertEqual(line.unit_cost, D('1350.00'))
        self.assertEqual(self.now(self.cola).cost, D('50.0000'))
        self.assertEqual(self.now(self.cola).stock, 5 + 240)
        rows = [(d.position, d.kind, d.value, d.amount) for d in o.discounts.all()]
        self.assertEqual(rows, [(0, 'percent', D('10.00'), D('1350.00')),
                                (1, 'amount', D('150.00'), D('150.00'))])

    def test_discount_spread_over_lines(self):
        chips = self.chips()
        o = create_order(supplier=self.supplier, user=self.user, notes='', lines=[
            (self.cola, self.case, 2, D('1350.00')), (chips, None, 10, D('30.00'))])
        self.receive(o, discounts=[DiscountStep('percent', D('10'))])
        lines = {l.product_id: l for l in o.lines.all()}
        self.assertEqual(lines[self.cola.pk].discount_amount, D('270.00'))
        self.assertEqual(lines[chips.pk].discount_amount, D('30.00'))
        self.assertEqual(self.now(chips).cost, D('27.0000'))
        self.assertEqual(self.now(self.cola).cost, D('50.6250'))
        o = Delivery.all_objects.get(pk=o.pk)
        self.assertEqual(sum(l.net_total for l in o.lines.all()), D('3000.00') - o.discount_total)

    def test_batch_cost_is_discounted(self):
        Product.all_objects.filter(pk=self.cola.pk).update(track_batches=True)
        o = self.receive(self.order(), discounts=self.TWO)
        self.assertEqual(Batch.all_objects.get(delivery_line=o.lines.get()).unit_cost, D('50.0000'))

    def test_void_after_discounted_receive_restores_cost(self):
        o = self.receive(self.order(), discounts=self.TWO)
        void_delivery(o, user=self.user, reason='mistake')
        self.assertEqual(self.now(self.cola).cost, D('20.0000'))
        self.assertEqual(self.now(self.cola).stock, 5)

    def test_amount_too_big_saves_nothing(self):
        o = self.order(qty=1, cost='100.00')
        with self.assertRaises(ReceivingError) as ctx:
            self.receive(o, discounts=[DiscountStep('amount', D('150'))])
        self.assertEqual(ctx.exception.errors, {'discounts': ['The discounts are more than the total.']})
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.ORDERED)
        self.assertEqual(self.now(self.cola).stock, 5)
        self.assertEqual(self.now(self.cola).cost, D('20.0000'))
        self.assertFalse(InvoiceDiscount.all_objects.exists())

    def test_zero_received_line_with_percent(self):
        chips = self.chips()
        o = create_order(supplier=self.supplier, user=self.user, notes='', lines=[
            (self.cola, self.case, 2, D('1350.00')), (chips, None, 10, D('30.00'))])
        by = {l.product_id: l for l in o.lines.all()}
        self.receive(o, received={by[self.cola.pk].pk: (2, D('1350.00')), by[chips.pk].pk: (0, D('30.00'))},
                     discounts=[DiscountStep('percent', D('10'))])
        by = {l.product_id: l for l in o.lines.all()}
        self.assertEqual(by[chips.pk].discount_amount, D('0.00'))
        self.assertEqual(by[self.cola.pk].discount_amount, D('270.00'))

    def test_all_zero_with_amount_is_an_error(self):
        o = self.order()
        line = o.lines.get()
        with self.assertRaises(ReceivingError) as ctx:
            self.receive(o, received={line.pk: (0, D('1350.00'))},
                         discounts=[DiscountStep('amount', D('1'))])
        self.assertIn('discounts', ctx.exception.errors)
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.ORDERED)

    def test_shortcut_with_discounts(self):
        o = receive_delivery(supplier=self.supplier, delivered_on=date(2026, 12, 1), receipt_number='',
                             notes='', lines=[(self.cola, self.case, 10, D('1350.00'))], user=self.user,
                             discounts=[DiscountStep('percent', D('10'))])
        self.assertEqual(self.now(self.cola).cost, D('50.6250'))
        kinds = list(PurchaseEvent.all_objects.filter(order=o).values_list('kind', flat=True))
        self.assertEqual(kinds, ['created_received'])

    def test_receive_event_records_discounts(self):
        o = self.receive(self.order(), discounts=self.TWO)
        data = PurchaseEvent.all_objects.get(order=o, kind='received').data
        self.assertEqual(data['discounts'], [['percent', '10.00', '1350.00'], ['amount', '150.00', '150.00']])
        self.assertEqual(data['discount_total'], '1500.00')

    def test_no_discounts_unchanged(self):
        o = self.receive(self.order())
        self.assertEqual(self.now(self.cola).cost, D('56.2500'))
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).discount_total, 0)

    def test_amount_split_over_equal_lines_keeps_every_centavo(self):
        products = [self.chips()] + [make_product(self.tenant, name, stock=0) for name in ('Soap', 'Salt')]
        o = create_order(supplier=self.supplier, user=self.user, notes='',
                         lines=[(p, None, 1, D('100.00')) for p in products])
        self.receive(o, discounts=[DiscountStep('amount', D('100'))])
        o = Delivery.all_objects.get(pk=o.pk)
        lines = list(o.lines.order_by('pk'))
        self.assertEqual([l.discount_amount for l in lines], [D('33.34'), D('33.33'), D('33.33')])
        self.assertEqual(o.discount_total, D('100.00'))
        self.assertEqual(sum(l.net_total for l in lines), D('300.00') - o.discount_total)
        self.assertEqual(sum(l.net_total for l in lines), D('200.00'))
