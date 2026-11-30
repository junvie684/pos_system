from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product
from stock.models import StockAdjustment
from stock.services import StockError, VoidBlocked, log_losses, loss_totals, void_adjustment
from stock.tests.helpers import make_adjustment
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user

D = Decimal


class LossServiceTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('12.50'))
        self.soap.refresh_from_db()
        self.rice = make_product(self.tenant, 'Rice', stock=3)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def stock_of(self, product):
        return Product.all_objects.get(pk=product.pk).stock

    def test_log_losses_takes_stock_off_and_snapshots_cost(self):
        soap_row, rice_row = log_losses(lines=[(self.soap, 2, 'damaged', 'Dropped'), (self.rice, 1, 'expired', '')],
                                        user=self.manager)
        self.assertEqual((self.stock_of(self.soap), self.stock_of(self.rice)), (8, 2))
        self.assertEqual((soap_row.quantity_change, soap_row.unit_cost, soap_row.reason), (-2, D('12.50'), 'damaged'))
        self.assertEqual(soap_row.recorded_by, self.manager)
        self.assertEqual(soap_row.note, 'Dropped')
        self.assertIsNone(rice_row.unit_cost)

    def test_any_line_over_stock_saves_nothing(self):
        with self.assertRaises(StockError) as caught:
            log_losses(lines=[(self.soap, 2, 'damaged', ''), (self.rice, 5, 'missing', '')], user=self.manager)
        self.assertEqual(caught.exception.errors, {'lines-1-quantity': ['Only 3 in stock.']})
        self.assertFalse(StockAdjustment.all_objects.exists())
        self.assertEqual(self.stock_of(self.soap), 10)

    def test_void_gives_stock_back(self):
        [row] = log_losses(lines=[(self.soap, 2, 'damaged', '')], user=self.manager)
        void_adjustment(row, user=self.manager, reason='Wrong item')
        self.assertEqual(self.stock_of(self.soap), 10)
        row.refresh_from_db()
        self.assertTrue(row.is_voided)
        self.assertEqual((row.voided_by, row.void_reason), (self.manager, 'Wrong item'))

    def test_void_blocked_when_stock_would_go_negative(self):
        row = make_adjustment(self.tenant, self.rice, 5, reason='count')
        Product.all_objects.filter(pk=self.rice.pk).update(stock=2)
        with self.assertRaises(VoidBlocked) as caught:
            void_adjustment(row, user=self.manager, reason='x')
        self.assertEqual(caught.exception.messages, ["Can't void: Rice: only 2 in stock, needs 5."])
        self.assertEqual(self.stock_of(self.rice), 2)
        row.refresh_from_db()
        self.assertFalse(row.is_voided)

    def test_void_twice_refused(self):
        [row] = log_losses(lines=[(self.soap, 2, 'damaged', '')], user=self.manager)
        stale = StockAdjustment.all_objects.get(pk=row.pk)
        void_adjustment(row, user=self.manager, reason='x')
        with self.assertRaises(StockError):
            void_adjustment(stale, user=self.manager, reason='again')
        self.assertEqual(self.stock_of(self.soap), 10)

    def test_void_needs_reason(self):
        [row] = log_losses(lines=[(self.soap, 2, 'damaged', '')], user=self.manager)
        with self.assertRaises(StockError) as caught:
            void_adjustment(row, user=self.manager, reason='  ')
        self.assertIn('reason', caught.exception.errors)

    def test_loss_totals_keep_lost_and_found_apart(self):
        make_adjustment(self.tenant, self.soap, -2, 'damaged', cost='12.50')
        make_adjustment(self.tenant, self.soap, -1, 'count', cost='12.50')
        make_adjustment(self.tenant, self.soap, 4, 'count', cost='12.50')
        make_adjustment(self.tenant, self.rice, -1, 'missing')
        voided = make_adjustment(self.tenant, self.soap, -3, 'damaged', cost='12.50')
        StockAdjustment.all_objects.filter(pk=voided.pk).update(voided_at=timezone.now())

        totals = loss_totals(StockAdjustment.objects.all())
        self.assertEqual((totals['lost_items'], totals['lost_value']), (4, D('37.50')))
        self.assertEqual((totals['found_items'], totals['found_value']), (4, D('50.00')))
        self.assertEqual(totals['uncosted_items'], 1)
        damaged = next(r for r in totals['by_reason'] if r['reason'] == 'damaged')
        self.assertEqual((damaged['label'], damaged['items'], damaged['value']), ('Damaged', 2, D('25.00')))
