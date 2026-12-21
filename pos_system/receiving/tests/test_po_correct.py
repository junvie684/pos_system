from datetime import date
from decimal import Decimal

from django.test import TestCase

from batches.models import Batch
from products.models import Product, ProductUnit
from receiving.discounts import AMOUNT, PERCENT, DiscountStep
from receiving.forms import BatchDetails
from receiving.models import Delivery, DeliveryLine, InvoiceDiscount, PurchaseEvent
from receiving.services import (ReceivingError, cancel_order, correct_order, create_order,
                                receive_order, void_delivery)
from receiving.tests.helpers import make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class CorrectSetup:
    """Cola (batch-tracked, Case x24, cost 20.0000, stock 5): 10 cases at 1,350.00 less 10%
    received on Dec 1, giving cost 50.6250."""
    databases = {'default', 'archive'}

    def make_cola(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        cola = make_product(self.tenant, 'Cola', stock=5)
        Product.all_objects.filter(pk=cola.pk).update(cost=D('20.0000'), base_unit='bottle', track_batches=True)
        self.cola = Product.all_objects.get(pk=cola.pk)
        self.case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.cola, name='Case',
                                                   factor=24, price=D('900.00'), for_receiving=True)

    def receive_po(self, user, cost='1350.00', day=date(2026, 12, 1), discounts=None):
        with tenant_context(self.tenant.id):
            order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 10, D(cost))],
                                 notes='', user=user)
            line = order.lines.get()
            receive_order(order, received={line.pk: (10, D(cost))}, delivered_on=day,
                          receipt_number='INV-1', notes='', user=user,
                          batch_details={self.cola.pk: BatchDetails(None, '')},
                          discounts=[DiscountStep(PERCENT, D('10'))] if discounts is None else discounts)
        return Delivery.all_objects.get(pk=order.pk)

    def cola_now(self):
        return Product.all_objects.get(pk=self.cola.pk)


