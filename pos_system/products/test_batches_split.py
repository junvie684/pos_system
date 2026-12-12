"""Splitting a base unit rescales a product's batches and the rows that point at them."""
from decimal import Decimal

from batches.models import AdjustmentBatch, Batch, SaleItemBatch
from batches.services import assert_in_sync
from batches.tests.helpers import make_batch
from products.models import Product
from products.split import split_base_unit
from products.test_split import SplitTestBase
from sales.models import SaleItem
from stock.models import StockAdjustment


class SplitBatchTests(SplitTestBase):
    def track(self):
        Product.all_objects.filter(pk=self.rice.pk).update(track_batches=True, stock=100)
        self.rice.refresh_from_db()
        self.big = make_batch(self.tenant, self.rice, 60, number='A')
        self.small = make_batch(self.tenant, self.rice, 40, number='B')
        Batch.all_objects.filter(pk=self.big.pk).update(quantity_received=70, unit_cost=Decimal('50.0000'))

    def split_now(self):
        split_base_unit(Product.all_objects.get(pk=self.rice.pk), new_base='½ kilo', factor=2, user=self.manager)

    def test_split_multiplies_batch_quantities_and_keeps_invariant(self):
        self.track()
        self.split_now()
        big, small = Batch.all_objects.get(pk=self.big.pk), Batch.all_objects.get(pk=self.small.pk)
        self.assertEqual((big.quantity_remaining, big.quantity_received, big.unit_cost),
                         (120, 140, Decimal('25.0000')))
        self.assertEqual((small.quantity_remaining, small.quantity_received, small.unit_cost), (80, 40 * 2, None))
        rice = Product.all_objects.get(pk=self.rice.pk)
        self.assertEqual(rice.stock, 200)
        assert_in_sync(rice)

    def test_split_rescales_allocation_rows(self):
        self.track()
        item = SaleItem.all_objects.get(sale=self.sale)
        piece = SaleItemBatch.all_objects.create(
            tenant_id=self.tenant.id, sale_item=item, batch=self.big, base_quantity=3, refunded_quantity=1)
        adjustment = StockAdjustment.all_objects.filter(product=self.rice).first()
        loss = AdjustmentBatch.all_objects.create(
            tenant_id=self.tenant.id, adjustment=adjustment, batch=self.small, base_quantity=-2)
        self.split_now()
        piece.refresh_from_db()
        loss.refresh_from_db()
        self.assertEqual((piece.base_quantity, piece.refunded_quantity, loss.base_quantity), (6, 2, -4))

    def test_split_rescales_dormant_batches_of_untracked_product(self):
        Product.all_objects.filter(pk=self.rice.pk).update(stock=100)
        dormant = make_batch(self.tenant, self.rice, 100)
        self.split_now()
        self.assertEqual(Batch.all_objects.get(pk=dormant.pk).quantity_remaining, 200)

    def test_split_untracked_product_unchanged(self):
        self.split_now()
        self.assertFalse(Batch.all_objects.exists())
        self.assertFalse(SaleItemBatch.all_objects.exists())
        self.assertEqual(Product.all_objects.get(pk=self.rice.pk).stock, 200)

    def test_split_leaves_other_products_batches_alone(self):
        self.track()
        other = Product.all_objects.create(tenant_id=self.tenant.id, name='Salt', price=Decimal('5.00'), stock=7,
                                           track_batches=True)
        theirs = make_batch(self.tenant, other, 7)
        self.split_now()
        self.assertEqual(Batch.all_objects.get(pk=theirs.pk).quantity_remaining, 7)
