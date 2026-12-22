from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.split import split_base_unit
from receiving.discounts import PERCENT, DiscountStep
from receiving.forms import BatchDetails
from receiving.models import (DeliveryLine, PurchaseEvent, Replacement, ReturnLine, amount_to_pay,
                              returnable)
from receiving.returns import mark_deducted, open_replacement_lines, record_replacement
from receiving.services import ReceivingError, correct_order
from receiving.tests.test_returns import ReturnSetup

D = Decimal
CHANGED = 'This purchase order changed while you were correcting it. Open it again.'


class ReturnCorrectionTests(ReturnSetup, TestCase):
    def correct(self, price='1296.00', **kw):
        return correct_order(self.po, prices={self.line.pk: D(price)},
                             discounts=[DiscountStep(PERCENT, D('10'))], reason='Invoice re-checked',
                             user=self.user, **kw)

    def line_of(self, ret):
        return ReturnLine.all_objects.get(supplier_return=ret)

    def latest_event(self):
        return PurchaseEvent.all_objects.filter(order=self.po).latest('pk').pk

    def test_correction_revalues_deducting_only(self):
        open_ret = self.ret(12)
        done = self.ret(24)
        mark_deducted(done, deducted_on=timezone.localdate(), reference='', user=self.user)
        self.correct()
        a, b = self.line_of(open_ret), self.line_of(done)
        self.assertEqual((a.unit_cost, a.value), (D('48.6000'), D('583.20')))
        self.assertEqual((b.unit_cost, b.value), (D('50.6250'), D('1215.00')))
        po = type(self.po).all_objects.get(pk=self.po.pk)
        self.assertEqual(amount_to_pay(po), D('11664.00') - D('583.20') - D('1215.00'))
        ev = PurchaseEvent.all_objects.get(order=self.po, kind='corrected')
        self.assertEqual([r[0] for r in ev.data['after']['returns']], [a.pk])
        self.assertEqual(ev.data['after']['returns'][0][1:], ['48.6000', '583.20'])
        self.assertEqual(ev.data['before']['returns'][0][1:], ['50.6250', '607.50'])

    def test_correction_revalues_for_replacement(self):
        ret = self.ret(12, method='replacement')
        self.correct()
        rl = self.line_of(ret)
        self.assertEqual((rl.unit_cost, rl.value), (D('48.6000'), D('583.20')))
        record_replacement(ret, entries={rl.pk: (12, BatchDetails(date(2027, 6, 30), 'R1'))},
                           received_on=timezone.localdate(), user=self.user)
        self.assertEqual(Replacement.all_objects.get(return_line=rl).batch.unit_cost, D('48.6000'))

    def test_stale_page_rejected(self):
        old = self.latest_event()
        self.ret(12)
        with self.assertRaises(ReceivingError) as cm:
            self.correct(seen_event=old)
        self.assertEqual(cm.exception.errors['__all__'], [CHANGED])
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1350.00'))
        self.assertFalse(PurchaseEvent.all_objects.filter(kind='corrected').exists())
        self.correct(seen_event=self.latest_event())
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1296.00'))


class SplitReturnTests(ReturnSetup, TestCase):
    def test_split_rescales_returns(self):
        ret = self.ret(6, method='replacement', order=self.soap_po, line=self.soap_line)
        rl = ReturnLine.all_objects.get(supplier_return=ret)
        record_replacement(ret, entries={rl.pk: (2, None)}, received_on=timezone.localdate(), user=self.user)
        split_base_unit(self.soap_now(), new_base='half', factor=2, user=self.user)
        rl.refresh_from_db()
        self.assertEqual((rl.quantity, rl.replaced_quantity), (12, 4))
        self.assertEqual((rl.unit_cost, rl.value), (D('6.2500'), D('75.00')))
        self.assertEqual(returnable(DeliveryLine.all_objects.get(pk=self.soap_line.pk)), 28)
        self.assertEqual(Replacement.all_objects.get(return_line=rl).quantity, 4)
        self.assertEqual(rl.remaining, 8)
        owed = list(open_replacement_lines(self.supplier))
        self.assertEqual([l.pk for l in owed], [rl.pk])
        self.assertEqual(owed[0].remaining, 8)
