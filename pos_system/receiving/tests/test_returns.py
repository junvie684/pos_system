from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from products.models import Product
from receiving.models import (Delivery, DeliveryLine, PurchaseEvent, ReturnLine, SupplierReturn,
                              returnable)
from receiving.returns import cancel_return, create_return, mark_deducted
from receiving.services import ReceivingError, create_order, receive_order, void_delivery
from receiving.tests.helpers import make_supplier
from receiving.tests.test_po_correct import CorrectSetup
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_user

D = Decimal


class ReturnSetup(CorrectSetup):
    def setUp(self):
        self.make_cola()
        self.user = make_user(self.tenant, 'boss', can_access_receiving=True, role='manager')
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.po = self.receive_po(self.user)
        self.line = DeliveryLine.all_objects.get(delivery=self.po)
        soap = make_product(self.tenant, 'Soap', stock=0)
        self.soap = Product.all_objects.get(pk=soap.pk)
        order = create_order(supplier=self.supplier, lines=[(self.soap, None, 20, D('12.50'))],
                             notes='', user=self.user)
        sline = order.lines.get()
        receive_order(order, received={sline.pk: (20, D('12.50'))}, delivered_on=date(2026, 12, 2),
                      receipt_number='INV-2', notes='', user=self.user, batch_details={}, discounts=[])
        self.soap_po = Delivery.all_objects.get(pk=order.pk)
        self.soap_line = DeliveryLine.all_objects.get(delivery=self.soap_po)

    def ret(self, qty=12, method='deduct', reason='damaged', note='', order=None, line=None):
        order = order or self.po
        line = line or self.line
        return create_return(order, method=method, reason=reason, note=note,
                             quantities={line.pk: qty}, user=self.user)

    def batch(self):
        return Batch.all_objects.get(delivery_line=self.line)

    def soap_now(self):
        return Product.all_objects.get(pk=self.soap.pk)


class CreateReturnTests(ReturnSetup, TestCase):
    def test_deduct_return_takes_stock_and_batch(self):
        ret = self.ret()
        self.assertEqual(ret.status, 'deducting')
        self.assertEqual(ret.label, 'RET-0001')
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        self.assertEqual(rl.unit_cost, D('50.6250'))
        self.assertEqual(rl.value, D('607.50'))
        self.assertEqual(self.cola_now().stock, 233)
        self.assertEqual(self.batch().quantity_remaining, 228)
        self.assertEqual(rl.batch, self.batch())
        ev = PurchaseEvent.all_objects.get(order=self.po, kind='return_created')
        self.assertEqual(ev.supplier_return, ret)
        self.assertTrue(ev.note.startswith('RET-0001 · Damaged'))

    def test_replacement_return_status(self):
        ret = self.ret(method='replacement')
        self.assertEqual(ret.status, 'for_replacement')
        self.assertEqual(self.cola_now().stock, 233)

    def test_plain_product_return(self):
        ret = self.ret(5, order=self.soap_po, line=self.soap_line)
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        self.assertEqual(self.soap_now().stock, 15)
        self.assertIsNone(rl.batch)
        self.assertEqual(rl.value, D('62.50'))

    def test_over_returnable_blocked(self):
        self.ret(230)
        stock = self.cola_now().stock
        with self.assertRaises(ReceivingError) as cm:
            self.ret(11)
        errors = cm.exception.errors
        self.assertIn(f'line-{self.line.pk}-quantity', errors)
        self.assertIn('Only 10 bottle', errors[f'line-{self.line.pk}-quantity'][0])
        self.assertEqual(self.cola_now().stock, stock)

    def test_batch_short_blocked(self):
        Batch.all_objects.filter(delivery_line=self.line).update(quantity_remaining=4)
        stock = self.cola_now().stock
        with self.assertRaises(ReceivingError) as cm:
            self.ret(5)
        self.assertIn("only 4 left in this purchase order's batch",
                      cm.exception.errors[f'line-{self.line.pk}-quantity'][0])
        self.assertEqual(self.batch().quantity_remaining, 4)
        self.assertEqual(self.cola_now().stock, stock)
        self.assertFalse(SupplierReturn.all_objects.exists())

    def test_batch_gone_blocked(self):
        Batch.all_objects.filter(delivery_line=self.line).delete()
        with self.assertRaises(ReceivingError) as cm:
            self.ret(5)
        self.assertEqual(cm.exception.errors[f'line-{self.line.pk}-quantity'][0],
                         "Cola: this purchase order's items aren't in a batch, so they can't be returned from here.")

    def test_stock_short_blocked(self):
        Product.all_objects.filter(pk=self.soap.pk).update(stock=3)
        with self.assertRaises(ReceivingError) as cm:
            self.ret(5, order=self.soap_po, line=self.soap_line)
        self.assertIn('only 3 in stock', cm.exception.errors[f'line-{self.soap_line.pk}-quantity'][0])

    def test_nothing_entered(self):
        with self.assertRaises(ReceivingError) as cm:
            self.ret(0)
        self.assertEqual(cm.exception.errors['__all__'], ['Enter a quantity to return.'])

    def test_other_needs_note(self):
        with self.assertRaises(ReceivingError) as cm:
            self.ret(reason='other', note='  ')
        self.assertIn('note', cm.exception.errors)

    def test_not_received(self):
        order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1350.00'))],
                             notes='', user=self.user)
        with self.assertRaises(ReceivingError) as cm:
            create_return(order, method='deduct', reason='damaged', note='',
                          quantities={self.line.pk: 1}, user=self.user)
        self.assertEqual(cm.exception.errors['__all__'], ['Only a received purchase order can have returns.'])


