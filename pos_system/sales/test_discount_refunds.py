"""Refunds pay back what was paid, discount share included."""
from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from sales.discounts import refund_share
from sales.models import RefundItem, Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class RefundShareMathTests(SimpleTestCase):
    def test_refund_share_math(self):
        self.assertEqual(refund_share(D('10.00'), 3, 0, D('0.00'), 1), D('3.33'))
        self.assertEqual(refund_share(D('10.00'), 3, 1, D('3.33'), 1), D('3.33'))
        self.assertEqual(refund_share(D('10.00'), 3, 2, D('6.66'), 1), D('3.34'))


class DiscountRefundTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-r')
        self.manager = make_user(self.tenant, 'mgr', role='manager')
        self.product = make_product(self.tenant, name='Rice', price='50.00', stock=10)
        self.sale = Sale.all_objects.create(tenant_id=self.tenant.id, cashier=self.manager, status='completed')
        self.item = SaleItem.all_objects.create(
            tenant_id=self.tenant.id, sale=self.sale, product=self.product, quantity=3,
            unit_price=D('50.00'), discount=D('10.00'))
        pos_login(self.client, self.manager)

    def refund(self, qty):
        return self.client.post(f'/refund/{self.sale.pk}/', {f'qty_{self.item.pk}': str(qty)})

    def test_partial_refunds_sum_to_paid(self):
        for _ in range(3):
            self.refund(1)
        with tenant_context(self.tenant.id):
            subs = [r.subtotal for r in RefundItem.objects.order_by('pk')]
            self.assertEqual(sum(subs), D('140.00'))
            self.assertEqual(sum(subs), SaleItem.objects.get(pk=self.item.pk).subtotal)
            self.assertEqual(Sale.objects.get(pk=self.sale.pk).status, 'refunded')

    def test_refund_screen_shows_paid_price(self):
        resp = self.client.get(f'/refund/{self.sale.pk}/')
        self.assertContains(resp, 'Paid per unit')
        self.assertContains(resp, '46.67')
        self.assertEqual(resp.context['left_total'], D('140.00'))