class CorrectServiceTests(CorrectSetup, TestCase):
    def setUp(self):
        self.make_cola()
        self.user = make_user(self.tenant, 'boss', can_access_receiving=True, role='manager')
        ctx = tenant_context(self.tenant.id)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.po = self.receive_po(self.user)
        self.line = DeliveryLine.all_objects.get(delivery=self.po)

    def correct(self, price='1350.00', discounts=None, reason='Invoice re-checked', order=None, prices=None):
        order = order or self.po
        if prices is None:
            prices = {self.line.pk: D(price)}
        return correct_order(order, prices=prices,
                             discounts=[DiscountStep(PERCENT, D('10'))] if discounts is None else discounts,
                             reason=reason, user=self.user)

    def test_setup_cost(self):
        self.assertEqual(self.cola_now().cost, D('50.6250'))
        self.assertEqual(Batch.all_objects.get().unit_cost, D('50.6250'))

    def test_correct_price_and_discount(self):
        stock = self.cola_now().stock
        self.correct('1200.00')
        line = DeliveryLine.all_objects.get(pk=self.line.pk)
        self.assertEqual(line.unit_cost, D('1200.00'))
        self.assertEqual(line.discount_amount, D('1200.00'))
        self.assertEqual(self.cola_now().cost, D('45.0000'))
        self.assertEqual(Batch.all_objects.get().unit_cost, D('45.0000'))
        self.assertEqual(self.cola_now().stock, stock)
        event = PurchaseEvent.all_objects.get(order=self.po, kind='corrected')
        self.assertEqual(event.note, 'Invoice re-checked')
        self.assertEqual(event.data['before']['lines'], [[line.pk, '1350.00', '1350.00', '50.6250']])
        self.assertEqual(event.data['after']['lines'], [[line.pk, '1200.00', '1200.00', '45.0000']])
        self.assertEqual(event.data['before']['discounts'], [['percent', '10.00', '1350.00']])
        self.assertEqual(event.data['after']['discounts'], [['percent', '10.00', '1200.00']])
        self.assertEqual((event.data['before']['discount_total'], event.data['after']['discount_total']),
                         ('1350.00', '1200.00'))

    def test_correct_discount_only(self):
        self.correct(discounts=[])
        self.assertEqual(Delivery.all_objects.get(pk=self.po.pk).discount_total, 0)
        self.assertFalse(InvoiceDiscount.all_objects.filter(order=self.po).exists())
        self.assertEqual(self.cola_now().cost, D('56.2500'))
        self.assertEqual(Batch.all_objects.get().unit_cost, D('56.2500'))

    def test_newer_po_keeps_product_cost(self):
        newer = self.receive_po(self.user, cost='1440.00', day=date(2026, 12, 5), discounts=[])
        self.assertEqual(self.cola_now().cost, D('60.0000'))
        self.correct('1200.00')
        self.assertEqual(self.cola_now().cost, D('60.0000'))
        self.assertEqual(Batch.all_objects.get(delivery_line=self.line).unit_cost, D('45.0000'))
        self.assertEqual(Batch.all_objects.get(delivery_line=newer.lines.get()).unit_cost, D('60.0000'))

    def test_newer_po_at_the_same_cost_keeps_product_cost(self):
        # The cost matches this PO's old cost, but it was set by the newer PO.
        self.receive_po(self.user, day=date(2026, 12, 5))
        self.correct('1200.00')
        self.assertEqual(self.cola_now().cost, D('50.6250'))

    def test_hand_edited_cost_kept(self):
        Product.all_objects.filter(pk=self.cola.pk).update(cost=D('99'))
        self.correct('1200.00')
        self.assertEqual(self.cola_now().cost, D('99'))
        self.assertEqual(Batch.all_objects.get().unit_cost, D('45.0000'))

    def assert_refused(self, message, key='__all__', **kw):
        with self.assertRaises(ReceivingError) as ctx:
            self.correct(**kw)
        self.assertEqual(ctx.exception.errors[key], [message])

    def test_refusals(self):
        self.assert_refused('Give a reason.', key='reason', price='1200.00', reason='  ')
        ordered = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1.00'))],
                               notes='', user=self.user)
        self.assert_refused('Only a received purchase order can be corrected.', order=ordered,
                            prices={ordered.lines.get().pk: D('2.00')})
        self.assert_refused('This purchase order changed while you were correcting it. Open it again.',
                            prices={})
        self.assert_refused('Nothing changed.')
        self.assert_refused('The discounts are more than the total.', key='discounts', price='1200.00',
                            discounts=[DiscountStep(AMOUNT, D('99999.00'))])
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1350.00'))
        self.assertEqual(self.cola_now().cost, D('50.6250'))
        self.assertFalse(PurchaseEvent.all_objects.filter(kind='corrected').exists())

    def test_voided_po_refused(self):
        void_delivery(self.po, user=self.user, reason='typo')
        self.assert_refused('Only a received purchase order can be corrected.', price='1200.00')

    def test_cancelled_po_refused(self):
        ordered = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1.00'))],
                               notes='', user=self.user)
        cancel_order(ordered, reason='x', user=self.user)
        self.assert_refused('Only a received purchase order can be corrected.', order=ordered,
                            prices={ordered.lines.get().pk: D('2.00')})

    def test_same_value_written_differently_is_nothing_changed(self):
        self.assert_refused('Nothing changed.', discounts=[DiscountStep(PERCENT, D('10.001'))])

    def test_void_after_correction_restores_cost(self):
        self.correct('1200.00')
        void_delivery(Delivery.all_objects.get(pk=self.po.pk), user=self.user, reason='typo')
        self.assertEqual(self.cola_now().cost, D('20.0000'))

    def test_zero_received_line_is_left_alone(self):
        rice = make_product(self.tenant, 'Rice', stock=0)
        order = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 10, D('1350.00')),
                                                            (rice, None, 5, D('40.00'))],
                             notes='', user=self.user)
        cola_line, rice_line = order.lines.order_by('pk')
        receive_order(order, received={cola_line.pk: (10, D('1350.00')), rice_line.pk: (0, D('40.00'))},
                      delivered_on=date(2026, 12, 2), receipt_number='', notes='', user=self.user,
                      discounts=[DiscountStep(PERCENT, D('10'))])
        correct_order(order, prices={cola_line.pk: D('1200.00')}, discounts=[DiscountStep(PERCENT, D('10'))],
                      reason='r', user=self.user)
        rice_line.refresh_from_db()
        self.assertEqual((rice_line.unit_cost, rice_line.discount_amount), (D('40.00'), D('0.00')))
        self.assertEqual(DeliveryLine.all_objects.get(pk=cola_line.pk).discount_amount, D('1200.00'))


