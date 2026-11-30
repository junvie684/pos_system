from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from products.models import Product
from receiving.models import Delivery, DeliveryLine
from receiving.services import ReceivingError, VoidBlocked, receive_delivery, void_delivery
from receiving.tests.helpers import make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user

D = Decimal


class ServiceTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.supplier = make_supplier(self.tenant)
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('10.00'))
        self.ctx = tenant_context(self.tenant.id)
        self.ctx.__enter__()
        self.addCleanup(self.ctx.__exit__, None, None, None)
        self.today = timezone.localdate()

    def receive(self, cost, qty=24, product=None, day=None):
        return receive_delivery(supplier=self.supplier, delivered_on=day or self.today, receipt_number='DR-1',
                                notes='', lines=[(product or self.soap, None, qty, D(cost))], user=self.manager)

    def soap_now(self):
        return Product.all_objects.get(pk=self.soap.pk)

    def test_receive_adds_stock_and_sets_cost(self):
        d = self.receive('12.00')
        self.assertEqual(self.soap_now().stock, 34)
        self.assertEqual(self.soap_now().cost, D('12.00'))
        line = DeliveryLine.all_objects.get(delivery=d)
        self.assertEqual(line.previous_cost, D('10.00'))
        self.assertEqual(d.recorded_by, self.manager)

    def test_receive_product_without_cost_records_none_previous(self):
        Product.all_objects.filter(pk=self.soap.pk).update(cost=None)
        d = self.receive('7.50')
        self.assertIsNone(DeliveryLine.all_objects.get(delivery=d).previous_cost)
        self.assertEqual(self.soap_now().cost, D('7.50'))

    def test_backdated_delivery_keeps_newer_cost(self):
        self.receive('12.00', qty=5)
        self.receive('9.00', qty=3, day=self.today - timedelta(days=1))
        self.assertEqual(self.soap_now().cost, D('12.00'))
        self.assertEqual(self.soap_now().stock, 18)

    def test_failure_midway_saves_nothing(self):
        rice = make_product(self.tenant, 'Rice', stock=5)
        real_save = DeliveryLine.save
        calls = []

        def flaky_save(line, *args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('disk full')
            return real_save(line, *args, **kwargs)

        with mock.patch.object(DeliveryLine, 'save', flaky_save), self.assertRaises(RuntimeError):
            receive_delivery(supplier=self.supplier, delivered_on=self.today, receipt_number='', notes='',
                             lines=[(self.soap, None, 4, D('11.00')), (rice, None, 2, D('3.00'))], user=self.manager)
        self.assertFalse(Delivery.all_objects.exists())
        self.assertEqual(self.soap_now().stock, 10)
        self.assertEqual(self.soap_now().cost, D('10.00'))

    def test_void_subtracts_stock_and_restores_cost(self):
        d = self.receive('12.00')
        void_delivery(d, user=self.manager, reason='Wrong supplier')
        self.assertEqual(self.soap_now().stock, 10)
        self.assertEqual(self.soap_now().cost, D('10.00'))
        d.refresh_from_db()
        self.assertEqual(d.voided_by, self.manager)
        self.assertEqual(d.void_reason, 'Wrong supplier')
        self.assertIsNotNone(d.voided_at)

    def test_void_keeps_hand_edited_cost(self):
        d = self.receive('12.00')
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('13.00'))
        void_delivery(d, user=self.manager, reason='typo')
        self.assertEqual(self.soap_now().cost, D('13.00'))

    def test_voids_in_any_order_never_land_on_voided_cost(self):
        a = self.receive('12.00', qty=1)
        b = self.receive('15.00', qty=1)
        void_delivery(a, user=self.manager, reason='x')
        self.assertEqual(self.soap_now().cost, D('15.00'))
        void_delivery(b, user=self.manager, reason='x')
        self.assertEqual(self.soap_now().cost, D('10.00'))

    def test_void_falls_back_to_latest_remaining(self):
        self.receive('12.00', qty=1, day=self.today - timedelta(days=1))
        b = self.receive('15.00', qty=1)
        void_delivery(b, user=self.manager, reason='x')
        self.assertEqual(self.soap_now().cost, D('12.00'))

    def test_void_blocked_when_units_sold(self):
        Product.all_objects.filter(pk=self.soap.pk).update(stock=0)
        d = self.receive('12.00', qty=24)
        Product.all_objects.filter(pk=self.soap.pk).update(stock=12)   # 12 sold since
        with self.assertRaises(VoidBlocked) as caught:
            void_delivery(d, user=self.manager, reason='x')
        self.assertEqual(caught.exception.messages, ["Can't void: Soap: 12 of 24 already sold."])
        self.assertEqual(self.soap_now().stock, 12)
        d.refresh_from_db()
        self.assertFalse(d.is_voided)

    def test_void_twice_refused(self):
        d = self.receive('12.00')
        void_delivery(d, user=self.manager, reason='x')
        stale = Delivery.all_objects.get(pk=d.pk)
        stale.voided_at = None
        with self.assertRaises(ReceivingError):
            void_delivery(stale, user=self.manager, reason='again')
        self.assertEqual(self.soap_now().stock, 10)

    def test_void_needs_reason(self):
        d = self.receive('12.00')
        with self.assertRaises(ReceivingError) as caught:
            void_delivery(d, user=self.manager, reason='  ')
        self.assertIn('reason', caught.exception.errors)
