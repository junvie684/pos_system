from datetime import date
from decimal import Decimal

from django.test import TestCase

from products.models import Product
from receiving.models import Delivery, DeliveryLine, PurchaseEvent, Replacement, ReturnLine, SupplierReturn
from receiving.returns import cancel_return
from receiving.services import create_order
from receiving.tests.helpers import make_supplier
from receiving.tests.test_return_views import ReturnViewSetup
from tenants.middleware import tenant_context
from tenants.test_utils import make_product

D = Decimal


class PoPageReturnTests(ReturnViewSetup, TestCase):
    def test_po_page_shows_returns_and_amount_to_pay(self):
        ret = self.ret()
        resp = self.client.get(f'/receiving/{self.po.pk}/')
        self.assertContains(resp, 'Amount to pay')
        self.assertContains(resp, '₱11,542.50')
        self.assertContains(resp, 'RET-0001')
        self.assertContains(resp, 'Deducting')
        self.assertContains(resp, 'Returned to supplier')
        self.assertContains(resp, f'/receiving/returns/{ret.pk}/')
        self.assertContains(resp, f'/receiving/{self.po.pk}/return/')

    def test_no_amount_to_pay_for_replacement_only(self):
        self.ret(method='replacement')
        resp = self.client.get(f'/receiving/{self.po.pk}/')
        self.assertNotContains(resp, 'Amount to pay')
        self.assertContains(resp, 'RET-0001')

    def test_no_amount_to_pay_when_deduct_return_cancelled(self):
        ret = self.ret()
        cancel_return(ret, reason='x', user=self.user)
        self.assertNotContains(self.client.get(f'/receiving/{self.po.pk}/'), 'Amount to pay')

    def test_negative_amount_to_pay_sign_before_peso(self):
        ret = self.ret()
        # Force the deducted value past the PO total (11,542.50 left to pay) by a centavo.
        ReturnLine.all_objects.filter(supplier_return=ret).update(value=D('607.50') + D('11542.51'))
        for url in (f'/receiving/{self.po.pk}/', f'/receiving/returns/{ret.pk}/'):
            resp = self.client.get(url)
            self.assertContains(resp, '−₱0.01')
            self.assertNotContains(resp, '₱-0.01')

    def test_return_button_hidden_when_nothing_returnable(self):
        self.ret(qty=240)
        resp = self.client.get(f'/receiving/{self.po.pk}/')
        self.assertNotContains(resp, f'/receiving/{self.po.pk}/return/')

    def test_return_button_hidden_for_ordered_po(self):
        order = create_order(supplier=self.supplier, lines=[(self.soap, None, 5, D('1.00'))], notes='',
                             user=self.user)
        self.assertNotContains(self.client.get(f'/receiving/{order.pk}/'), f'/receiving/{order.pk}/return/')

    def test_po_page_query_count_constant(self):
        self.ret(qty=1)
        with self.assertNumQueries(self._count()):
            self.client.get(f'/receiving/{self.po.pk}/')
        self.ret(qty=2)
        self.ret(qty=3, method='replacement')
        with self.assertNumQueries(self._count()):
            self.client.get(f'/receiving/{self.po.pk}/')

    def _count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        if not hasattr(self, '_n'):
            with CaptureQueriesContext(connection) as c:
                self.client.get(f'/receiving/{self.po.pk}/')
            self._n = len(c)
        return self._n


