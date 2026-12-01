from decimal import Decimal

from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedRefund, ArchivedRefundItem, ArchivedSale, ArchivedSaleDiscount, ArchivedSaleItem
from sales.models import RefundItem, SaleDiscount, SaleItem
from sales.money import line_net
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user


class DiscountModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant()
        self.cashier = make_user(self.tenant, 'cash')
        self.product = make_product(self.tenant, price='50.00')
        self.sale = make_sale(self.tenant, self.cashier, self.product, qty=2)
        self.item = SaleItem.all_objects.get(sale=self.sale)
        self.item.discount = Decimal('15.00')
        self.item.save()

    def test_line_subtotal_is_after_discount(self):
        self.assertEqual(self.item.gross, Decimal('100.00'))
        self.assertEqual(self.item.subtotal, Decimal('85.00'))
        with tenant_context(self.tenant.id):
            sale = type(self.sale).objects.get(pk=self.sale.pk)
            self.assertEqual(sale.total, Decimal('85.00'))
            self.assertEqual(sale.gross_total, Decimal('100.00'))
            self.assertEqual(sale.discount_total, Decimal('15.00'))

    def test_refund_item_subtotal_subtracts_share(self):
        refund = make_refund(self.sale, qty=1)
        ri = RefundItem.all_objects.get(refund=refund)
        ri.discount = Decimal('7.50')
        ri.save()
        self.assertEqual(ri.subtotal, Decimal('42.50'))

    def test_line_net_expression(self):
        got = SaleItem.all_objects.filter(pk=self.item.pk).aggregate(t=Sum(line_net()))['t']
        self.assertEqual(got, Decimal('85.00'))

    def test_store_limit_defaults(self):
        self.assertEqual(self.tenant.discount_limit_percent, Decimal('10.00'))
        self.assertEqual(self.tenant.discount_limit_amount, Decimal('100.00'))

    def test_label(self):
        d = SaleDiscount(kind='percent', value=Decimal('10.00'), reason='promo')
        self.assertEqual(d.label, 'Promo 10%')
        self.assertEqual(SaleDiscount(kind='percent', value=Decimal('12.50'), reason='promo').label, 'Promo 12.5%')
        d = SaleDiscount(kind='amount', value=Decimal('5.00'), reason='other', note='bent')
        self.assertEqual(d.label, 'Other: bent')
        self.assertEqual(SaleDiscount(kind='amount', value=Decimal('5.00'), reason='promo').label, 'Promo')
        self.assertEqual(ArchivedSaleDiscount(kind='percent', value=Decimal('10.00'), reason='damaged').label,
                         'Damaged item 10%')

    def test_archived_item_subtotal_subtracts_discount(self):
        now = timezone.now()
        s = ArchivedSale.all_objects.create(id=1, tenant_id=self.tenant.id, status='completed',
                                            payment_method='cash', created_at=now)
        ai = ArchivedSaleItem.all_objects.create(tenant_id=self.tenant.id, sale=s, product_name='x',
                                                 quantity=2, unit_price=Decimal('50.00'),
                                                 discount=Decimal('15.00'))
        self.assertEqual(ai.gross, Decimal('100.00'))
        self.assertEqual(ai.subtotal, Decimal('85.00'))
        r = ArchivedRefund.all_objects.create(tenant_id=self.tenant.id, sale=s, refunded_at=now)
        ri = ArchivedRefundItem.all_objects.create(tenant_id=self.tenant.id, refund=r, product_name='x',
                                                   quantity=1, unit_price=Decimal('50.00'),
                                                   discount=Decimal('7.50'))
        self.assertEqual(ri.subtotal, Decimal('42.50'))
