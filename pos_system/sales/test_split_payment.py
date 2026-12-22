from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedRefund, ArchivedSale
from archive.services import archive_store
from sales.models import Refund, Sale
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user


class SplitSaleModelTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.cashier = make_user(self.store, 'till1')
        self.product = make_product(self.store, price='100.00', stock=100)

    def sale(self, **fields):
        """A completed sale of 1,000.00."""
        sale = make_sale(self.store, self.cashier, self.product, qty=10)
        Sale.all_objects.filter(pk=sale.pk).update(**fields)
        return Sale.all_objects.get(pk=sale.pk)

    def lines_loaded(self, sale):
        """Total reads the lines through the store-scoped manager."""
        with tenant_context(self.store.id):
            return Sale.objects.prefetch_related('items').get(pk=sale.pk)

    def test_defaults_are_not_split(self):
        new = Sale()
        self.assertEqual((new.split_method, new.split_amount, new.is_split), ('', Decimal('0'), False))
        self.assertEqual(Refund().split_amount, Decimal('0'))
        saved = self.sale()
        self.assertEqual((saved.split_method, saved.split_amount, saved.is_split), ('', Decimal('0'), False))

    def test_split_label(self):
        split = self.sale(split_method='gcash', split_amount=Decimal('300.00'))
        self.assertTrue(split.is_split)
        self.assertEqual(split.get_payment_method_display(), 'Cash + GCash')
        self.assertEqual(self.sale(payment_method='gcash').get_payment_method_display(), 'GCash')

    def test_cash_paid(self):
        split = self.sale(split_method='gcash', split_amount=Decimal('300.00'))
        self.assertEqual(self.lines_loaded(split).cash_paid, Decimal('700.00'))
        self.assertEqual(self.lines_loaded(self.sale()).cash_paid, Decimal('1000.00'))
        self.assertEqual(self.lines_loaded(self.sale(payment_method='gcash')).cash_paid, Decimal('0'))

    def test_archive_copies_split(self):
        Tenant.objects.filter(pk=self.store.pk).update(retention_days=90)
        self.store.refresh_from_db()
        sale = self.sale(split_method='gcash', split_amount=Decimal('300.00'),
                         created_at=timezone.now() - timedelta(days=120))
        refund = make_refund(sale, qty=8)  # 800.00 back: 700.00 cash, 100.00 GCash
        Refund.all_objects.filter(pk=refund.pk).update(split_amount=Decimal('100.00'))

        self.assertEqual(archive_store(self.store), 1)

        copy = ArchivedSale.all_objects.get(pk=sale.pk)
        self.assertEqual((copy.split_method, copy.split_amount, copy.is_split),
                         ('gcash', Decimal('300.00'), True))
        self.assertEqual(copy.get_payment_method_display(), 'Cash + GCash')
        self.assertEqual(ArchivedRefund.all_objects.get(sale_id=sale.pk).split_amount, Decimal('100.00'))
