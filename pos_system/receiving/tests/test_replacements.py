from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from products.models import Product
from receiving.forms import BatchDetails
from receiving.models import Delivery, DeliveryLine, PurchaseEvent, Replacement, ReturnLine, SupplierReturn
from receiving.restock import restock_groups
from receiving.returns import cancel_return, open_replacement_lines, record_replacement
from receiving.services import ReceivingError, create_order, receive_order, void_delivery
from receiving.tests.helpers import make_supplier
from receiving.tests.test_returns import ReturnSetup
from tenants.test_utils import make_tenant

D = Decimal


class ReplacementTests(ReturnSetup, TestCase):
    def owed(self, qty=12):
        ret = self.ret(qty, method='replacement')
        return ret, ReturnLine.all_objects.get(supplier_return=ret)

    def next_po(self, supplier=None, replacements=None, day=date(2026, 12, 5)):
        supplier = supplier or self.supplier
        order = create_order(supplier=supplier, lines=[(self.soap, None, 4, D('10.00'))], notes='',
                             user=self.user)
        line = order.lines.get()
        receive_order(order, received={line.pk: (4, D('10.00'))}, delivered_on=day, receipt_number='X',
                      notes='', user=self.user, batch_details={}, discounts=[],
                      replacements=replacements)
        return Delivery.all_objects.get(pk=order.pk)

    def test_record_on_its_own_partial_then_full(self):
        ret, rl = self.owed()
        before = self.cola_now().stock
        cost = self.cola_now().cost
        today = timezone.localdate()
        record_replacement(ret, entries={rl.pk: (5, BatchDetails(date(2027, 6, 30), 'R1'))},
                           received_on=today, user=self.user)
        self.assertEqual(self.cola_now().stock, before + 5)
        rep = Replacement.all_objects.get(return_line=rl)
        self.assertEqual(rep.batch.source, 'replacement')
        self.assertEqual(rep.batch.quantity_received, 5)
        self.assertEqual(rep.batch.unit_cost, D('50.6250'))
        self.assertIsNone(rep.batch.delivery_line)
        self.assertEqual(rep.batch.batch_number, 'R1')
        ret.refresh_from_db()
        rl.refresh_from_db()
        self.assertEqual(ret.status, 'for_replacement')
        self.assertEqual(rl.replaced_quantity, 5)
        ev = PurchaseEvent.all_objects.get(kind='return_replaced')
        self.assertIs(ev.data['full'], False)
        record_replacement(ret, entries={rl.pk: (7, BatchDetails(None, ''))}, received_on=today,
                           user=self.user)
        ret.refresh_from_db()
        self.assertEqual(ret.status, 'replaced')
        self.assertIs(PurchaseEvent.all_objects.filter(kind='return_replaced').latest('pk').data['full'], True)
        self.assertEqual(self.cola_now().cost, cost)

    def test_plain_product_replacement_no_batch(self):
        ret, rl = self.owed()
        ret2 = self.ret(5, method='replacement', order=self.soap_po, line=self.soap_line)
        rl2 = ReturnLine.all_objects.get(supplier_return=ret2)
        stock = self.soap_now().stock
        record_replacement(ret2, entries={rl2.pk: (5, None)}, received_on=timezone.localdate(), user=self.user)
        self.assertIsNone(Replacement.all_objects.get(return_line=rl2).batch)
        self.assertEqual(self.soap_now().stock, stock + 5)

    def test_over_owed(self):
        ret, rl = self.owed()
        stock = self.cola_now().stock
        with self.assertRaises(ReceivingError) as cm:
            record_replacement(ret, entries={rl.pk: (13, None)}, received_on=timezone.localdate(),
                               user=self.user)
        self.assertIn(f'owed-{rl.pk}-quantity', cm.exception.errors)
        self.assertEqual(self.cola_now().stock, stock)
        self.assertFalse(Replacement.all_objects.exists())

    def test_not_waiting(self):
        ret = self.ret(5)
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        with self.assertRaises(ReceivingError) as cm:
            record_replacement(ret, entries={rl.pk: (1, None)}, received_on=timezone.localdate(),
                               user=self.user)
        self.assertEqual(cm.exception.errors['__all__'], ['This return is not waiting for a replacement.'])

    def test_nothing_entered_and_future_date(self):
        ret, rl = self.owed()
        with self.assertRaises(ReceivingError) as cm:
            record_replacement(ret, entries={rl.pk: (0, None)}, received_on=timezone.localdate(),
                               user=self.user)
        self.assertEqual(cm.exception.errors['__all__'], ['Enter how many came.'])
        with self.assertRaises(ReceivingError) as cm:
            record_replacement(ret, entries={rl.pk: (1, None)},
                               received_on=timezone.localdate() + timedelta(days=1), user=self.user)
        self.assertEqual(cm.exception.errors['received_on'], ["The date can't be in the future."])

    def test_with_next_po(self):
        ret, rl = self.owed()
        po2 = self.next_po(replacements={rl.pk: (12, BatchDetails(None, ''))})
        ret.refresh_from_db()
        self.assertEqual(ret.status, 'replaced')
        rep = Replacement.all_objects.get(return_line=rl)
        self.assertEqual(rep.came_with, po2)
        self.assertEqual(rep.batch.received_on, po2.delivered_on)
        ev = PurchaseEvent.all_objects.get(order=po2, kind='received')
        self.assertEqual(ev.data['replacements'], [[rl.pk, 12]])
        self.assertEqual(DeliveryLine.all_objects.get(delivery=po2).quantity, 4)
        self.assertEqual(po2.discount_total, D('0.00'))

    def test_next_po_has_the_owed_product_too(self):
        ret = self.ret(5, method='replacement', order=self.soap_po, line=self.soap_line)
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        stock = self.soap_now().stock
        self.next_po(replacements={rl.pk: (5, None)})
        self.assertEqual(self.soap_now().stock, stock + 9)
        self.assertEqual(self.soap_now().cost, D('10.00'))
        ret.refresh_from_db()
        self.assertEqual(ret.status, 'replaced')

    def test_cancel_after_partial_replacement_keeps_replacement_batch(self):
        original = self.cola_now().stock
        ret, rl = self.owed(12)
        record_replacement(ret, entries={rl.pk: (5, BatchDetails(date(2027, 6, 30), 'R1'))},
                           received_on=timezone.localdate(), user=self.user)
        rep_batch = Replacement.all_objects.get(return_line=rl).batch
        cancel_return(ret, reason='Supplier refused', user=self.user)
        rep_batch = Batch.all_objects.get(pk=rep_batch.pk)
        self.assertEqual(rep_batch.quantity_remaining, 5)
        self.assertEqual(self.cola_now().stock, original - 12 + 5 + 7)
        # The PO's batch (240) gave 12 and got the 7 never replaced back; the 5 replaced stay
        # in their own batch, so the two together hold the original 240.
        self.assertEqual(self.batch().quantity_remaining, 240 - 12 + 7)
        self.assertEqual(self.batch().quantity_remaining + rep_batch.quantity_remaining, 240)
        rl.refresh_from_db()
        self.assertEqual(rl.replaced_quantity, 5)

    def test_with_next_po_other_supplier_rejected(self):
        ret, rl = self.owed()
        other = make_supplier(self.tenant, name='Other')
        with self.assertRaises(ReceivingError) as cm:
            self.next_po(supplier=other, replacements={rl.pk: (12, None)})
        self.assertEqual(cm.exception.errors['__all__'],
                         ['A replacement on this page was already recorded or cancelled. Open the page again.'])
        self.assertFalse(Replacement.all_objects.exists())
        self.assertEqual(Delivery.all_objects.filter(status='received').count(), 2)

    def test_void_later_po_keeps_replacement(self):
        ret, rl = self.owed()
        po2 = self.next_po(replacements={rl.pk: (12, BatchDetails(None, ''))})
        stock = self.cola_now().stock
        void_delivery(po2, user=self.user, reason='mistake')
        self.assertEqual(self.cola_now().stock, stock)
        self.assertTrue(Replacement.all_objects.get(return_line=rl).batch)
        ret.refresh_from_db()
        self.assertEqual(ret.status, 'replaced')

    def test_open_replacement_lines(self):
        ret, rl = self.owed()
        self.ret(3)  # deduct
        cancelled = self.ret(4, method='replacement')
        from receiving.returns import cancel_return
        cancel_return(cancelled, reason='x', user=self.user)
        self.assertEqual([l.pk for l in open_replacement_lines(self.supplier)], [rl.pk])
        self.assertEqual(list(open_replacement_lines(make_supplier(self.tenant, name='Other'))), [])

    def test_restock_on_order_counts_owed(self):
        Product.all_objects.filter(pk=self.cola.pk).update(reorder_level=500)
        self.owed(12)
        row = [r for g in restock_groups() for r in g['rows'] if r['product'].pk == self.cola.pk][0]
        self.assertEqual(row['on_order'], 12)
        self.assertEqual(row['suggested'], 2 * 500 - row['stock'] - 12)
