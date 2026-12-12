"""The till takes stock from batches itself; restocked refunds return it to them."""
from datetime import timedelta

from django.contrib.messages import get_messages
from django.test import TestCase
from django.utils import timezone

from batches.models import Batch, SaleItemBatch
from batches.tests.helpers import make_batch
from products.models import Product, ProductUnit
from sales.models import Sale, SaleItem
from sales.test_units import unit_post
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post

TODAY = timezone.localdate()
DAY = timedelta(days=1)


class BatchSaleBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.cashier = make_user(self.tenant, 'cash')
        self.milk = make_product(self.tenant, name='Milk', price='10.00', stock=0)
        pos_login(self.client, self.cashier)

    def track(self, product, *batches):
        """batches: (remaining, expiry). Keeps Product.stock equal to the batches."""
        made = [make_batch(self.tenant, product, n, expiry=e) for n, e in batches]
        Product.all_objects.filter(pk=product.pk).update(
            track_batches=True, stock=sum(n for n, _ in batches))
        return made

    def sell(self, qty, product=None, **kw):
        product = product or self.milk
        return self.client.post('/new/', sale_post([(product, qty, '10.00')], cash_tendered='1000.00', **kw))

    def stock(self, product=None):
        return Product.all_objects.get(pk=(product or self.milk).pk).stock

    def remaining(self, batch):
        return Batch.all_objects.get(pk=batch.pk).quantity_remaining


class CheckoutBatchTests(BatchSaleBase):
    def test_sale_takes_from_soonest_batch(self):
        late, soon = self.track(self.milk, (5, TODAY + 30 * DAY), (5, TODAY + 3 * DAY))
        self.sell(2)
        self.assertEqual(self.stock(), 8)
        self.assertEqual((self.remaining(soon), self.remaining(late)), (3, 5))
        piece = SaleItemBatch.all_objects.get()
        self.assertEqual((piece.batch_id, piece.base_quantity, piece.refunded_quantity), (soon.pk, 2, 0))

    def test_sale_spans_two_batches_records_both_pieces(self):
        late, soon = self.track(self.milk, (5, TODAY + 30 * DAY), (2, TODAY + 3 * DAY))
        self.sell(4)
        self.assertEqual((self.remaining(soon), self.remaining(late)), (0, 3))
        got = {p.batch_id: p.base_quantity for p in SaleItemBatch.all_objects.all()}
        self.assertEqual(got, {soon.pk: 2, late.pk: 2})
        self.assertEqual(self.stock(), 3)

    def test_sale_never_takes_expired_batch(self):
        self.track(self.milk, (5, TODAY), (2, TODAY + 10 * DAY))
        resp = self.sell(3)
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 7)
        self.assertFalse(SaleItemBatch.all_objects.exists())
        self.assertTrue(any('only 2 in stock' in str(m) for m in get_messages(resp.wsgi_request)))

    def test_all_expired_refused_with_only_expired_message(self):
        self.track(self.milk, (5, TODAY - DAY))
        resp = self.client.post('/new/', sale_post([(self.milk, 1, '10.00')], cash_tendered='1000.00'),
                                HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertFalse(resp.json()['success'])
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(), 5)

    def test_refused_line_refuses_whole_sale(self):
        self.track(self.milk, (5, TODAY - DAY))
        bread = make_product(self.tenant, name='Bread', price='10.00', stock=10)
        self.client.post('/new/', sale_post([(bread, 2, '10.00'), (self.milk, 1, '10.00')],
                                            cash_tendered='1000.00'))
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(bread), 10)

    def test_held_sale_takes_no_batches(self):
        (b,) = self.track(self.milk, (5, None))
        self.sell(2, status='pending')
        self.assertEqual(Sale.all_objects.get().status, 'pending')
        self.assertEqual(self.remaining(b), 5)
        self.assertFalse(SaleItemBatch.all_objects.exists())

    def test_completing_held_sale_allocates(self):
        (b,) = self.track(self.milk, (5, None))
        self.sell(2, status='pending')
        sale = Sale.all_objects.get()
        resp = self.client.post(f'/pending/{sale.pk}/resume/',
                                sale_post([(self.milk, 2, '10.00')], cash_tendered='1000.00'))
        self.assertEqual(Sale.all_objects.get().status, 'completed', resp.content[:300])
        self.assertEqual(self.remaining(b), 3)
        self.assertEqual(self.stock(), 3)
        self.assertEqual(SaleItemBatch.all_objects.get().base_quantity, 2)

    def test_untracked_product_sale_unchanged_no_pieces(self):
        bread = make_product(self.tenant, name='Bread', price='10.00', stock=10)
        self.sell(3, product=bread)
        self.assertEqual(self.stock(bread), 7)
        self.assertFalse(SaleItemBatch.all_objects.exists())

    def test_case_sale_allocates_base_units(self):
        (b,) = self.track(self.milk, (30, None))
        case = ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=self.milk, name='Case', factor=12,
            price='100.00', barcode='4800000000111')
        self.client.post('/new/', unit_post([(self.milk, 1, case)], cash_tendered='1000.00'))
        self.assertEqual(self.remaining(b), 18)
        self.assertEqual(self.stock(), 18)
        self.assertEqual(SaleItemBatch.all_objects.get().base_quantity, 12)

    def test_two_lines_of_one_product_split_pieces_between_items(self):
        self.track(self.milk, (5, TODAY + 3 * DAY), (5, TODAY + 9 * DAY))
        case = ProductUnit.all_objects.create(
            tenant_id=self.tenant.id, product=self.milk, name='Case', factor=4,
            price='36.00', barcode='4800000000112')
        self.client.post('/new/', unit_post([(self.milk, 1, case), (self.milk, 3, None)],
                                            cash_tendered='1000.00'))
        by_item = {}
        for p in SaleItemBatch.all_objects.select_related('sale_item'):
            by_item.setdefault(p.sale_item.base_quantity, 0)
            by_item[p.sale_item.base_quantity] += p.base_quantity
        self.assertEqual(by_item, {4: 4, 3: 3})
        self.assertEqual(self.stock(), 3)