class CorrectViewTests(CorrectSetup, TestCase):
    def setUp(self):
        self.make_cola()
        self.stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        self.manager = make_user(self.tenant, 'boss', role='manager', can_access_receiving=True)
        self.po = self.receive_po(self.manager)
        self.line = DeliveryLine.all_objects.get(delivery=self.po)
        pos_login(self.client, self.manager)

    def login(self, user):
        self.client.post('/accounts/logout/')
        pos_login(self.client, user)

    def data(self, price='1200.00', reason='Invoice re-checked', **extra):
        data = {f'line-{self.line.pk}-unit_cost': price, 'discount-0-kind': 'percent',
                'discount-0-value': '10', 'reason': reason}
        data.update(extra)
        return data

    def test_staff_without_manager_gets_403(self):
        self.login(self.stockman)
        url = f'/receiving/{self.po.pk}/correct/'
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)
        self.assertNotEqual(resp['Location'], url)
        self.client.post(url, self.data())
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1350.00'))
        self.assertNotContains(self.client.get(f'/receiving/{self.po.pk}/'), 'Correct prices / discount')

    def test_correct_page_prefilled(self):
        resp = self.client.get(f'/receiving/{self.po.pk}/correct/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, f'name="line-{self.line.pk}-unit_cost"')
        self.assertContains(resp, 'value="1350.00"')
        self.assertContains(resp, 'value="10.00"')
        self.assertContains(resp, '<option value="percent" selected>')
        self.assertContains(resp, 'name="reason"')
        self.assertContains(resp, 'maxlength="200" required')
        self.assertContains(resp, 'PO-0001')
        self.assertContains(resp, 'INV-1')
        self.assertContains(resp, 'Past sales keep the cost they were recorded with.')
        self.assertContains(resp, 'Save correction')

    def test_correct_post(self):
        resp = self.client.post(f'/receiving/{self.po.pk}/correct/', self.data())
        self.assertRedirects(resp, f'/receiving/{self.po.pk}/', fetch_redirect_response=False)
        detail = self.client.get(f'/receiving/{self.po.pk}/')
        self.assertContains(detail, 'PO-0001 corrected.')
        self.assertContains(detail, 'Prices / discount corrected')
        self.assertContains(detail, 'Invoice re-checked')
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1200.00'))

    def test_correct_post_errors_rerender(self):
        url = f'/receiving/{self.po.pk}/correct/'
        resp = self.client.post(url, self.data(reason=''))
        self.assertContains(resp, 'Give a reason.')
        resp = self.client.post(url, self.data(price='abc'))
        self.assertContains(resp, 'Enter a cost of 0 or more, with at most 2 decimals.')
        resp = self.client.post(url, self.data(price='1350.00'))
        self.assertContains(resp, 'Nothing changed.')
        resp = self.client.post(url, self.data(**{'discount-0-kind': 'amount', 'discount-0-value': '99999'}))
        self.assertContains(resp, 'The discounts are more than the total.')
        self.assertContains(resp, 'value="99999"')
        self.assertEqual(DeliveryLine.all_objects.get(pk=self.line.pk).unit_cost, D('1350.00'))

    def test_correct_not_received_redirects(self):
        with tenant_context(self.tenant.id):
            ordered = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1.00'))],
                                   notes='', user=self.manager)
        resp = self.client.get(f'/receiving/{ordered.pk}/correct/')
        self.assertRedirects(resp, f'/receiving/{ordered.pk}/', fetch_redirect_response=False)
        self.assertContains(self.client.get(f'/receiving/{ordered.pk}/'),
                            'only a received purchase order can be corrected')

    def test_detail_shows_correct_button_for_manager_only(self):
        link = 'Correct prices / discount'
        self.assertContains(self.client.get(f'/receiving/{self.po.pk}/'), link)
        self.assertContains(self.client.get(f'/receiving/{self.po.pk}/'), f'/receiving/{self.po.pk}/correct/')
        with tenant_context(self.tenant.id):
            ordered = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1.00'))],
                                   notes='', user=self.manager)
            cancelled = create_order(supplier=self.supplier, lines=[(self.cola, self.case, 1, D('1.00'))],
                                     notes='', user=self.manager)
            cancel_order(cancelled, reason='x', user=self.manager)
        self.assertNotContains(self.client.get(f'/receiving/{ordered.pk}/'), link)
        self.assertNotContains(self.client.get(f'/receiving/{cancelled.pk}/'), link)
        self.client.post(f'/receiving/{self.po.pk}/void/', {'reason': 'typo'})
        self.assertEqual(Delivery.all_objects.get(pk=self.po.pk).status, Delivery.VOIDED)
        self.assertNotContains(self.client.get(f'/receiving/{self.po.pk}/'), link)

    def test_other_store_404(self):
        other = make_tenant('store-b')
        with tenant_context(other.id):
            theirs = create_order(supplier=make_supplier(other, 'Bolt'),
                                  lines=[(make_product(other, 'Theirs'), None, 1, D('1.00'))],
                                  notes='', user=self.manager)
        self.assertEqual(self.client.get(f'/receiving/{theirs.pk}/correct/').status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/{theirs.pk}/correct/', {'reason': 'x'}).status_code, 404)
