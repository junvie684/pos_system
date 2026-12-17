from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from products.models import Product
from receiving.models import Delivery
from receiving.services import receive_delivery
from receiving.tests.helpers import make_delivery, make_supplier
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

D = Decimal


class HistoryTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.acme = make_supplier(self.tenant, 'Acme')
        self.bolt = make_supplier(self.tenant, 'Bolt')
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('10.00'))
        self.soap.refresh_from_db()
        self.rice = make_product(self.tenant, 'Rice', stock=10)
        self.today = timezone.localdate()
        pos_login(self.client, self.manager)

    def receive(self, product, qty, cost, supplier=None, receipt='DR-1', day=None):
        with tenant_context(self.tenant.id):
            return receive_delivery(supplier=supplier or self.acme, delivered_on=day or self.today,
                                    receipt_number=receipt, notes='', lines=[(product, None, qty, D(cost))],
                                    user=self.manager)

    def receipts(self, query=''):
        resp = self.client.get('/receiving/' + query)
        self.assertEqual(resp.status_code, 200)
        return [d.receipt_number for d in resp.context['deliveries']]

    def as_stockman(self):
        stockman = make_user(self.tenant, 'stock1', can_access_receiving=True)
        self.client.post('/accounts/logout/')
        pos_login(self.client, stockman)

    def test_list_filters_by_supplier_product_and_dates(self):
        self.receive(self.soap, 1, '10.00', receipt='A', day=self.today - timedelta(days=10))
        self.receive(self.rice, 1, '5.00', supplier=self.bolt, receipt='B', day=self.today - timedelta(days=3))
        self.receive(self.soap, 1, '10.00', supplier=self.bolt, receipt='C')
        self.assertEqual(self.receipts(), ['C', 'B', 'A'])
        self.assertEqual(self.receipts(f'?supplier={self.bolt.pk}'), ['C', 'B'])
        self.assertEqual(self.receipts(f'?product={self.soap.pk}'), ['C', 'A'])
        since = (self.today - timedelta(days=5)).isoformat()
        self.assertEqual(self.receipts(f'?date_from={since}'), ['C', 'B'])
        self.assertEqual(self.receipts(f'?date_to={since}'), ['A'])
        self.assertEqual(self.receipts('?date_from=garbage'), ['C', 'B', 'A'])

    def test_list_query_count_is_flat(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get('/receiving/')
            return len(ctx.captured_queries)
        for _ in range(2):
            self.receive(self.soap, 1, '10.00')
        few = count()
        for _ in range(8):
            self.receive(self.rice, 1, '5.00')
        self.assertEqual(count(), few)

    def test_list_shows_totals_and_voided_badge(self):
        d = make_delivery(self.tenant, self.acme, [(self.soap, 3, '10.00'), (self.rice, 2, '2.50')], receipt_number='X1')
        Delivery.all_objects.filter(pk=d.pk).update(voided_at=timezone.now(), status=Delivery.VOIDED)
        resp = self.client.get('/receiving/')
        self.assertContains(resp, '₱35.00')
        self.assertContains(resp, 'Voided')

    def test_detail_lists_cost_increases_with_product_link(self):
        d = self.receive(self.soap, 24, '12.00')
        resp = self.client.get(f'/receiving/{d.pk}/')
        self.assertContains(resp, 'Cost went up')
        self.assertContains(resp, '/products/?q=Soap')
        self.as_stockman()
        resp = self.client.get(f'/receiving/{d.pk}/')
        self.assertContains(resp, 'Cost went up')
        self.assertNotContains(resp, '/products/?q=Soap')

    def test_manager_voids_with_reason(self):
        d = self.receive(self.soap, 24, '12.00')
        resp = self.client.post(f'/receiving/{d.pk}/void/', {'reason': 'Entered twice'}, follow=True)
        d.refresh_from_db()
        self.assertTrue(d.is_voided)
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 10)
        self.assertContains(resp, 'Voided')
        self.assertContains(resp, 'Entered twice')

    def test_void_success_and_second_void_messages(self):
        d = self.receive(self.soap, 24, '12.00')
        resp = self.client.post(f'/receiving/{d.pk}/void/', {'reason': 'Entered twice'}, follow=True)
        self.assertContains(resp, 'Purchase order voided. Its items were taken back off stock.')
        resp = self.client.post(f'/receiving/{d.pk}/void/', {'reason': 'Again'}, follow=True)
        self.assertContains(resp, 'This purchase order is already voided.')
        self.assertNotContains(resp, 'This delivery')

    def test_void_blocked_message(self):
        Product.all_objects.filter(pk=self.soap.pk).update(stock=0)
        self.soap.refresh_from_db()
        d = self.receive(self.soap, 24, '12.00')
        Product.all_objects.filter(pk=self.soap.pk).update(stock=12)
        resp = self.client.post(f'/receiving/{d.pk}/void/', {'reason': 'x'}, follow=True)
        self.assertContains(resp, "Can&#x27;t void: Soap: 12 of 24 already sold.")
        self.assertContains(resp, 'Fix the stock by hand instead.')
        d.refresh_from_db()
        self.assertFalse(d.is_voided)

    def test_stockman_cannot_void(self):
        d = self.receive(self.soap, 24, '12.00')
        self.as_stockman()
        self.assertNotContains(self.client.get(f'/receiving/{d.pk}/'), 'name="reason"')
        resp = self.client.post(f'/receiving/{d.pk}/void/', {'reason': 'x'})
        self.assertEqual(resp.status_code, 302)
        d.refresh_from_db()
        self.assertFalse(d.is_voided)

    def test_other_stores_delivery_is_404(self):
        other = make_tenant('store-b')
        theirs = make_delivery(other, make_supplier(other, 'Zed'), [(make_product(other, 'Z'), 1, '1.00')])
        self.assertEqual(self.client.get(f'/receiving/{theirs.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/receiving/{theirs.pk}/void/', {'reason': 'x'}).status_code, 404)

    def test_detail_links_each_product_to_its_delivery_history(self):
        d = self.receive(self.soap, 24, '12.00')
        self.as_stockman()
        self.assertContains(self.client.get(f'/receiving/{d.pk}/'), f'href="/receiving/?product={self.soap.pk}"')

    def test_odd_digit_characters_in_filters_are_ignored(self):
        self.receive(self.soap, 1, '10.00', receipt='A')
        self.assertEqual(self.receipts('?supplier=%C2%B2&product=%C2%B2'), ['A'])
