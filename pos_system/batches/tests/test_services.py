from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch, SaleItemBatch
from batches.services import (
    NotEnoughGoodStock, add_batch, assert_in_sync, batch_total, expired_total, generate_batch_number,
    good_batches, return_to_pieces, sellable_total, settle_difference, take_for_sale, take_soonest,
)
from batches.tests.helpers import make_batch
from products.models import Product
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant

TODAY = timezone.localdate()


def days(n):
    return TODAY + timedelta(days=n)


class BatchEngineTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.p = make_product(self.tenant, 'Milk', stock=0)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def mk(self, remaining, expiry=None, received_on=None, number=''):
        return make_batch(self.tenant, self.p, remaining, expiry=expiry, received_on=received_on, number=number)

    def left(self, b):
        return Batch.all_objects.get(pk=b.pk).quantity_remaining

    def test_sell_order_dated_first_undated_last(self):
        self.mk(1, days(10), days(-9), 'p10')
        self.mk(1, None, days(-10), 'none')
        self.mk(1, days(5), days(-8), 'p5')
        self.assertEqual([b.batch_number for b in good_batches(self.p)], ['p5', 'p10', 'none'])

    def test_ties_go_to_oldest_received_then_pk(self):
        a = self.mk(1, days(5), days(-1), 'a')
        b = self.mk(1, days(5), days(-3), 'b')
        c = self.mk(1, days(5), days(-3), 'c')
        self.assertEqual([x.pk for x in good_batches(self.p)], [b.pk, c.pk, a.pk])

    def test_expiry_today_is_expired_tomorrow_is_good(self):
        self.mk(5, TODAY)
        self.mk(5, days(1))
        self.assertEqual(sellable_total(self.p), 5)
        self.assertEqual(expired_total(self.p), 5)

    def test_take_for_sale_spans_batches(self):
        b1 = self.mk(3, days(5))
        b2 = self.mk(4, days(10))
        pieces = take_for_sale(self.p, 5)
        self.assertEqual([(b.pk, q) for b, q in pieces], [(b1.pk, 3), (b2.pk, 2)])
        self.assertEqual((self.left(b1), self.left(b2)), (0, 2))

    def test_take_for_sale_refuses_when_only_expired(self):
        e1 = self.mk(4, days(-2))
        e2 = self.mk(2, TODAY)
        with self.assertRaises(NotEnoughGoodStock) as cm:
            take_for_sale(self.p, 1)
        self.assertEqual((cm.exception.good, cm.exception.expired), (0, 6))
        self.assertEqual((self.left(e1), self.left(e2)), (4, 2))

    def test_take_for_sale_refuses_partial_leaves_nothing_changed(self):
        b1 = self.mk(3, days(5))
        with self.assertRaises(NotEnoughGoodStock) as cm:
            take_for_sale(self.p, 5)
        self.assertEqual(cm.exception.good, 3)
        self.assertEqual(self.left(b1), 3)

    def test_take_soonest_includes_expired(self):
        e = self.mk(2, days(-1))
        g = self.mk(5, days(3))
        pieces = take_soonest(self.p, 4)
        self.assertEqual([(b.pk, q) for b, q in pieces], [(e.pk, 2), (g.pk, 2)])
        self.assertEqual((self.left(e), self.left(g)), (0, 3))
        with self.assertRaises(ValueError):
            take_soonest(self.p, 4)

    def test_return_to_pieces_first_taken_first_returned_twice(self):
        b1 = self.mk(0, days(5))
        b2 = self.mk(0, days(10))
        item = _make_sale_item(self.tenant, self.p)
        p1 = SaleItemBatch.all_objects.create(tenant_id=self.tenant.id, sale_item=item, batch=b1, base_quantity=3)
        p2 = SaleItemBatch.all_objects.create(tenant_id=self.tenant.id, sale_item=item, batch=b2, base_quantity=2)
        return_to_pieces([p1, p2], 2)
        self.assertEqual((self.left(b1), self.left(b2)), (2, 0))
        p1.refresh_from_db(); p2.refresh_from_db()
        return_to_pieces([p1, p2], 2)
        self.assertEqual((self.left(b1), self.left(b2)), (3, 1))
        p1.refresh_from_db(); p2.refresh_from_db()
        self.assertEqual([p1.refunded_quantity, p2.refunded_quantity], [3, 1])

    def test_generate_batch_number_sequence(self):
        d = date(2026, 12, 12)
        self.assertEqual(generate_batch_number(self.p, d), '20261212-01')
        add_batch(self.p, 5, source='opening', received_on=d)
        self.assertEqual(generate_batch_number(self.p, d), '20261212-02')

    def test_add_batch_generates_number_when_blank(self):
        b = add_batch(self.p, 5, source='delivery', received_on=date(2026, 12, 12), expiry_date=days(9))
        self.assertEqual((b.batch_number, b.quantity_received, b.quantity_remaining), ('20261212-01', 5, 5))
        self.assertEqual(b.tenant_id, self.tenant.id)

    def test_settle_difference_surplus_creates_adjustment_batch_with_expiry(self):
        result = settle_difference(self.p, 4, expiry_date=days(20))
        self.assertEqual(len(result), 1)
        batch, qty = result[0]
        self.assertEqual(qty, 4)
        self.assertEqual((batch.source, batch.quantity_remaining, batch.expiry_date, batch.received_on),
                         ('adjustment', 4, days(20), TODAY))
        self.assertTrue(batch.batch_number)

    def test_settle_difference_shortage_takes_soonest(self):
        b1 = self.mk(2, days(5))
        b2 = self.mk(5, days(10))
        result = settle_difference(self.p, -4)
        self.assertEqual([(b.pk, q) for b, q in result], [(b1.pk, -2), (b2.pk, -2)])
        self.assertEqual((self.left(b1), self.left(b2)), (0, 3))

    def test_assert_in_sync(self):
        self.mk(3)
        self.mk(2, days(4))
        self.assertEqual(batch_total(self.p), 5)
        self.p.stock = 5
        assert_in_sync(self.p)
        self.p.stock = 6
        with self.assertRaises(AssertionError) as cm:
            assert_in_sync(self.p)
        self.assertIn('5', str(cm.exception))
        self.assertIn('6', str(cm.exception))


def _make_sale_item(tenant, product):
    from sales.models import Sale, SaleItem
    sale = Sale.all_objects.create(tenant_id=tenant.id)
    return SaleItem.all_objects.create(tenant_id=tenant.id, sale=sale, product=product, quantity=5,
                                       unit_price=1, base_quantity=5)
