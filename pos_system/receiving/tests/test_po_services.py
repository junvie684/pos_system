from datetime import date
from decimal import Decimal

from django.test import TestCase

from batches.models import Batch
from products.models import Product, ProductUnit
from receiving.forms import BatchDetails
from receiving.models import Delivery, DeliveryLine, PurchaseEvent
from receiving.services import (ReceivingError, cancel_order, create_order, edit_order,
                                receive_delivery, receive_order)
from receiving.tests.helpers import make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user

D = Decimal


class POServiceTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.user = make_user(self.tenant, 'stock1', can_access_receiving=True, role='manager')
        cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('20.0000'), base_unit='bottle')
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def cola_now(self):
        return Product.all_objects.get(pk=self.cola.pk)

    def order(self, qty=24, cost='1350.00', unit='case'):
        unit = self.case if unit == 'case' else unit
        return create_order(supplier=self.supplier, lines=[(self.cola, unit, qty, D(cost))],
                            notes='n', user=self.user)

    def receive(self, order, qty, cost, **kw):
        line = order.lines.get()
        args = dict(received={line.pk: (qty, D(cost))}, delivered_on=date(2026, 12, 1),
                    receipt_number='R1', notes='', user=self.user)
        args.update(kw)
        return receive_order(order, **args)

    def kinds(self, order):
        return list(PurchaseEvent.all_objects.filter(order=order).values_list('kind', flat=True))

    def test_create_order_changes_no_stock_or_cost(self):
        o = self.order()
        self.assertEqual(o.status, Delivery.ORDERED)
        self.assertEqual((self.cola_now().stock, self.cola_now().cost), (5, D('20.0000')))
        self.assertFalse(Batch.all_objects.exists())
        line = o.lines.get()
        self.assertEqual((line.quantity, line.ordered_quantity, line.ordered_unit_cost, line.unit_factor,
                          line.unit_name, line.base_unit_at_order),
                         (0, 24, D('1350.00'), 24, 'Case', 'bottle'))
        ev = PurchaseEvent.all_objects.get(order=o)
        self.assertEqual(ev.kind, 'created')
        self.assertEqual(ev.data, {'lines': [[self.cola.pk, 'Case', 24, '1350.00']]})

    def test_latest_line_breaks_same_day_ties_by_when_received(self):
        from receiving.services import latest_line
        first, second = self.order(), self.order()      # first is ordered first ...
        self.receive(second, 24, '1350.00')
        self.receive(first, 24, '1400.00')              # ... but received last, same date
        self.assertEqual(latest_line(self.cola), first.lines.get())

    def test_receive_order_with_a_line_missing_is_a_clean_error(self):
        o = self.order()
        with self.assertRaises(ReceivingError) as ctx:
            receive_order(o, received={}, delivered_on=date(2026, 12, 1), receipt_number='',
                          notes='', user=self.user)
        self.assertIn('changed while you were receiving', ctx.exception.errors['__all__'][0])
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.ORDERED)

    def test_edit_order_logs_before_and_after(self):
        o = self.order()
        edit_order(o, supplier=self.supplier, lines=[(self.cola, None, 10, D('50.00'))],
                   notes='new', user=self.user)
        line = o.lines.get()
        self.assertEqual((line.ordered_quantity, line.unit_factor), (10, 1))
        ev = PurchaseEvent.all_objects.get(order=o, kind='edited')
        self.assertEqual(ev.data['before']['lines'], [[self.cola.pk, 'Case', 24, '1350.00']])
        self.assertEqual(ev.data['after']['lines'], [[self.cola.pk, '', 10, '50.00']])
        self.assertEqual((ev.data['before']['notes'], ev.data['after']['notes']), ('n', 'new'))
        self.assertEqual(ev.data['after']['supplier'], self.supplier.pk)

    def test_edit_received_order_refused(self):
        o = self.order()
        self.receive(o, 24, '1350.00')
        with self.assertRaises(ReceivingError) as ctx:
            edit_order(o, supplier=self.supplier, lines=[(self.cola, None, 1, D('1'))], notes='', user=self.user)
        self.assertEqual(ctx.exception.errors, {'__all__': ['Only an ordered purchase order can be edited.']})

    def test_receive_order_with_fewer_and_new_price(self):
        o = self.order()
        o = self.receive(o, 20, '1380.00')
        self.assertEqual(o.status, Delivery.RECEIVED)
        self.assertEqual(self.cola_now().stock, 5 + 20 * 24)
        self.assertEqual(self.cola_now().cost, D('57.5000'))
        line = o.lines.get()
        self.assertEqual((line.quantity, line.unit_cost, line.ordered_quantity, line.ordered_unit_cost),
                         (20, D('1380.00'), 24, D('1350.00')))
        self.assertEqual((o.delivered_on, o.receipt_number, o.received_by), (date(2026, 12, 1), 'R1', self.user))
        self.assertIsNotNone(o.received_at)
        self.assertEqual(self.kinds(o), ['created', 'received'])

    def test_receive_zero_line_adds_nothing(self):
        Product.all_objects.filter(pk=self.cola.pk).update(track_batches=True)
        o = self.order()
        self.receive(o, 0, '1400.00', batch_details={self.cola.pk: BatchDetails(None, '')})
        self.assertEqual((self.cola_now().stock, self.cola_now().cost), (5, D('20.0000')))
        self.assertFalse(Batch.all_objects.exists())
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.RECEIVED)

    def test_receive_more_than_ordered_refused(self):
        o = self.order()
        line = o.lines.get()
        with self.assertRaises(ReceivingError) as ctx:
            self.receive(o, 25, '1350.00')
        self.assertIn(f'line-{line.pk}-quantity', ctx.exception.errors)
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.ORDERED)
        self.assertEqual(self.cola_now().stock, 5)

    def test_receive_twice_refused(self):
        o = self.order()
        self.receive(o, 24, '1350.00')
        with self.assertRaises(ReceivingError) as ctx:
            self.receive(o, 24, '1350.00')   # stale object still says ordered
        self.assertEqual(ctx.exception.errors,
                         {'__all__': ['This purchase order was already received or cancelled.']})
        self.assertEqual(self.cola_now().stock, 5 + 24 * 24)

    def test_receive_after_base_unit_change_refused(self):
        o = self.order(unit=None, qty=10, cost='20.00')
        Product.all_objects.filter(pk=self.cola.pk).update(base_unit='half bottle')
        with self.assertRaises(ReceivingError) as ctx:
            self.receive(o, 10, '20.00')
        self.assertIn(f'line-{o.lines.get().pk}-quantity', ctx.exception.errors)
        self.assertEqual(self.cola_now().stock, 5)
        self.assertEqual(Delivery.all_objects.get(pk=o.pk).status, Delivery.ORDERED)

    def test_receive_after_real_split_uses_rescaled_line(self):
        # split_base_unit turns base-unit lines into lines in the old unit (factor x n),
        # so the open order stays correct and is received in half bottles.
        from products.split import split_base_unit
        o = self.order(unit=None, qty=10, cost='20.00')
        split_base_unit(self.cola_now(), new_base='half bottle', factor=2, user=self.user)
        stock = self.cola_now().stock
        self.receive(o, 10, '20.00')
        self.assertEqual(self.cola_now().stock, stock + 20)

    def test_batch_tracked_line_creates_batch_on_receive_only(self):
        Product.all_objects.filter(pk=self.cola.pk).update(track_batches=True)
        o = self.order(qty=2)
        self.assertFalse(Batch.all_objects.exists())
        self.receive(o, 2, '1350.00', batch_details={self.cola.pk: BatchDetails(date(2027, 1, 1), 'L1')})
        b = Batch.all_objects.get()
        self.assertEqual((b.quantity_received, b.expiry_date, b.batch_number), (48, date(2027, 1, 1), 'L1'))

    def test_cancel_needs_reason_and_only_ordered(self):
        o = self.order()
        with self.assertRaises(ReceivingError) as ctx:
            cancel_order(o, reason='  ', user=self.user)
        self.assertEqual(ctx.exception.errors, {'reason': ['Give a reason.']})
        cancel_order(o, reason='Supplier out', user=self.user)
        o.refresh_from_db()
        self.assertEqual((o.status, o.cancel_reason, o.cancelled_by), (Delivery.CANCELLED, 'Supplier out', self.user))
        self.assertEqual(PurchaseEvent.all_objects.get(order=o, kind='cancelled').note, 'Supplier out')
        with self.assertRaises(ReceivingError):
            cancel_order(o, reason='again', user=self.user)
        o2 = self.order()
        self.receive(o2, 24, '1350.00')
        with self.assertRaises(ReceivingError):
            cancel_order(o2, reason='late', user=self.user)

    def test_receive_delivery_shortcut_logs_one_event(self):
        d = receive_delivery(supplier=self.supplier, delivered_on=date(2026, 12, 1), receipt_number='X',
                             notes='', lines=[(self.cola, self.case, 2, D('540.00'))], user=self.user)
        self.assertEqual(d.status, Delivery.RECEIVED)
        self.assertEqual(self.kinds(d), ['created_received'])
        self.assertEqual(self.cola_now().stock, 5 + 48)
        self.assertEqual(DeliveryLine.all_objects.get(delivery=d).ordered_quantity, 2)
