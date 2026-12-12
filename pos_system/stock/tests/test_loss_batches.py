"""Losses on batch-tracked products pick a batch; voiding returns units to the same batch."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import AdjustmentBatch, Batch
from batches.tests.helpers import make_batch
from products.models import Product
from stock.models import StockAdjustment
from stock.services import StockError, VoidBlocked, log_losses, void_adjustment
from stock.tests.test_loss_views import AJAX, loss_post
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

TODAY = timezone.localdate()
DAY = timedelta(days=1)


class LossBatchBase(TestCase):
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

    def stock(self):
        return Product.all_objects.get(pk=self.milk.pk).stock

    def remaining(self, batch):
        return Batch.all_objects.get(pk=batch.pk).quantity_remaining


class LossBatchServiceTests(LossBatchBase):
    def setUp(self):
        super().setUp()
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def test_loss_default_takes_soonest_including_expired(self):
        (row,) = log_losses(lines=[(self.milk, 3, 'expired', '')], user=self.manager)
        self.assertEqual((self.remaining(self.old), self.remaining(self.soon), self.remaining(self.late)), (0, 3, 5))
        self.assertEqual(self.stock(), 8)
        pieces = {p.batch_id: p.base_quantity for p in AdjustmentBatch.all_objects.filter(adjustment=row)}
        self.assertEqual(pieces, {self.old.pk: -2, self.soon.pk: -1})

    def test_loss_from_chosen_batch(self):
        (row,) = log_losses(lines=[(self.milk, 2, 'damaged', '')], user=self.manager,
                            batches={self.milk.pk: self.late})
        self.assertEqual((self.remaining(self.late), self.remaining(self.soon)), (3, 4))
        self.assertEqual(self.stock(), 9)
        self.assertEqual(AdjustmentBatch.all_objects.get(adjustment=row).base_quantity, -2)

    def test_loss_over_batch_remaining_refused_nothing_saved(self):
        with self.assertRaises(StockError) as ctx:
            log_losses(lines=[(self.milk, 5, 'damaged', '')], user=self.manager,
                       batches={self.milk.pk: self.soon})
        self.assertEqual(ctx.exception.errors, {'lines-0-quantity': ['Only 4 in this batch.']})
        self.assertFalse(StockAdjustment.all_objects.exists())
        self.assertEqual((self.stock(), self.remaining(self.soon)), (11, 4))

    def test_void_loss_returns_to_same_batch(self):
        (row,) = log_losses(lines=[(self.milk, 2, 'damaged', '')], user=self.manager,
                            batches={self.milk.pk: self.late})
        void_adjustment(row, user=self.manager, reason='mistake')
        self.assertEqual(self.remaining(self.late), 5)
        self.assertEqual(self.stock(), 11)

    def test_void_of_default_loss_returns_to_each_batch_taken_from(self):
        (row,) = log_losses(lines=[(self.milk, 3, 'expired', '')], user=self.manager)
        void_adjustment(row, user=self.manager, reason='mistake')
        self.assertEqual((self.remaining(self.old), self.remaining(self.soon)), (2, 4))

    def test_void_of_surplus_blocked_when_batch_short(self):
        extra = make_batch(self.tenant, self.milk, 3, source='adjustment')
        Product.all_objects.filter(pk=self.milk.pk).update(stock=14)
        row = StockAdjustment.all_objects.create(
            tenant_id=self.tenant.id, product=self.milk, quantity_change=3, reason='count')
        AdjustmentBatch.all_objects.create(tenant_id=self.tenant.id, adjustment=row, batch=extra, base_quantity=3)
        Batch.all_objects.filter(pk=extra.pk).update(quantity_remaining=1)
        Product.all_objects.filter(pk=self.milk.pk).update(stock=12)
        with self.assertRaises(VoidBlocked) as ctx:
            void_adjustment(row, user=self.manager, reason='mistake')
        self.assertIn(extra.batch_number or str(extra.pk), ctx.exception.messages[0])
        self.assertEqual(self.remaining(extra), 1)

    def test_untracked_loss_unchanged(self):
        rice = make_product(self.tenant, 'Rice', stock=3)
        (row,) = log_losses(lines=[(rice, 2, 'damaged', '')], user=self.manager)
        self.assertEqual(Product.all_objects.get(pk=rice.pk).stock, 1)
        self.assertFalse(AdjustmentBatch.all_objects.exists())
        self.assertEqual(row.quantity_change, -2)


class LossBatchViewTests(LossBatchBase):
    def setUp(self):
        super().setUp()
        pos_login(self.client, make_user(self.tenant, 'stock1', can_access_stock=True))

    def test_lookup_lists_batches_for_tracked(self):
        data = self.client.get('/stock/api/products/', {'q': 'Milk'}, **AJAX).json()['products'][0]
        self.assertTrue(data['track_batches'])
        self.assertEqual([b['number'] for b in data['batches']], ['X', 'S', 'L'])
        self.assertEqual([b['expired'] for b in data['batches']], [True, False, False])
        self.assertEqual(data['batches'][1]['remaining'], 4)

    def test_lookup_untracked_has_no_batches(self):
        make_product(self.tenant, 'Rice', stock=3)
        data = self.client.get('/stock/api/products/', {'q': 'Rice'}, **AJAX).json()['products'][0]
        self.assertFalse(data['track_batches'])
        self.assertEqual(data['batches'], [])

    def test_post_with_chosen_batch(self):
        post = loss_post([(self.milk, 2, 'damaged', '')])
        post['lines-0-batch'] = str(self.late.pk)
        self.assertTrue(self.client.post('/stock/log/', post, **AJAX).json()['success'])
        self.assertEqual(self.remaining(self.late), 3)

    def test_post_with_batch_of_another_product_refused(self):
        rice = make_product(self.tenant, 'Rice', stock=3)
        post = loss_post([(rice, 1, 'damaged', '')])
        post['lines-0-batch'] = str(self.late.pk)
        data = self.client.post('/stock/log/', post, **AJAX).json()
        self.assertFalse(data['success'])
        self.assertIn('lines-0-batch', data['errors'])
        self.assertEqual(Product.all_objects.get(pk=rice.pk).stock, 3)

    def test_log_as_expired_prefill_url(self):
        resp = self.client.get(f'/stock/log/?product={self.milk.pk}&batch={self.old.pk}&reason=expired')
        self.assertEqual(resp.status_code, 200)
        pre = resp.context['prefill']
        self.assertEqual((pre['product']['name'], pre['batch_id'], pre['quantity'], pre['reason']),
                         ('Milk', self.old.pk, 2, 'expired'))
        self.assertContains(resp, 'Milk')
