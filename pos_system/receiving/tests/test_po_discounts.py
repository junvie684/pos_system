from decimal import Decimal

from django.test import TestCase

from receiving.models import DeliveryLine, InvoiceDiscount, cost_per_base
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.test_utils import make_product, make_tenant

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
