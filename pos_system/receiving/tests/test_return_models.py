from datetime import date
from decimal import Decimal

from django.test import TestCase

from batches.models import Batch
from receiving.models import (DeliveryLine, PurchaseEvent, ReturnLine, SupplierReturn, amount_to_pay, log_event,
                              returnable)
from receiving.tests.test_po_correct import CorrectSetup
from tenants.test_utils import make_tenant, make_user

D = Decimal


class ReturnModelTests(CorrectSetup, TestCase):
    def setUp(self):
        self.make_cola()
        self.user = make_user(self.tenant, 'boss', can_access_receiving=True, role='manager')
        self.po = self.receive_po(self.user)
        self.line = DeliveryLine.all_objects.get(delivery=self.po)

    def make_return(self, status=SupplierReturn.DEDUCTING, order=None, tenant=None, qty=None, value='0.00'):
        ret = SupplierReturn.all_objects.create(
            tenant_id=(tenant or self.tenant).id, order=order or self.po, method=SupplierReturn.DEDUCT,
            status=status, reason='damaged', created_by=self.user)
        if qty:
            ReturnLine.all_objects.create(
                tenant_id=self.tenant.id, supplier_return=ret, delivery_line=self.line, product=self.cola,
                quantity=qty, unit_cost=D('50.6250'), value=D(value))
        return ret

    def test_numbers_per_store(self):
        self.assertEqual(self.make_return().label, 'RET-0001')
        self.assertEqual(self.make_return().label, 'RET-0002')
        other = make_tenant('store-b')
        other_po = type(self.po).all_objects.create(
            tenant_id=other.id, supplier=type(self.supplier).all_objects.create(tenant_id=other.id, name='S'),
            status='received')
        self.assertEqual(self.make_return(order=other_po, tenant=other).label, 'RET-0001')

    def test_value_and_total(self):
        ret = self.make_return()
        self.assertEqual(ret.total, D('0.00'))
        for value in ('151.88', '20.00'):
            ReturnLine.all_objects.create(
                tenant_id=self.tenant.id, supplier_return=ret, delivery_line=self.line, product=self.cola,
                quantity=3, unit_cost=D('50.6250'), value=D(value))
        self.assertEqual(ret.total, D('171.88'))

    def test_returnable_ignores_cancelled(self):
        self.assertEqual(self.line.quantity * self.line.unit_factor, 240)
        self.make_return(qty=12)
        self.make_return(status=SupplierReturn.CANCELLED, qty=30)
        replaced = self.make_return(status=SupplierReturn.REPLACED, qty=5)
        ReturnLine.all_objects.filter(supplier_return=replaced).update(replaced_quantity=5)
        self.assertEqual(returnable(self.line), 223)

    def test_amount_to_pay(self):
        self.assertEqual(self.po.discount_total, D('1350.00'))
        self.make_return(SupplierReturn.DEDUCTING, qty=1, value='100.00')
        self.make_return(SupplierReturn.DEDUCTED, qty=1, value='50.00')
        self.make_return(SupplierReturn.FOR_REPLACEMENT, qty=1, value='70.00')
        self.make_return(SupplierReturn.CANCELLED, qty=1, value='999.00')
        self.assertEqual(amount_to_pay(self.po), D('12000.00'))

    def test_event_links_return(self):
        ret = self.make_return()
        log_event(self.po, 'return_created', self.user, supplier_return=ret, lines=[])
        event = PurchaseEvent.all_objects.get(order=self.po, kind='return_created')
        self.assertEqual(event.supplier_return, ret)
        self.assertEqual(event.get_kind_display(), 'Returned to supplier')

    def test_replacement_batch_source(self):
        self.assertEqual(Batch(source='replacement').get_source_display(), 'Replacement')