class MarkAndCancelTests(ReturnSetup, TestCase):
    def test_mark_deducted(self):
        ret = self.ret()
        ret = mark_deducted(ret, deducted_on=timezone.localdate(), reference='CM-881', user=self.user)
        self.assertEqual(ret.status, 'deducted')
        ret = SupplierReturn.all_objects.get(pk=ret.pk)
        self.assertEqual(ret.deducted_on, timezone.localdate())
        self.assertEqual(ret.deduct_reference, 'CM-881')
        self.assertEqual(ret.deducted_by, self.user)
        ev = PurchaseEvent.all_objects.get(kind='return_deducted')
        self.assertEqual(ev.data['reference'], 'CM-881')
        with self.assertRaises(ReceivingError):
            mark_deducted(ret, deducted_on=timezone.localdate(), reference='', user=self.user)

    def test_mark_deducted_validation(self):
        ret = self.ret()
        with self.assertRaises(ReceivingError) as cm:
            mark_deducted(ret, deducted_on=timezone.localdate() + timedelta(days=1), reference='', user=self.user)
        self.assertIn('deducted_on', cm.exception.errors)
        with self.assertRaises(ReceivingError) as cm:
            mark_deducted(ret, deducted_on=timezone.localdate(), reference='x' * 61, user=self.user)
        self.assertIn('reference', cm.exception.errors)

    def test_cancel_puts_units_back(self):
        ret = self.ret()
        cancel_return(ret, reason='Changed mind', user=self.user)
        self.assertEqual(self.cola_now().stock, 245)
        self.assertEqual(self.batch().quantity_remaining, 240)
        self.assertEqual(SupplierReturn.all_objects.get(pk=ret.pk).status, 'cancelled')
        self.assertEqual(returnable(self.line), 240)
        self.assertTrue(PurchaseEvent.all_objects.filter(kind='return_cancelled').exists())

    def test_cancel_partly_replaced(self):
        ret = self.ret(method='replacement')
        ReturnLine.all_objects.filter(supplier_return=ret).update(replaced_quantity=5)
        Product.all_objects.filter(pk=self.cola.pk).update(stock=self.cola_now().stock + 5)
        cancel_return(ret, reason='Supplier refused', user=self.user)
        self.assertEqual(self.cola_now().stock, 233 + 5 + 7)
        self.assertEqual(self.batch().quantity_remaining, 228 + 7)

    def test_cannot_cancel_deducted(self):
        ret = self.ret()
        with self.assertRaises(ReceivingError) as cm:
            cancel_return(ret, reason='', user=self.user)
        self.assertIn('reason', cm.exception.errors)
        mark_deducted(ret, deducted_on=timezone.localdate(), reference='', user=self.user)
        with self.assertRaises(ReceivingError):
            cancel_return(ret, reason='oops', user=self.user)

    def test_void_blocked_by_open_return(self):
        ret = self.ret()
        with self.assertRaises(ReceivingError) as cm:
            void_delivery(self.po, user=self.user, reason='typo')
        self.assertEqual(cm.exception.errors['__all__'],
                         ["Can't void: this purchase order has returns. Cancel them first."])
        cancel_return(ret, reason='undo', user=self.user)
        void_delivery(self.po, user=self.user, reason='typo')
        self.assertIsNotNone(Delivery.all_objects.get(pk=self.po.pk).voided_at)


class DeleteStoreWithReturnsTests(TestCase):
    databases = {'default', 'archive'}

    def test_delete_store_removes_returns(self):
        from receiving.models import Replacement
        from receiving.returns import record_replacement
        from tenants.models import Tenant
        from tenants.test_utils import PASSWORD, make_platform_admin, make_tenant
        tenant = make_tenant('store-a')
        user = make_user(tenant, 'boss', can_access_receiving=True, role='manager')
        supplier = make_supplier(tenant)
        soap = Product.all_objects.get(pk=make_product(tenant, 'Soap', stock=0).pk)
        self.assertFalse(soap.track_batches)
        with tenant_context(tenant.id):
            order = create_order(supplier=supplier, lines=[(soap, None, 20, D('12.50'))], notes='', user=user)
            line = order.lines.get()
            receive_order(order, received={line.pk: (20, D('12.50'))}, delivered_on=date(2026, 12, 2),
                          receipt_number='INV-2', notes='', user=user, batch_details={}, discounts=[])
            create_return(order, method='deduct', reason='damaged', note='', quantities={line.pk: 3}, user=user)
            ret = create_return(order, method='replacement', reason='damaged', note='',
                                quantities={line.pk: 4}, user=user)
            rl = ReturnLine.all_objects.get(supplier_return=ret)
            record_replacement(ret, entries={rl.pk: (2, None)}, received_on=timezone.localdate(), user=user)
        self.assertEqual(Replacement.all_objects.count(), 1)
        make_platform_admin()
        self.client.post('/platform/login/', {'username': 'platform', 'password': PASSWORD})
        self.client.post(f'/platform/store/{tenant.id}/delete/')
        self.assertFalse(Tenant.objects.filter(pk=tenant.pk).exists())
        self.assertFalse(SupplierReturn.all_objects.exists())
        self.assertFalse(ReturnLine.all_objects.exists())
        self.assertFalse(Replacement.all_objects.exists())
        self.assertFalse(Delivery.all_objects.exists())
