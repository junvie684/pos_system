"""Applying a count on a batch-tracked product settles through its batches."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import AdjustmentBatch, Batch
from batches.services import assert_in_sync
from batches.tests.helpers import make_batch
from products.models import Product
from stock.models import StockCountLine
from stock.services import apply_count, record_count, void_adjustment
from stock.tests.helpers import make_count
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
TODAY = timezone.localdate()
DAY = timedelta(days=1)


class CountBatchBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.milk = make_product(self.tenant, 'Milk', stock=0)
        self.late = make_batch(self.tenant, self.milk, 5, expiry=TODAY + 30 * DAY, number='L')
        self.soon = make_batch(self.tenant, self.milk, 4, expiry=TODAY + 3 * DAY, number='S')
        self.old = make_batch(self.tenant, self.milk, 2, expiry=TODAY - DAY, number='X')
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True, stock=11)
        self.milk.refresh_from_db()

    def count(self, counted, surplus_expiry=None):
        count = make_count(self.tenant, [self.milk], user=self.manager)
        line = StockCountLine.all_objects.get(count=count)
        record_count(line, counted=counted, user=self.manager, surplus_expiry=surplus_expiry)
        return count

    def remaining(self, batch):
        return Batch.all_objects.get(pk=batch.pk).quantity_remaining

    def stock(self):
        return Product.all_objects.get(pk=self.milk.pk).stock


class CountBatchServiceTests(CountBatchBase):
    def setUp(self):
        super().setUp()
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_count_shortage_takes_soonest_batch_expired_first_in_order(self):
        (adj,) = apply_count(self.count(6), user=self.manager)   # 11 -> 6: short by 5
        self.assertEqual((self.remaining(self.old), self.remaining(self.soon), self.remaining(self.late)), (0, 1, 5))
        self.assertEqual(self.stock(), 6)
        pieces = {p.batch_id: p.base_quantity for p in AdjustmentBatch.all_objects.filter(adjustment=adj)}
        self.assertEqual(pieces, {self.old.pk: -2, self.soon.pk: -3})
        assert_in_sync(Product.all_objects.get(pk=self.milk.pk))

    def test_count_shortage_cannot_exceed_total_clipped(self):
        count = self.count(0)
        Product.all_objects.filter(pk=self.milk.pk).update(stock=11)
        # a sale-equivalent drop after counting: batches and stock both fall by 4
        Batch.all_objects.filter(pk=self.soon.pk).update(quantity_remaining=0)
        Product.all_objects.filter(pk=self.milk.pk).update(stock=7)
        (adj,) = apply_count(count, user=self.manager)
        self.assertEqual(adj.quantity_change, -7)   # clipped to what is left, not the expected 11
        self.assertEqual(self.stock(), 0)
        self.assertEqual(sum(b.quantity_remaining for b in Batch.all_objects.all()), 0)

    def test_count_surplus_blank_date_makes_undated_batch(self):
        (adj,) = apply_count(self.count(14), user=self.manager)
        new = Batch.all_objects.get(source='adjustment')
        self.assertEqual((new.quantity_remaining, new.expiry_date, new.received_on), (3, None, TODAY))
        self.assertEqual(AdjustmentBatch.all_objects.get(adjustment=adj).base_quantity, 3)
        assert_in_sync(Product.all_objects.get(pk=self.milk.pk))

    def test_count_surplus_with_date(self):
        apply_count(self.count(13, surplus_expiry=TODAY + 8 * DAY), user=self.manager)
        self.assertEqual(Batch.all_objects.get(source='adjustment').expiry_date, TODAY + 8 * DAY)

    def test_surplus_date_kept_only_when_counted_exceeds_expected(self):
        count = self.count(14, surplus_expiry=TODAY + 8 * DAY)
        line = StockCountLine.all_objects.get(count=count)
        self.assertEqual(line.surplus_expiry, TODAY + 8 * DAY)
        record_count(line, counted=9, user=self.manager, surplus_expiry=TODAY + 8 * DAY)
        self.assertIsNone(StockCountLine.all_objects.get(pk=line.pk).surplus_expiry)

    def test_count_untracked_unchanged(self):
        rice = make_product(self.tenant, 'Rice', stock=3)
        count = make_count(self.tenant, [rice], user=self.manager)
        record_count(StockCountLine.all_objects.get(count=count), counted=5, user=self.manager,
                     surplus_expiry=TODAY + DAY)
        self.assertIsNone(StockCountLine.all_objects.get(count=count).surplus_expiry)
        apply_count(count, user=self.manager)
        self.assertEqual(Product.all_objects.get(pk=rice.pk).stock, 5)
        self.assertFalse(AdjustmentBatch.all_objects.exists())

    def test_void_count_adjustment_returns_to_same_batch(self):
        (adj,) = apply_count(self.count(6), user=self.manager)
        void_adjustment(adj, user=self.manager, reason='recount')
        self.assertEqual((self.remaining(self.old), self.remaining(self.soon)), (2, 4))
        self.assertEqual(self.stock(), 11)

    def test_void_of_surplus_count_takes_the_new_batch_back(self):
        (adj,) = apply_count(self.count(14), user=self.manager)
        void_adjustment(adj, user=self.manager, reason='recount')
        self.assertEqual(self.stock(), 11)
        self.assertEqual(Batch.all_objects.get(source='adjustment').quantity_remaining, 0)
        assert_in_sync(Product.all_objects.get(pk=self.milk.pk))


class CountBatchViewTests(CountBatchBase):
    def test_record_line_view_accepts_surplus_expiry(self):
        pos_login(self.client, self.manager)
        count = make_count(self.tenant, [self.milk], user=self.manager)
        line = StockCountLine.all_objects.get(count=count)
        resp = self.client.post(f'/stock/counts/{count.pk}/lines/{line.pk}/',
                                {'counted': '14', 'surplus_expiry': str(TODAY + 8 * DAY)}, **AJAX).json()
        self.assertTrue(resp['success'], resp)
        self.assertEqual(resp['line']['surplus_expiry'], str(TODAY + 8 * DAY))
        self.assertEqual(StockCountLine.all_objects.get(pk=line.pk).surplus_expiry, TODAY + 8 * DAY)

    def test_record_line_view_rejects_bad_date(self):
        pos_login(self.client, self.manager)
        count = make_count(self.tenant, [self.milk], user=self.manager)
        line = StockCountLine.all_objects.get(count=count)
        resp = self.client.post(f'/stock/counts/{count.pk}/lines/{line.pk}/',
                                {'counted': '14', 'surplus_expiry': 'soon'}, **AJAX).json()
        self.assertFalse(resp['success'])
        self.assertIn('surplus_expiry', resp['errors'])
        self.assertIsNone(StockCountLine.all_objects.get(pk=line.pk).counted)
