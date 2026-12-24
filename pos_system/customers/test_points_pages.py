"""The customer points page, manager adjustments, the list's Points column, and the
points on receipts, Sales History and the held list."""
from datetime import timedelta

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from archive.services import archive_store
from customers.models import ADJUSTMENT, CLAIMED, EARNED, Customer, PointsEntry
from customers.points import add_entry, balance
from sales.models import Sale, SaleItem
from tenants.models import Tenant
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

BAD_POINTS = 'Points: enter a whole number other than 0, from -100000 to 100000.'
BAD_REASON = 'Reason: say why the points are being adjusted.'


class PointsPageTestCase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.manager = make_user(self.store, 'mgr', role='manager')
        self.cashier = make_user(self.store, 'cashier1')
        self.customer = Customer.all_objects.create(tenant_id=self.store.id, name='Ana')
        self.url = reverse('customers:customer_points', args=[self.customer.pk])
        self.adjust_url = reverse('customers:adjust_points', args=[self.customer.pk])
        self.list_url = reverse('customers:customer_list')
        pos_login(self.client, self.manager)

    def login(self, user):
        self.client.logout()
        pos_login(self.client, user)

    def sale(self, status='completed', customer=True, points=0, or_number=None):
        """A sale of one sold line, plus a freebie line when `points` are used on one."""
        sale = Sale.all_objects.create(
            tenant_id=self.store.id, cashier=self.manager, status=status,
            customer=self.customer if customer else None, or_number=or_number)
        SaleItem.all_objects.create(
            tenant_id=self.store.id, sale=sale, quantity=1, unit_price=100,
            product=make_product(self.store, name=f'Soap {sale.pk}'))
        if points:
            SaleItem.all_objects.create(
                tenant_id=self.store.id, sale=sale, quantity=1, unit_price=0, points_used=points,
                product=make_product(self.store, name=f'Mug {sale.pk}'))
        return sale

    def messages(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]


