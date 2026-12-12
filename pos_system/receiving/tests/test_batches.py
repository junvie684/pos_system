from datetime import date
from decimal import Decimal

from django.test import TestCase

from batches.models import Batch
from batches.services import assert_in_sync
from products.models import Product, ProductUnit
from receiving.forms import BatchDetails
from receiving.models import DeliveryLine
from receiving.services import VoidBlocked, receive_delivery, void_delivery
from receiving.tests.helpers import make_supplier
from receiving.tests.test_new_delivery import AJAX, delivery_post
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal
DAY = date(2026, 1, 1)


class BatchReceivingTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.user = make_user(self.tenant, 'mgr', role='manager', can_access_receiving=True)
        self.supplier = make_supplier(self.tenant)
        self.milk = make_product(self.tenant, 'Milk', stock=0)
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True, base_unit='carton')
        self.milk = Product.all_objects.get(pk=self.milk.pk)
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def receive(self, product=None, unit=None, qty=10, cost='12.00', details=None):
        product = product or self.milk
        return receive_delivery(
            supplier=self.supplier, delivered_on=DAY, receipt_number='R1', notes='',
            lines=[(product, unit, qty, D(cost))], user=self.user,
            batch_details={product.pk: details} if details else None)

    def stock(self, product=None):
        return Product.all_objects.get(pk=(product or self.milk).pk).stock

    def test_tracked_line_creates_batch_with_expiry_and_number(self):
        self.receive(details=BatchDetails(date(2026, 6, 1), 'LOT-7'))
        b = Batch.all_objects.get()
        self.assertEqual(self.stock(), 10)
        self.assertEqual((b.source, b.batch_number, b.expiry_date), ('delivery', 'LOT-7', date(2026, 6, 1)))
        self.assertEqual((b.quantity_received, b.quantity_remaining), (10, 10))
        self.assertEqual(b.unit_cost, D('12.00'))
        self.assertEqual(b.delivery_line, DeliveryLine.all_objects.get())
        assert_in_sync(Product.all_objects.get(pk=self.milk.pk))

    def test_blank_number_is_generated(self):
        self.receive()
        self.assertEqual(Batch.all_objects.get().batch_number, '20260101-01')

    def test_untracked_line_creates_no_batch(self):
        self.receive(product=self.soap)
        self.assertFalse(Batch.all_objects.exists())
        self.assertEqual(self.stock(self.soap), 20)

    def test_case_unit_creates_batch_in_base_units(self):
        case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.milk, name='Case',
                                              factor=12, price=D('500.00'))
        self.receive(unit=case, qty=2, cost='120.00')
        b = Batch.all_objects.get()
        self.assertEqual((b.quantity_received, self.stock()), (24, 24))
        self.assertEqual(b.unit_cost, D('10.00'))

    def test_void_untouched_delivery_removes_batch_and_stock(self):
        d = self.receive()
        void_delivery(d, user=self.user, reason='wrong')
        self.assertFalse(Batch.all_objects.exists())
        self.assertEqual(self.stock(), 0)
        self.assertEqual(DeliveryLine.all_objects.filter(delivery=d).count(), 1)

    def _sell(self, n):
        Batch.all_objects.update(quantity_remaining=10 - n)
        Product.all_objects.filter(pk=self.milk.pk).update(stock=10 - n)

    def test_void_blocked_when_batch_partly_sold(self):
        d = self.receive()
        self._sell(4)
        with self.assertRaises(VoidBlocked) as cm:
            void_delivery(d, user=self.user, reason='wrong')
        self.assertEqual(cm.exception.messages,
                         ["Can't void: Milk: 4 of 10 already sold or written off."])
        self.assertTrue(Batch.all_objects.exists())
        self.assertEqual(self.stock(), 6)

    def test_void_blocked_when_batch_partly_written_off(self):
        d = self.receive()
        self._sell(1)
        with self.assertRaises(VoidBlocked) as cm:
            void_delivery(d, user=self.user, reason='wrong')
        self.assertEqual(cm.exception.messages,
                         ["Can't void: Milk: 1 of 10 already sold or written off."])

    def test_void_allowed_after_batch_number_edited(self):
        d = self.receive()
        Batch.all_objects.update(batch_number='EDITED', expiry_date=date(2027, 1, 1))
        void_delivery(d, user=self.user, reason='wrong')
        self.assertFalse(Batch.all_objects.exists())

    def test_view_rejects_bad_expiry_date(self):
        pos_login(self.client, self.user)
        data = delivery_post(self.supplier, [(self.milk, 5, '9.00')])
        data['lines-0-expiry'] = '31/12/2026'
        resp = self.client.post('/receiving/new/', data, **AJAX).json()
        self.assertFalse(resp['success'])
        self.assertEqual(resp['errors']['lines-0-expiry'], ['Enter a valid date.'])
        self.assertFalse(Batch.all_objects.exists())

    def test_view_creates_batch_from_posted_details(self):
        pos_login(self.client, self.user)
        data = delivery_post(self.supplier, [(self.milk, 5, '9.00')])
        data['lines-0-expiry'] = '2026-12-31'
        data['lines-0-batch_number'] = 'A1'
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])
        b = Batch.all_objects.get()
        self.assertEqual((b.batch_number, b.expiry_date), ('A1', date(2026, 12, 31)))
