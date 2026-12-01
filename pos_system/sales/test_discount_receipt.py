"""The receipt shows what was taken off, and totals the net."""
from decimal import Decimal

from django.test import TestCase

from sales.models import Sale, SaleDiscount, SaleItem
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class DiscountReceiptTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-rc')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        self.product = make_product(self.tenant, name='Rice', price='100.00', stock=10)
        self.sale = Sale.all_objects.create(tenant_id=self.tenant.id, cashier=self.manager, status='completed')
        pos_login(self.client, self.manager)

    def add_item(self, discount='0.00'):
        return SaleItem.all_objects.create(
            tenant_id=self.tenant.id, sale=self.sale, product=self.product, quantity=2,
            unit_price=D('100.00'), discount=D(discount))

    def test_receipt_shows_line_and_sale_discounts(self):
        item = self.add_item('30.00')  # 20 line + 10 whole-sale share
        SaleDiscount.all_objects.create(
            tenant_id=self.tenant.id, sale=self.sale, sale_item=item, kind='amount',
            value=D('20.00'), amount=D('20.00'), reason='damaged')
        SaleDiscount.all_objects.create(
            tenant_id=self.tenant.id, sale=self.sale, kind='amount',
            value=D('10.00'), amount=D('10.00'), reason='other', note='bent')
        resp = self.client.get(f'/receipt/{self.sale.pk}/')
        self.assertContains(resp, 'Less: Damaged item')
        self.assertContains(resp, '−₱20.00')
        self.assertContains(resp, 'Less: Other: bent (whole sale)')
        self.assertContains(resp, '−₱10.00')
        self.assertContains(resp, 'Total discount')
        self.assertContains(resp, '₱30.00')
        self.assertContains(resp, '₱200.00')  # the line shows gross
        self.assertContains(resp, '₱170.00')  # net total

    def test_receipt_without_discount_unchanged(self):
        self.add_item()
        resp = self.client.get(f'/receipt/{self.sale.pk}/')
        self.assertNotContains(resp, 'Less:')
        self.assertNotContains(resp, 'Total discount')
        self.assertContains(resp, '₱200.00')
