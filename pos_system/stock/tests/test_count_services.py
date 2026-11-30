from decimal import Decimal

from django.test import TestCase

from products.models import Product
from stock.models import StockAdjustment, StockCount, StockCountLine
from stock.services import (
    StockError, apply_count, cancel_count, count_summary, record_count, start_count,
)
from stock.tests.helpers import make_count
from tenants.middleware import tenant_context
from tenants.test_utils import make_category, make_product, make_tenant, make_user

D = Decimal


class CountServiceTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.soaps = make_category(self.tenant, 'Soaps')
        self.food = make_category(self.tenant, 'Food')
        self.soap = make_product(self.tenant, 'Soap', stock=10, category=self.soaps)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('12.50'))
        self.bar = make_product(self.tenant, 'Bar', stock=4, category=self.soaps)
        self.rice = make_product(self.tenant, 'Rice', stock=0, category=self.food)
        Product.all_objects.filter(pk__in=[self.bar.pk, self.rice.pk]).update(is_active=False)
        self.salt = make_product(self.tenant, 'Salt', stock=6)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def start(self, categories=(), uncategorized=False, all_products=False, products=(), name=''):
        return start_count(category_ids=[c.pk for c in categories], uncategorized=uncategorized,
                           all_products=all_products, product_ids=[p.pk for p in products],
                           name=name, user=self.manager)

    def names(self, count):
        return sorted(StockCountLine.objects.filter(count=count).values_list('product__name', flat=True))

    def line(self, count, product):
        return StockCountLine.objects.get(count=count, product=product)

    def set_stock(self, product, stock):
        Product.all_objects.filter(pk=product.pk).update(stock=stock)

    def stock_of(self, product):
        return Product.all_objects.get(pk=product.pk).stock

    def test_start_by_category_includes_inactive_with_stock(self):
        count = self.start(categories=[self.soaps])
        self.assertEqual(self.names(count), ['Bar', 'Soap'])
        self.assertTrue(count.name.startswith('Count – Soaps – '))
        self.assertEqual(count.created_by, self.manager)

    def test_all_includes_uncategorized_and_skips_dead_items(self):
        count = self.start(all_products=True)
        self.assertEqual(self.names(count), ['Bar', 'Salt', 'Soap'])
        self.assertIn('All products', count.name)

    def test_uncategorized_choice(self):
        self.assertEqual(self.names(self.start(uncategorized=True)), ['Salt'])

    def test_overlap_refused(self):
        make_count(self.tenant, [self.soap])
        with self.assertRaises(StockError) as caught:
            self.start(categories=[self.soaps])
        self.assertEqual(caught.exception.errors['__all__'],
                         ['1 of these products are already on the open count "Test count".'])

    def test_empty_selection_and_no_products(self):
        with self.assertRaises(StockError) as caught:
            self.start()
        self.assertEqual(caught.exception.errors['__all__'], ['Choose at least one category or product.'])
        with self.assertRaises(StockError) as caught:
            self.start(categories=[self.food])
        self.assertEqual(caught.exception.errors['__all__'], ['No products to count in that selection.'])

    def test_record_snapshots_expected_and_overwrites(self):
        count = self.start(categories=[self.soaps])
        record_count(self.line(count, self.soap), counted=7, user=self.manager)
        line = self.line(count, self.soap)
        self.assertEqual((line.expected, line.counted, line.counted_by), (10, 7, self.manager))
        self.set_stock(self.soap, 9)
        record_count(line, counted=8, user=self.manager)
        line = self.line(count, self.soap)
        self.assertEqual((line.expected, line.counted), (9, 8))
        record_count(line, counted=None, user=self.manager)
        line = self.line(count, self.soap)
        self.assertEqual((line.expected, line.counted, line.counted_at), (None, None, None))

    def test_record_refused_on_closed_count(self):
        count = self.start(categories=[self.soaps])
        cancel_count(count, user=self.manager)
        with self.assertRaises(StockError) as caught:
            record_count(self.line(count, self.soap), counted=3, user=self.manager)
        self.assertEqual(caught.exception.errors['__all__'], ['This count is already cancelled.'])

    def test_apply_uses_difference_not_absolute(self):
        count = self.start(categories=[self.soaps])
        record_count(self.line(count, self.soap), counted=7, user=self.manager)
        self.set_stock(self.soap, 8)                     # 2 sold while counting
        [adj] = apply_count(count, user=self.manager)
        self.assertEqual(self.stock_of(self.soap), 5)
        self.assertEqual((adj.quantity_change, adj.reason, adj.count_id, adj.note), (-3, 'count', count.pk, ''))
        self.assertEqual(adj.unit_cost, D('12.50'))

    def test_apply_clips_at_zero_with_note(self):
        self.set_stock(self.soap, 12)
        count = self.start(categories=[self.soaps])
        record_count(self.line(count, self.soap), counted=5, user=self.manager)
        self.set_stock(self.soap, 3)
        [adj] = apply_count(count, user=self.manager)
        self.assertEqual(self.stock_of(self.soap), 0)
        self.assertEqual(adj.quantity_change, -3)
        self.assertEqual(adj.note, 'Clipped: counted 5, expected 12, only 3 in stock')

    def test_apply_leaves_uncounted_and_zero_difference_alone(self):
        count = self.start(all_products=True)
        record_count(self.line(count, self.salt), counted=6, user=self.manager)    # matches
        record_count(self.line(count, self.bar), counted=6, user=self.manager)     # +2
        adjustments = apply_count(count, user=self.manager)
        self.assertEqual([(a.product_id, a.quantity_change) for a in adjustments], [(self.bar.pk, 2)])
        self.assertEqual((self.stock_of(self.soap), self.stock_of(self.salt), self.stock_of(self.bar)), (10, 6, 6))
        count.refresh_from_db()
        self.assertEqual((count.status, count.applied_by), ('applied', self.manager))
        self.assertIsNotNone(count.applied_at)

    def test_apply_twice_refused(self):
        count = self.start(categories=[self.soaps])
        record_count(self.line(count, self.soap), counted=7, user=self.manager)
        stale = StockCount.all_objects.get(pk=count.pk)
        apply_count(count, user=self.manager)
        with self.assertRaises(StockError) as caught:
            apply_count(stale, user=self.manager)
        self.assertEqual(caught.exception.errors['__all__'], ['This count is already applied.'])
        self.assertEqual(self.stock_of(self.soap), 7)
        self.assertEqual(StockAdjustment.all_objects.count(), 1)

    def test_summary_keeps_short_and_over_apart(self):
        Product.all_objects.filter(pk=self.bar.pk).update(cost=D('12.50'))
        count = self.start(all_products=True)
        record_count(self.line(count, self.soap), counted=7, user=self.manager)    # short 3
        record_count(self.line(count, self.bar), counted=6, user=self.manager)     # over 2
        summary = count_summary(count)
        self.assertEqual((summary['total'], summary['counted']), (3, 2))
        self.assertEqual((summary['short_items'], summary['short_value']), (3, D('37.50')))
        self.assertEqual((summary['over_items'], summary['over_value']), (2, D('25.00')))

    def test_record_locks_the_count_before_checking_it_is_open(self):
        # Apply and cancel lock the count; record must too, or an entry can land
        # on a count after it was applied (on Postgres; SQLite ignores row locks).
        from unittest import mock
        from django.db.models import QuerySet
        count = self.start(categories=[self.soaps])
        locked = []
        original = QuerySet.select_for_update

        def spy(qs, *args, **kwargs):
            locked.append(qs.model)
            return original(qs, *args, **kwargs)

        with mock.patch.object(QuerySet, 'select_for_update', spy):
            record_count(self.line(count, self.soap), counted=7, user=self.manager)
        self.assertEqual(locked[0], StockCount)