class PointsPageTests(PointsPageTestCase):
    def test_points_page_history_and_running_balance(self):
        sale = self.sale(or_number=12, points=5)
        add_entry(self.customer, 100, ADJUSTMENT, user=self.manager, reason='paper card')
        add_entry(self.customer, 7, EARNED, user=self.cashier, sale=sale)
        add_entry(self.customer, -5, CLAIMED, user=self.cashier, sale=sale)
        response = self.client.get(self.url)
        self.assertEqual(response.context['balance'], 102)
        rows = list(response.context['entries'])
        self.assertEqual([(e.points, e.balance_after) for e in rows],
                         [(-5, 102), (7, 107), (100, 100)])
        for text in ('Freebie claimed', 'Earned', 'Adjustment', 'paper card', 'cashier1', '+100',
                     'OR-000012'):
            self.assertContains(response, text)
        self.assertContains(response, f'href="{reverse("sales:receipt", args=[sale.pk])}"')

    def test_points_page_paginates_and_keeps_the_running_balance(self):
        start = timezone.now() - timedelta(days=1)
        for i in range(53):
            entry = add_entry(self.customer, i + 1, ADJUSTMENT, reason='x')
            PointsEntry.all_objects.filter(pk=entry.pk).update(created_at=start + timedelta(minutes=i))
        first = self.client.get(self.url).context['entries']
        self.assertEqual(len(first), 50)
        second = self.client.get(self.url, {'page': 2}).context['entries']
        self.assertEqual([(e.points, e.balance_after) for e in second], [(3, 6), (2, 3), (1, 1)])

    def test_or_number_is_plain_text_without_a_receipt(self):
        sale = self.sale(or_number=12)
        add_entry(self.customer, 1, EARNED, sale=sale)
        href = f'href="{reverse("sales:receipt", args=[sale.pk])}"'
        Tenant.objects.filter(pk=self.store.pk).update(receipts_enabled=False)
        response = self.client.get(self.url)
        self.assertContains(response, 'OR-000012')
        self.assertNotContains(response, href)
        Tenant.objects.filter(pk=self.store.pk).update(receipts_enabled=True)
        sale.delete()   # as when the sale has moved to the archive
        response = self.client.get(self.url)
        self.assertContains(response, 'OR-000012')
        self.assertNotContains(response, href)

    def test_points_page_other_store_404(self):
        other = Customer.all_objects.create(tenant_id=make_tenant('store-b').id, name='Ben')
        self.assertEqual(
            self.client.get(reverse('customers:customer_points', args=[other.pk])).status_code, 404)
        response = self.client.post(reverse('customers:adjust_points', args=[other.pk]),
                                    {'points': '5', 'reason': 'x'})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(PointsEntry.all_objects.exists())

    def test_points_page_needs_login(self):
        self.client.logout()
        for response in (self.client.get(self.url),
                         self.client.post(self.adjust_url, {'points': '5', 'reason': 'x'})):
            self.assertRedirects(response, reverse('accounts:login'), fetch_redirect_response=False)
        self.assertFalse(PointsEntry.all_objects.exists())

    def test_adjust_manager_only(self):
        self.login(self.cashier)
        response = self.client.get(self.url)
        self.assertNotContains(response, self.adjust_url)
        response = self.client.post(self.adjust_url, {'points': '5', 'reason': 'x'})
        self.assertRedirects(response, reverse('sales:dashboard'), fetch_redirect_response=False)
        self.assertFalse(PointsEntry.all_objects.exists())
        self.login(self.manager)
        self.assertContains(self.client.get(self.url), self.adjust_url)

    def test_adjust_is_post_only(self):
        self.assertEqual(self.client.get(self.adjust_url).status_code, 405)

    def test_adjust_validation_messages(self):
        for raw in ('0', '100001', '-100001', 'abc', '', '2.5', '²', '9' * 5000):
            with self.subTest(points=raw[:10]):
                response = self.client.post(self.adjust_url, {'points': raw, 'reason': 'x'})
                self.assertContains(response, BAD_POINTS)
                self.assertNotContains(response, BAD_REASON)
        for reason in ('', '   ', 'x' * 201):
            with self.subTest(reason=reason[:5]):
                response = self.client.post(self.adjust_url, {'points': '5', 'reason': reason})
                self.assertContains(response, BAD_REASON)
                self.assertContains(response, 'value="5"')   # what was typed stays
                self.assertNotContains(response, BAD_POINTS)
        self.assertFalse(PointsEntry.all_objects.exists())

    def test_adjust_writes_entry(self):
        response = self.client.post(self.adjust_url, {'points': ' +100000 ', 'reason': ' paper card '})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(self.messages(response)[-1],
                         "Adjusted Ana's points by +100000. New balance: 100000.")
        response = self.client.post(self.adjust_url, {'points': '-100000', 'reason': 'x' * 200})
        self.assertEqual(self.messages(response)[-1],
                         "Adjusted Ana's points by -100000. New balance: 0.")
        entry = PointsEntry.all_objects.order_by('pk').first()
        self.assertEqual(
            (entry.points, entry.kind, entry.reason, entry.created_by, entry.created_by_name,
             entry.tenant_id, entry.sale_id),
            (100000, ADJUSTMENT, 'paper card', self.manager, 'mgr', self.store.id, None))
        self.assertEqual(balance(self.customer), 0)


class CustomerListPointsTests(PointsPageTestCase):
    def test_customer_list_points_column_hidden_when_unused(self):
        response = self.client.get(self.list_url)
        self.assertNotContains(response, '>Points</th>')
        self.assertNotContains(response, self.url)

    def test_customer_list_points_column_when_points_are_on(self):
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=True)
        response = self.client.get(self.list_url)
        self.assertContains(response, '>Points</th>')
        self.assertContains(response, f'href="{self.url}"')

    def test_customer_list_points_column_when_entries_exist(self):
        add_entry(self.customer, -3, ADJUSTMENT, reason='x')
        response = self.client.get(self.list_url)
        self.assertContains(response, '>Points</th>')
        self.assertEqual(response.context['customers'][0].points, -3)
        self.assertContains(response, 'class="pts-link fig pts-neg"')

    def test_another_stores_entries_do_not_show_the_column(self):
        other = Customer.all_objects.create(tenant_id=make_tenant('store-b').id, name='Ben')
        add_entry(other, 3, ADJUSTMENT, reason='x')
        self.assertNotContains(self.client.get(self.list_url), '>Points</th>')


