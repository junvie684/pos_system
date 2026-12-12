"""A whole day of batch-tracked stock, with the stock-equals-batches invariant checked at every step,
and archiving a sale that has batch pieces."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from archive.models import ArchivedSale
from archive.services import archive_store
from batches.models import AdjustmentBatch, Batch, SaleItemBatch
from batches.services import assert_in_sync
from products.models import Product
from receiving.forms import BatchDetails
from receiving.services import receive_delivery
from receiving.tests.helpers import make_supplier
from sales.models import Sale, SaleItem
from stock.models import StockCountLine
from stock.services import apply_count, log_losses, record_count, start_count, void_adjustment
from tenants.middleware import tenant_context
from tenants.models import Tenant
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post

TODAY = timezone.localdate()
DAY = timedelta(days=1)
AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


class BatchesIntegrationBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', role='manager', can_access_receiving=True,
                                 can_access_stock=True, can_access_products=True)
        self.supplier = make_supplier(self.tenant)
        self.milk = make_product(self.tenant, 'Milk', price='10.00', stock=0)
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True)
        pos_login(self.client, self.manager)

    def product(self):
        return Product.all_objects.get(pk=self.milk.pk)

    def sync(self, expected_stock):
        product = self.product()
        self.assertEqual(product.stock, expected_stock)
        assert_in_sync(product)

    def receive(self, qty, expiry, number):
        with tenant_context(self.tenant.id):
            receive_delivery(supplier=self.supplier, delivered_on=TODAY, receipt_number=number, notes='',
                             lines=[(self.product(), None, qty, Decimal('12.00'))], user=self.manager,
                             batch_details={self.milk.pk: BatchDetails(expiry, number)})

    def sell(self, qty):
        return self.client.post('/new/', sale_post([(self.milk, qty, '10.00')], cash_tendered='1000.00'))


class FullDayTests(BatchesIntegrationBase):
    def test_full_day(self):
        self.receive(6, TODAY + 3 * DAY, 'A')
        self.receive(4, None, 'B')
        self.sync(10)
        a, b = Batch.all_objects.get(batch_number='A'), Batch.all_objects.get(batch_number='B')

        self.sell(8)                                   # soonest first: all of A, 2 of B
        self.sync(2)
        self.assertEqual((Batch.all_objects.get(pk=a.pk).quantity_remaining,
                          Batch.all_objects.get(pk=b.pk).quantity_remaining), (0, 2))

        sale_item = SaleItem.all_objects.get()
        self.client.post(f'/refund/{sale_item.sale_id}/',
                         {f'qty_{sale_item.pk}': '3', f'restock_{sale_item.pk}': 'on'})
        self.sync(5)                                   # back to A first (first taken, first returned)
        self.assertEqual(Batch.all_objects.get(pk=a.pk).quantity_remaining, 3)

        Batch.all_objects.filter(pk=a.pk).update(expiry_date=TODAY - DAY)   # A expires on the shelf
        self.assertEqual(self.product().sellable_stock, 2)
        self.assertEqual(self.sell(3).status_code, 302)  # only 2 good: refused
        self.sync(5)
        self.assertEqual(Sale.all_objects.filter(status='completed').count(), 1)

        with tenant_context(self.tenant.id):
            (loss,) = log_losses(lines=[(self.product(), 3, 'expired', '')], user=self.manager,
                                 batches={self.milk.pk: Batch.all_objects.get(pk=a.pk)})
        self.sync(2)

        with tenant_context(self.tenant.id):           # count finds 0 of the 2 left
            count = start_count(category_ids=[], uncategorized=False, all_products=False,
                                product_ids=[self.milk.pk], name='', user=self.manager)
            record_count(StockCountLine.objects.get(count=count), counted=0, user=self.manager)
            apply_count(count, user=self.manager)
        self.sync(0)

        with tenant_context(self.tenant.id):           # a later count finds 5, with a date
            count = start_count(category_ids=[], uncategorized=False, all_products=False,
                                product_ids=[self.milk.pk], name='', user=self.manager)
            record_count(StockCountLine.objects.get(count=count), counted=5, user=self.manager,
                         surplus_expiry=TODAY + 9 * DAY)
            apply_count(count, user=self.manager)
        self.sync(5)

        with tenant_context(self.tenant.id):
            void_adjustment(loss, user=self.manager, reason='miscounted')
        self.sync(8)
        self.assertEqual(Batch.all_objects.get(pk=a.pk).quantity_remaining, 3)

        for fields in ({}, {'track_batches': 'on'}):   # switch off, then on again
            product = self.product()
            data = {'name': 'Milk', 'category': '', 'price': '10.00', 'cost': str(product.cost), 'stock': str(product.stock),
                    'barcode': '', 'original_stock': str(product.stock), 'original_cost': str(product.cost), **fields}
            reply = self.client.post(f'/products/edit/{product.pk}/', data, **AJAX).json()
            self.assertTrue(reply['success'], reply)
        self.assertTrue(self.product().track_batches)
        self.sync(8)
        self.assertGreaterEqual(AdjustmentBatch.all_objects.count(), 3)


class ArchiveBatchTests(BatchesIntegrationBase):
    def test_archive_of_sale_with_batch_pieces_succeeds(self):
        Tenant.objects.filter(pk=self.tenant.pk).update(retention_days=90, auto_archive=True)
        self.receive(5, TODAY + 30 * DAY, 'A')
        self.sell(2)
        sale = Sale.all_objects.get()
        self.assertEqual(SaleItemBatch.all_objects.count(), 1)
        Sale.all_objects.filter(pk=sale.pk).update(created_at=timezone.now() - timedelta(days=120))
        self.assertEqual(archive_store(Tenant.objects.get(pk=self.tenant.pk)), 1)
        self.assertFalse(Sale.all_objects.filter(pk=sale.pk).exists())
        self.assertTrue(ArchivedSale.all_objects.filter(pk=sale.pk).exists())
        self.assertFalse(SaleItemBatch.all_objects.exists())      # the pieces went with the sale line
        self.assertEqual(Batch.all_objects.get().quantity_remaining, 3)   # the batch itself stays
        self.sync(3)
