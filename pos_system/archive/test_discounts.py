from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedRefund, ArchivedSale, ArchivedSaleDiscount, ArchivedSaleItem
from archive.services import archive_store
from sales.models import RefundItem, Sale, SaleDiscount, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login


class ArchivedDiscountTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager', can_access_reports=True)
        self.cashier = make_user(self.store, 'till1')
        self.p1 = make_product(self.store, name='Pandesal', price='45.00')
        self.p2 = make_product(self.store, name='Kape', price='20.00')
        self.sale = make_sale(self.store, self.cashier, self.p1, qty=2)          # 90.00
        SaleItem.all_objects.create(tenant_id=self.store.id, sale=self.sale, product=self.p2,
                                    quantity=1, unit_price=self.p2.price)       # 20.00
        Sale.all_objects.filter(pk=self.sale.pk).update(
            or_number=7, created_at=timezone.now() - timedelta(days=400))
        self.i1 = SaleItem.all_objects.get(sale=self.sale, product=self.p1)
        self.i2 = SaleItem.all_objects.get(sale=self.sale, product=self.p2)
        # 10.00 off the first line, plus 5.00 whole-sale spread onto the second.
        SaleItem.all_objects.filter(pk=self.i1.pk).update(discount=Decimal('10.00'))
        SaleItem.all_objects.filter(pk=self.i2.pk).update(discount=Decimal('5.00'))
        self.line_d = SaleDiscount.all_objects.create(
            tenant_id=self.store.id, sale=self.sale, sale_item=self.i1, kind='percent',
            value=Decimal('11.11'), amount=Decimal('10.00'), reason='promo',
            given_by=self.cashier, approved_by=self.manager)
        SaleDiscount.all_objects.create(
            tenant_id=self.store.id, sale=self.sale, sale_item=None, kind='amount',
            value=Decimal('5.00'), amount=Decimal('5.00'), reason='suki',
            given_by=self.cashier, approved_by=self.manager)

    def test_archiving_copies_discounts(self):
        archive_store(self.store)
        copy = ArchivedSale.all_objects.get(pk=self.sale.pk)
        self.assertEqual(copy.total, Decimal('95.00'))
        with tenant_context(self.store.id):
            self.assertEqual(copy.discount_total, Decimal('15.00'))
            self.assertEqual(copy.gross_total, Decimal('110.00'))
        a1 = ArchivedSaleItem.all_objects.get(sale=copy, product_name='Pandesal')
        a2 = ArchivedSaleItem.all_objects.get(sale=copy, product_name='Kape')
        self.assertEqual((a1.discount, a2.discount), (Decimal('10.00'), Decimal('5.00')))
        rows = {d.sale_item_id: d for d in ArchivedSaleDiscount.all_objects.filter(sale=copy)}
        self.assertEqual(len(rows), 2)
        line = rows[a1.pk]
        self.assertEqual((line.label, line.amount, line.given_by_name, line.approved_by_name),
                         ('Promo 11.11%', Decimal('10.00'), 'till1', 'mgr'))
        whole = rows[None]
        self.assertEqual((whole.label, whole.amount), ('Suki / loyal customer', Decimal('5.00')))
        self.assertFalse(SaleDiscount.all_objects.filter(sale_id=self.sale.pk).exists())

    def test_archived_refund_copies_discount_and_net_total(self):
        refund = make_refund(self.sale, qty=1)
        RefundItem.all_objects.filter(refund=refund, sale_item=self.i1).update(discount=Decimal('5.00'))
        RefundItem.all_objects.filter(refund=refund, sale_item=self.i2).update(discount=Decimal('5.00'))
        archive_store(self.store)
        ar = ArchivedRefund.all_objects.get(sale_id=self.sale.pk)
        self.assertEqual(ar.total, Decimal('55.00'))   # 45 + 20 - 10
        with tenant_context(self.store.id):
            self.assertEqual(sorted(i.discount for i in ar.items.all()), [Decimal('5.00')] * 2)

    def test_archived_receipt_shows_discount(self):
        archive_store(self.store)
        pos_login(self.client, self.manager)
        page = self.client.get(f'/archive/{self.sale.pk}/receipt/')
        self.assertContains(page, 'Less: Promo 11.11%')
        self.assertContains(page, 'Less: Suki / loyal customer (whole sale)')
        self.assertContains(page, 'Total discount')