class PointsOnSalesTests(PointsPageTestCase):
    def receipt(self, sale):
        return self.client.get(reverse('sales:receipt', args=[sale.pk]))

    def test_receipt_shows_points_block(self):
        sale = self.sale(points=50)
        add_entry(self.customer, 80, ADJUSTMENT, reason='x')
        add_entry(self.customer, 3, EARNED, sale=sale)
        add_entry(self.customer, -50, CLAIMED, sale=sale)
        response = self.receipt(sale)
        self.assertEqual(response.context['points'], {'earned': 3, 'used': 50, 'balance': 33})
        for text in ('Points earned', 'Points used', 'Points balance', 'Freebie · 50 pts'):
            self.assertContains(response, text)

    def test_receipt_omits_zero_rows(self):
        sale = self.sale()
        add_entry(self.customer, 3, EARNED, sale=sale)
        response = self.receipt(sale)
        self.assertContains(response, 'Points earned')
        self.assertContains(response, 'Points balance')
        self.assertNotContains(response, 'Points used')
        self.assertNotContains(response, 'Freebie')

    def test_receipt_without_customer_has_no_block(self):
        response = self.receipt(self.sale(customer=False))
        self.assertIsNone(response.context['points'])
        self.assertNotContains(response, 'Points balance')

    def test_receipt_of_a_sale_that_moved_no_points_has_no_block(self):
        add_entry(self.customer, 80, ADJUSTMENT, reason='x')
        response = self.receipt(self.sale())
        self.assertIsNone(response.context['points'])
        self.assertNotContains(response, 'Points balance')

    def test_history_labels_freebie_line(self):
        self.sale(points=1)
        response = self.client.get(reverse('sales:sale_history'))
        self.assertContains(response, 'hx-free">Freebie · 1 pt<', count=1)

    def test_pending_list_labels_freebie_line(self):
        self.sale(status='pending', points=50)
        response = self.client.get(reverse('sales:pending_sales'))
        self.assertContains(response, 'hx-free">Freebie · 50 pts<', count=1)


class ArchivedReceiptPointsTests(PointsPageTestCase):
    def archived_receipt(self, sale):
        Tenant.objects.filter(pk=self.store.pk).update(retention_days=90)
        self.store.refresh_from_db()
        Sale.all_objects.filter(pk=sale.pk).update(created_at=timezone.now() - timedelta(days=120))
        self.assertEqual(archive_store(self.store), 1)
        return self.client.get(reverse('archive:archived_receipt', args=[sale.pk]))

    def test_archived_receipt_shows_points_block(self):
        sale = self.sale(points=50, or_number=1)
        add_entry(self.customer, 80, ADJUSTMENT, reason='x')
        add_entry(self.customer, 3, EARNED, sale=sale)
        add_entry(self.customer, -50, CLAIMED, sale=sale)
        add_entry(self.customer, 10, ADJUSTMENT, reason='later')   # the balance is today's
        response = self.archived_receipt(sale)
        self.assertEqual(response.context['points'], {'earned': 3, 'used': 50, 'balance': 43})
        for text in ('Points earned', 'Points used', 'Points balance'):
            self.assertContains(response, text)

    def test_archived_receipt_without_customer_has_no_block(self):
        response = self.archived_receipt(self.sale(customer=False, or_number=1))
        self.assertIsNone(response.context['points'])
        self.assertNotContains(response, 'Points balance')

    def test_archived_receipt_of_a_deleted_customer_has_no_block(self):
        sale = self.sale(or_number=1)
        add_entry(self.customer, 3, EARNED, sale=sale)
        self.customer.delete()
        response = self.archived_receipt(sale)
        self.assertIsNone(response.context['points'])
        self.assertNotContains(response, 'Points balance')
