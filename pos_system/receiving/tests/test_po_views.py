from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from products.models import Product
from receiving.models import Delivery, DeliveryLine, PurchaseEvent
from receiving.services import create_order
from receiving.tests.helpers import make_delivery, make_supplier
from receiving.tests.test_new_delivery import AJAX, delivery_post
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal
MANILA = ZoneInfo('Asia/Manila')


class POViewTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.supplier = make_supplier(self.tenant)
        self.supplier.payment_term = 'PDC 30 days'
        self.supplier.save()
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        self.rice = make_product(self.tenant, 'Rice', stock=5)
        self.stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        self.manager = make_user(self.tenant, 'boss', role='manager')
        pos_login(self.client, self.stockman)

    def order(self, lines=None, supplier=None, tenant=None):
        tenant = tenant or self.tenant
        lines = lines or [(self.soap, None, 24, D('12.00'))]
        with tenant_context(tenant.id):
            return create_order(supplier=supplier or self.supplier, lines=lines, notes='',
                                user=self.stockman)

    @staticmethod
    def lines(order):
        return DeliveryLine.all_objects.filter(delivery=order).order_by('pk')

    def login(self, user):
        self.client.post('/accounts/logout/')
        pos_login(self.client, user)

    # ── List ──
    def test_list_columns_and_status(self):
        order = self.order([(self.soap, None, 24, D('12.00')), (self.rice, None, 6, D('40.50'))])
        Delivery.all_objects.filter(pk=order.pk).update(
            ordered_at=datetime(2026, 12, 17, 14, 35, tzinfo=MANILA))
        make_delivery(self.tenant, self.supplier, [(self.rice, 3, '40.00')])
        resp = self.client.get('/receiving/')
        for header in ('Date / time', 'Supplier', 'PO #', 'Total units', 'Total cost', 'Status'):
            self.assertContains(resp, f'>{header}</th>')
        self.assertContains(resp, 'PO-0001')
        self.assertContains(resp, 'PO-0002')
        self.assertContains(resp, 'Dec 17, 2026 · 2:35 PM')
        self.assertContains(resp, '>30<')               # 24 + 6 ordered units
        self.assertContains(resp, '₱531.00')           # 24 × 12 + 6 × 40.50
        self.assertContains(resp, '₱120.00')           # the received one: 3 × 40
        self.assertContains(resp, 'badge-amber">Ordered<')
        self.assertContains(resp, 'badge-green">Received<')
        self.assertContains(resp, 'New purchase order')

    def test_status_filter(self):
        ordered = self.order()
        received = make_delivery(self.tenant, self.supplier, [(self.rice, 3, '40.00')])
        resp = self.client.get('/receiving/?status=ordered')
        self.assertEqual([d.pk for d in resp.context['deliveries']], [ordered.pk])
        resp = self.client.get('/receiving/?status=received')
        self.assertEqual([d.pk for d in resp.context['deliveries']], [received.pk])
        resp = self.client.get('/receiving/?status=bogus')
        self.assertEqual(len(resp.context['deliveries']), 2)
        self.assertContains(self.client.get('/receiving/'), 'name="status"')

    # ── New ──
    def test_new_po_saves_as_ordered(self):
        data = delivery_post(self.supplier, [(self.soap, 24, '12.00')], receipt_number='')
        data.update(action='order', delivered_on='')
        resp = self.client.post('/receiving/new/', data, **AJAX).json()
        self.assertTrue(resp['success'], resp)
        order = Delivery.all_objects.get()
        self.assertEqual(resp['redirect'], f'/receiving/{order.pk}/')
        self.assertEqual(order.status, Delivery.ORDERED)
        self.assertIsNone(order.delivered_on)
        line = self.lines(order).get()
        self.assertEqual((line.ordered_quantity, line.ordered_unit_cost, line.quantity), (24, D('12.00'), 0))
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 10)

    def test_new_po_defaults_to_order(self):
        data = delivery_post(self.supplier, [(self.soap, 2, '12.00')])
        del data['action']
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])
        self.assertEqual(Delivery.all_objects.get().status, Delivery.ORDERED)

    def test_new_po_ignores_bad_date_and_batch_fields_when_ordering(self):
        data = delivery_post(self.supplier, [(self.soap, 2, '12.00')],
                             delivered_on=timezone.localdate() + timedelta(days=3))
        data.update({'action': 'order', 'receipt_number': 'x' * 100, 'lines-0-expiry': 'junk'})
        self.assertTrue(self.client.post('/receiving/new/', data, **AJAX).json()['success'])
        order = Delivery.all_objects.get()
        self.assertEqual((order.status, order.receipt_number, order.delivered_on), (Delivery.ORDERED, '', None))

    def test_new_po_receive_now_shortcut(self):
        data = delivery_post(self.supplier, [(self.soap, 24, '12.00')])
        data.update(action='receive', delivered_on='')
        errors = self.client.post('/receiving/new/', data, **AJAX).json()['errors']
        self.assertIn('delivered_on', errors)
        self.assertFalse(Delivery.all_objects.exists())

        data['delivered_on'] = timezone.localdate().isoformat()
        resp = self.client.post('/receiving/new/', data, **AJAX).json()
        self.assertTrue(resp['success'])
        order = Delivery.all_objects.get()
        self.assertEqual((order.status, order.receipt_number), (Delivery.RECEIVED, 'DR-1001'))
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 34)

    def test_new_po_rejects_unknown_action(self):
        data = delivery_post(self.supplier, [(self.soap, 2, '12.00')])
        data['action'] = 'explode'
        resp = self.client.post('/receiving/new/', data, **AJAX).json()
        self.assertFalse(resp['success'])
        self.assertFalse(Delivery.all_objects.exists())

    def test_modal_offers_order_and_receive(self):
        resp = self.client.get('/receiving/')
        self.assertContains(resp, 'New purchase order')
        self.assertContains(resp, 'Save as ordered')
        self.assertContains(resp, 'Receive now')

    # ── Receive ──
    def test_receive_page_shows_payment_term(self):
        order = self.order()
        resp = self.client.get(f'/receiving/{order.pk}/receive/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'PDC 30 days')
        self.assertContains(resp, 'PO-0001')
        self.assertContains(resp, f'name="line-{self.lines(order).get().pk}-quantity"')
        self.assertContains(resp, 'Confirm received')

    def test_receive_page_without_payment_term(self):
        self.supplier.payment_term = ''
        self.supplier.save()
        order = self.order()
        self.assertContains(self.client.get(f'/receiving/{order.pk}/receive/'), 'Not set')

    def receive_post(self, order, qty, cost, **extra):
        line = self.lines(order).get()
        data = {'delivered_on': timezone.localdate().isoformat(), 'receipt_number': 'INV-77', 'notes': '',
                f'line-{line.pk}-quantity': str(qty), f'line-{line.pk}-unit_cost': str(cost)}
        data.update(extra)
        return self.client.post(f'/receiving/{order.pk}/receive/', data)

    def test_receive_post_with_differences(self):
        order = self.order()
        resp = self.receive_post(order, 20, '12.50')
        self.assertRedirects(resp, f'/receiving/{order.pk}/')
        order.refresh_from_db()
        self.assertEqual((order.status, order.receipt_number), (Delivery.RECEIVED, 'INV-77'))
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 30)
        detail = self.client.get(f'/receiving/{order.pk}/')
        self.assertContains(detail, 'Ordered')
        self.assertContains(detail, '>24<')
        self.assertContains(detail, '>20<')
        self.assertContains(detail, '₱12.00')
        self.assertContains(detail, '₱12.50')
        self.assertContains(detail, 'PDC 30 days')
        self.assertContains(detail, 'INV-77')

    def test_receive_rejects_bad_input(self):
        order = self.order()
        line = self.lines(order).get()
        cases = [
            dict(qty='abc', cost='12.00', key=f'line-{line.pk}-quantity'),
            dict(qty='-1', cost='12.00', key=f'line-{line.pk}-quantity'),
            dict(qty='99999999999', cost='12.00', key=f'line-{line.pk}-quantity'),
            dict(qty='25', cost='12.00', key=f'line-{line.pk}-quantity'),     # more than ordered
            dict(qty='5', cost='1.234', key=f'line-{line.pk}-unit_cost'),
            dict(qty='5', cost='', key=f'line-{line.pk}-unit_cost'),
        ]
        for case in cases:
            with self.subTest(**case):
                resp = self.receive_post(order, case['qty'], case['cost'])
                self.assertEqual(resp.status_code, 200)
                self.assertIn(case['key'], resp.context['errors'])
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        for day in (tomorrow, '', 'junk'):
            with self.subTest(day=day):
                resp = self.receive_post(order, 5, '12.00', delivered_on=day)
                self.assertIn('delivered_on', resp.context['errors'])
        # A line missing from the post is an error, not a crash.
        resp = self.client.post(f'/receiving/{order.pk}/receive/',
                                {'delivered_on': timezone.localdate().isoformat()})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(f'line-{line.pk}-quantity', resp.context['errors'])
        order.refresh_from_db()
        self.assertEqual(order.status, Delivery.ORDERED)
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 10)

    def test_receive_with_batch_details(self):
        Product.all_objects.filter(pk=self.rice.pk).update(track_batches=True)
        rice = Product.all_objects.get(pk=self.rice.pk)
        order = self.order([(self.soap, None, 2, D('1.00')), (rice, None, 4, D('40.00'))])
        soap_line, rice_line = self.lines(order)
        resp = self.client.get(f'/receiving/{order.pk}/receive/')
        self.assertContains(resp, 'name="lines-1-expiry"')
        self.assertNotContains(resp, 'name="lines-0-expiry"')
        data = {'delivered_on': timezone.localdate().isoformat(), 'receipt_number': '', 'notes': '',
                f'line-{soap_line.pk}-quantity': '2', f'line-{soap_line.pk}-unit_cost': '1.00',
                f'line-{rice_line.pk}-quantity': '4', f'line-{rice_line.pk}-unit_cost': '40.00',
                'lines-1-expiry': 'junk'}
        resp = self.client.post(f'/receiving/{order.pk}/receive/', data)
        self.assertIn('lines-1-expiry', resp.context['errors'])
        data['lines-1-expiry'] = '2027-06-30'
        data['lines-1-batch_number'] = 'B-9'
        self.assertRedirects(self.client.post(f'/receiving/{order.pk}/receive/', data), f'/receiving/{order.pk}/')
        batch = Batch.all_objects.get(product=rice)
        self.assertEqual((str(batch.expiry_date), batch.batch_number), ('2027-06-30', 'B-9'))

    def test_receive_received_po_is_refused(self):
        received = make_delivery(self.tenant, self.supplier, [(self.rice, 3, '40.00')])
        resp = self.client.get(f'/receiving/{received.pk}/receive/')
        self.assertRedirects(resp, f'/receiving/{received.pk}/')

    # ── Edit ──
    def test_edit_ordered_po(self):
        order = self.order()
        resp = self.client.get(f'/receiving/{order.pk}/edit/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Edit PO-0001')
        self.assertContains(resp, 'Save changes')
        self.assertContains(resp, 'data-open="1"')
        lines = resp.context['initial_lines']
        self.assertEqual([(l['id'], l['quantity'], l['unit_cost']) for l in lines], [(self.soap.pk, 24, '12.00')])

        data = delivery_post(self.supplier, [(self.rice, 6, '40.00')], notes='call first')
        resp = self.client.post(f'/receiving/{order.pk}/edit/', data, **AJAX).json()
        self.assertTrue(resp['success'], resp)
        self.assertEqual(resp['redirect'], f'/receiving/{order.pk}/')
        order.refresh_from_db()
        self.assertEqual((order.status, order.notes), (Delivery.ORDERED, 'call first'))
        self.assertEqual([(l.product_id, l.ordered_quantity) for l in self.lines(order)], [(self.rice.pk, 6)])
        self.assertTrue(PurchaseEvent.all_objects.filter(order=order, kind='edited').exists())

    def test_edit_received_po_404_or_error(self):
        received = make_delivery(self.tenant, self.supplier, [(self.rice, 3, '40.00')])
        self.assertEqual(self.client.get(f'/receiving/{received.pk}/edit/').status_code, 404)
        data = delivery_post(self.supplier, [(self.soap, 1, '1.00')])
        resp = self.client.post(f'/receiving/{received.pk}/edit/', data, **AJAX)
        self.assertIn(resp.status_code, (404, 200))
        if resp.status_code == 200:
            self.assertFalse(resp.json()['success'])
        self.assertEqual([l.product_id for l in self.lines(received)], [self.rice.pk])

    # ── Cancel ──
    def test_cancel_requires_manager(self):
        order = self.order()
        self.client.post(f'/receiving/{order.pk}/cancel/', {'reason': 'Never came'})
        order.refresh_from_db()
        self.assertEqual(order.status, Delivery.ORDERED)
        self.assertNotContains(self.client.get(f'/receiving/{order.pk}/'), 'Cancel order')

    def test_cancel_ordered_po(self):
        order = self.order()
        self.login(self.manager)
        detail = self.client.get(f'/receiving/{order.pk}/')
        self.assertContains(detail, 'Cancel order')
        self.assertContains(detail, f'/receiving/{order.pk}/receive/')
        self.assertContains(detail, f'/receiving/{order.pk}/edit/')
        # No reason: refused.
        self.client.post(f'/receiving/{order.pk}/cancel/', {'reason': ' '})
        order.refresh_from_db()
        self.assertEqual(order.status, Delivery.ORDERED)
        resp = self.client.post(f'/receiving/{order.pk}/cancel/', {'reason': 'Never came'})
        self.assertRedirects(resp, f'/receiving/{order.pk}/')
        order.refresh_from_db()
        self.assertEqual((order.status, order.cancel_reason), (Delivery.CANCELLED, 'Never came'))
        detail = self.client.get(f'/receiving/{order.pk}/')
        self.assertContains(detail, 'Never came')
        self.assertContains(detail, 'boss')
        self.assertContains(detail, 'History')
        self.assertNotContains(detail, f'/receiving/{order.pk}/receive/')

    def test_detail_history(self):
        order = self.order()
        detail = self.client.get(f'/receiving/{order.pk}/')
        self.assertContains(detail, 'History')
        self.assertContains(detail, 'stock1')
        self.assertEqual([e.kind for e in detail.context['events']], ['created'])

    # ── Stores ──
    def test_other_store_po_404(self):
        other = make_tenant('store-b')
        theirs = self.order([(make_product(other, 'Theirs'), None, 1, D('1.00'))],
                            supplier=make_supplier(other, 'Bolt'), tenant=other)
        self.login(self.manager)
        self.assertEqual(self.client.get(f'/receiving/{theirs.pk}/').status_code, 404)
        self.assertEqual(self.client.get(f'/receiving/{theirs.pk}/edit/').status_code, 404)
        self.assertEqual(self.client.get(f'/receiving/{theirs.pk}/receive/').status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/{theirs.pk}/receive/', {}).status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/{theirs.pk}/cancel/', {'reason': 'x'}).status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, Delivery.ORDERED)

    # ── Restock pre-fill ──
    def test_restock_prefill_skips_items_already_on_order(self):
        from receiving.tests.helpers import make_delivery as md
        Product.all_objects.filter(pk=self.soap.pk).update(stock=0, reorder_level=5, reorder_quantity=10)
        md(self.tenant, self.supplier, [(self.soap, 1, '1')])
        self.order([(self.soap, None, 500, D('1.00'))])
        resp = self.client.get(f'/receiving/new/?supplier={self.supplier.pk}&restock=1')
        self.assertNotIn(self.soap.pk, [l['id'] for l in resp.context['initial_lines']])

    def test_edit_line_whose_unit_was_switched_off_is_refused_not_rebased(self):
        from products.models import ProductUnit
        case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.soap, name='Case',
                                              factor=12, price=D('500.00'))
        order = self.order([(self.soap, case, 2, D('100.00'))])
        ProductUnit.all_objects.filter(pk=case.pk).update(is_active=False)
        [line] = self.client.get(f'/receiving/{order.pk}/edit/').context['initial_lines']
        data = delivery_post(self.supplier, [(self.soap, line['quantity'], line['unit_cost'])])
        data['lines-0-base'] = line['order_base']   # what the screen sends for a base-unit line
        errors = self.client.post(f'/receiving/{order.pk}/edit/', data, **AJAX).json()['errors']
        self.assertIn('lines-0-unit', errors)
        self.assertEqual([(l.unit_id, l.ordered_quantity) for l in self.lines(order)], [(case.pk, 2)])

    def test_edit_modal_is_not_reused_for_a_new_po(self):
        # On the edit page, closing the modal leaves for the PO's page, and the
        # New purchase order button is a plain link to a fresh form, not this modal.
        order = self.order()
        resp = self.client.get(f'/receiving/{order.pk}/edit/')
        self.assertContains(resp, f'const EDIT_CLOSE_TO = "/receiving/{order.pk}/";')
        self.assertNotContains(resp, 'btn-primary" data-open-new-delivery>')
        self.assertContains(resp, 'href="/receiving/new/"')
        listed = self.client.get('/receiving/')
        self.assertContains(listed, 'btn-primary" data-open-new-delivery>')
        self.assertContains(listed, 'const EDIT_CLOSE_TO = null;')


class WordingTests(POViewTests):
    def test_no_delivery_wording_left(self):
        self.login(self.manager)
        ordered = self.order()
        received = make_delivery(self.tenant, self.supplier, [(self.soap, 1, 10)], user=self.manager)
        pages = [
            '/receiving/', f'/receiving/{ordered.pk}/', f'/receiving/{received.pk}/',
            f'/receiving/{ordered.pk}/receive/', '/receiving/new/', '/receiving/restock/',
        ]
        for url in pages:
            body = self.client.get(url).content.decode()
            for old in ('Deliveries', 'New delivery', 'Void delivery', 'Add to delivery',
                        'Start delivery', 'Last delivery', 'this delivery'):
                self.assertNotIn(old, body, f'{old!r} on {url}')