class RefundBatchTests(BatchSaleBase):
    def setUp(self):
        super().setUp()
        self.client.post('/accounts/logout/')
        pos_login(self.client, make_user(self.tenant, 'mgr', role='manager'))  # refunds are manager-only

    def refund(self, item, qty, restock=True):
        data = {f'qty_{item.pk}': str(qty)}
        if restock:
            data[f'restock_{item.pk}'] = 'on'
        return self.client.post(f'/refund/{item.sale_id}/', data)

    def sold(self, qty, *batches):
        made = self.track(self.milk, *batches)
        self.sell(qty)
        return made, SaleItem.all_objects.get()

    def test_restocked_refund_returns_to_original_batch_even_if_expired(self):
        (b,), item = self.sold(2, (5, TODAY + 3 * DAY))
        Batch.all_objects.filter(pk=b.pk).update(expiry_date=TODAY - DAY)
        self.refund(item, 2)
        self.assertEqual(self.remaining(b), 5)
        self.assertEqual(self.stock(), 5)
        self.assertEqual(SaleItemBatch.all_objects.get().refunded_quantity, 2)

    def test_partial_refund_twice_continues_from_first_taken(self):
        (late, soon), item = self.sold(4, (5, TODAY + 30 * DAY), (2, TODAY + 3 * DAY))
        self.assertEqual((self.remaining(soon), self.remaining(late)), (0, 3))
        self.refund(item, 1)
        self.assertEqual((self.remaining(soon), self.remaining(late)), (1, 3))
        self.refund(item, 2)
        self.assertEqual((self.remaining(soon), self.remaining(late)), (2, 4))
        self.refund(item, 1)
        self.assertEqual((self.remaining(soon), self.remaining(late)), (2, 5))
        self.assertEqual(self.stock(), 7)

    def test_unrestocked_refund_returns_nothing_to_batches(self):
        (b,), item = self.sold(2, (5, None))
        self.refund(item, 2, restock=False)
        self.assertEqual(self.remaining(b), 3)
        self.assertEqual(self.stock(), 3)

    def test_restocked_refund_of_pre_tracking_sale_makes_adjustment_batch(self):
        self.milk = make_product(self.tenant, name='Cheese', price='10.00', stock=5)
        self.sell(2)
        item = SaleItem.all_objects.get()
        make_batch(self.tenant, self.milk, 3)  # tracked afterwards: opening batch of what is on the shelf
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True)
        self.refund(item, 2)
        self.assertEqual(self.stock(), 5)
        extra = Batch.all_objects.get(source='adjustment')
        self.assertEqual((extra.quantity_remaining, extra.expiry_date), (2, None))
        self.assertEqual(sum(b.quantity_remaining for b in Batch.all_objects.all()), 5)