class ReceiveOwedTests(ReturnViewSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.owed = self.ret(method='replacement')
        self.owed_line = ReturnLine.all_objects.get(supplier_return=self.owed)
        self.key = f'owed-{self.owed_line.pk}-quantity'
        self.po2 = create_order(supplier=self.supplier, lines=[(self.soap, None, 5, D('10.00'))], notes='',
                                user=self.user)
        self.po2_line = DeliveryLine.all_objects.get(delivery=self.po2)

    def post(self, **extra):
        data = {'delivered_on': date(2026, 12, 5).isoformat(), 'receipt_number': 'INV-9', 'notes': '',
                f'line-{self.po2_line.pk}-quantity': '5', f'line-{self.po2_line.pk}-unit_cost': '10.00'}
        data.update(extra)
        return self.client.post(f'/receiving/{self.po2.pk}/receive/', data)

    def test_receive_page_lists_owed(self):
        resp = self.client.get(f'/receiving/{self.po2.pk}/receive/')
        self.assertContains(resp, 'Replacements owed')
        self.assertContains(resp, self.key)

    def test_other_supplier_sees_nothing_owed(self):
        other = make_supplier(self.tenant, name='Other Co')
        with tenant_context(self.tenant.id):
            order = create_order(supplier=other, lines=[(self.soap, None, 5, D('10.00'))], notes='',
                                 user=self.user)
        resp = self.client.get(f'/receiving/{order.pk}/receive/')
        self.assertNotContains(resp, 'Replacements owed')
        self.assertNotContains(resp, self.key)

    def test_receive_with_owed_post(self):
        resp = self.post(**{self.key: '12', f'owed-{self.owed_line.pk}-expiry': '2027-06-01',
                            f'owed-{self.owed_line.pk}-batch_number': 'R1'})
        self.assertRedirects(resp, f'/receiving/{self.po2.pk}/')
        self.assertEqual(SupplierReturn.all_objects.get(pk=self.owed.pk).status, 'replaced')
        self.assertEqual(Replacement.all_objects.get().came_with_id, self.po2.pk)

    def test_receive_owed_over_error_keeps_input(self):
        resp = self.post(**{self.key: '13'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Only 12 still owed.')
        self.assertContains(resp, 'value="13"')
        self.assertEqual(Delivery.all_objects.get(pk=self.po2.pk).status, 'ordered')

    def test_receive_owed_not_a_number_error(self):
        resp = self.post(**{self.key: 'abc'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'value="abc"')
        self.assertEqual(Delivery.all_objects.get(pk=self.po2.pk).status, 'ordered')

    def test_zero_for_cancelled_return_still_receives(self):
        other = self.ret(method='replacement', qty=5)
        other_line = ReturnLine.all_objects.get(supplier_return=other)
        cancel_return(other, reason='gone', user=self.user)
        resp = self.post(**{self.key: '12', f'owed-{other_line.pk}-quantity': '0'})
        self.assertRedirects(resp, f'/receiving/{self.po2.pk}/')
        self.assertEqual(Delivery.all_objects.get(pk=self.po2.pk).status, 'received')
        self.assertEqual(SupplierReturn.all_objects.get(pk=self.owed.pk).status, 'replaced')

    def test_all_zero_with_cancelled_return_still_receives(self):
        cancel_return(self.owed, reason='gone', user=self.user)
        resp = self.post(**{self.key: '0'})
        self.assertRedirects(resp, f'/receiving/{self.po2.pk}/')


class CorrectionStaleTests(ReturnViewSetup, TestCase):
    def test_correction_page_stale(self):
        self.login(self.user)
        resp = self.client.get(f'/receiving/{self.po.pk}/correct/')
        seen = resp.context['seen_event']
        self.assertTrue(seen)
        self.assertContains(resp, 'name="seen_event"')
        self.ret(qty=1)
        resp = self.client.post(f'/receiving/{self.po.pk}/correct/', {
            f'line-{self.line.pk}-unit_cost': '1400.00', 'reason': 'recheck', 'seen_event': str(seen)})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'changed')
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1350.00'))

    def test_correction_blank_seen_event_still_works(self):
        self.login(self.user)
        resp = self.client.post(f'/receiving/{self.po.pk}/correct/', {
            f'line-{self.line.pk}-unit_cost': '1400.00', 'reason': 'recheck', 'seen_event': ''})
        self.assertEqual(resp.status_code, 302)
