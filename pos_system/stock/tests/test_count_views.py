from decimal import Decimal

from django.test import TestCase

from products.models import Product, ProductUnit
from stock.models import StockAdjustment, StockCount, StockCountLine
from stock.tests.helpers import make_count
from tenants.test_utils import make_category, make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}


class CountViewTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soaps = make_category(self.tenant, 'Soaps')
        self.soap = make_product(self.tenant, 'Soap', stock=10, category=self.soaps)
        Product.all_objects.filter(pk=self.soap.pk).update(cost=Decimal('12.50'))
        self.bar = make_product(self.tenant, 'Bar', stock=4, category=self.soaps)
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.stockman = make_user(self.tenant, 'stock1', can_access_stock=True)
        self.login(self.stockman)

    def login(self, user):
        self.client.post('/accounts/logout/')
        pos_login(self.client, user)

    def start(self, **data):
        return self.client.post('/stock/counts/new/', data)

    def line(self, count, product):
        return StockCountLine.all_objects.get(count=count, product=product)

    def record(self, count, product, counted):
        line = self.line(count, product)
        return self.client.post(f'/stock/counts/{count.pk}/lines/{line.pk}/', {'counted': counted}, **AJAX)

    def test_stockman_starts_and_counts(self):
        resp = self.start(category=[str(self.soaps.pk)])
        count = StockCount.all_objects.get()
        self.assertRedirects(resp, f'/stock/counts/{count.pk}/', fetch_redirect_response=False)
        self.assertEqual(count.created_by, self.stockman)
        self.assertContains(self.client.get(f'/stock/counts/{count.pk}/'), 'Not counted')

        data = self.record(count, self.soap, '7').json()
        self.assertTrue(data['success'])
        self.assertEqual(data['line'], {'id': self.line(count, self.soap).pk, 'expected': 10, 'counted': 7, 'difference': -3,
                                        'surplus_expiry': ''})
        self.assertEqual(data['progress'], {'counted': 1, 'total': 2})
        data = self.record(count, self.soap, '').json()
        self.assertEqual((data['line']['counted'], data['progress']['counted']), (None, 0))

    def test_rows_carry_active_unit_barcodes_for_scan_to_jump(self):
        ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.soap, name='Case',
                                       factor=24, price=Decimal('500.00'), barcode='CASE-24')
        ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.soap, name='Box',
                                       factor=6, price=Decimal('130.00'), barcode='BOX-6', is_active=False)
        count = make_count(self.tenant, [self.soap, self.bar])
        page = self.client.get(f'/stock/counts/{count.pk}/').content.decode()
        soap_row = page[page.index(f'data-line="{self.line(count, self.soap).pk}"'):].split('>')[0]
        bar_row = page[page.index(f'data-line="{self.line(count, self.bar).pk}"'):].split('>')[0]
        self.assertIn('data-unit-barcodes="CASE-24"', soap_row)
        self.assertNotIn('BOX-6', page)
        self.assertIn('data-unit-barcodes=""', bar_row)

    def test_start_errors_shown(self):
        self.assertContains(self.start(), 'Choose at least one category or product.')
        make_count(self.tenant, [self.soap], name='Morning count')
        resp = self.start(category=[str(self.soaps.pk)])
        self.assertContains(resp, '1 of these products are already on the open count &quot;Morning count&quot;.')
        self.assertEqual(StockCount.all_objects.count(), 1)

    def test_record_rejects_bad_numbers(self):
        count = make_count(self.tenant, [self.soap])
        for bad in ('-1', 'x', '²', '1.5'):
            with self.subTest(bad=bad):
                data = self.record(count, self.soap, bad).json()
                self.assertEqual(data['errors'], {'counted': ['Enter a whole number of 0 or more.']})
        self.assertFalse(self.line(count, self.soap).is_counted)

    def test_record_on_closed_count_refused(self):
        count = make_count(self.tenant, [self.soap])
        StockCount.all_objects.filter(pk=count.pk).update(status='applied')
        data = self.record(count, self.soap, '3').json()
        self.assertEqual(data['errors'], {'__all__': ['This count is already applied.']})

    def test_line_from_another_count_is_404(self):
        mine = make_count(self.tenant, [self.soap])
        other = make_count(self.tenant, [self.bar], name='Other')
        line = self.line(other, self.bar)
        resp = self.client.post(f'/stock/counts/{mine.pk}/lines/{line.pk}/', {'counted': '1'}, **AJAX)
        self.assertEqual(resp.status_code, 404)

    def test_manager_reviews_and_applies(self):
        self.start(category=[str(self.soaps.pk)])
        count = StockCount.all_objects.get()
        self.record(count, self.soap, '7')
        self.login(self.manager)
        review = self.client.get(f'/stock/counts/{count.pk}/review/')
        self.assertContains(review, 'Soap')
        self.assertContains(review, '₱37.50')
        self.assertContains(review, 'Not counted: 1')
        resp = self.client.post(f'/stock/counts/{count.pk}/review/', follow=True)
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 7)
        count.refresh_from_db()
        self.assertEqual(count.status, 'applied')
        self.assertContains(resp, 'Count correction')
        self.assertTrue(StockAdjustment.all_objects.filter(count=count, quantity_change=-3).exists())

    def test_stockman_cannot_apply_but_can_cancel_own(self):
        self.start(category=[str(self.soaps.pk)])
        mine = StockCount.all_objects.get()
        self.record(mine, self.soap, '7')
        self.assertEqual(self.client.post(f'/stock/counts/{mine.pk}/review/').status_code, 302)
        self.assertEqual(Product.all_objects.get(pk=self.soap.pk).stock, 10)
        self.client.post(f'/stock/counts/{mine.pk}/cancel/')
        mine.refresh_from_db()
        self.assertEqual(mine.status, 'cancelled')

        theirs = make_count(self.tenant, [self.soap], user=self.manager, name='Theirs')
        self.client.post(f'/stock/counts/{theirs.pk}/cancel/')
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, 'open')

    def test_other_stores_count_is_404(self):
        other = make_tenant('store-b')
        theirs = make_count(other, [make_product(other, 'Z')])
        self.assertEqual(self.client.get(f'/stock/counts/{theirs.pk}/').status_code, 404)

    def test_count_list(self):
        self.start(category=[str(self.soaps.pk)])
        count = StockCount.all_objects.get()
        self.record(count, self.soap, '7')
        resp = self.client.get('/stock/counts/')
        self.assertContains(resp, count.name)
        self.assertContains(resp, '1 of 2')
        self.assertContains(resp, '₱37.50')

    def test_huge_numbers_are_refused_not_500(self):
        count = make_count(self.tenant, [self.soap])
        for bad in ('9' * 5000, '99999999999'):
            with self.subTest(length=len(bad)):
                data = self.record(count, self.soap, bad).json()
                self.assertEqual(data['errors'], {'counted': ['Enter a whole number of 0 or more.']})

    def test_count_list_query_count_is_flat_and_paged(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get('/stock/counts/')
            return len(ctx.captured_queries)
        make_count(self.tenant, [self.soap], name='A')
        few = queries()
        for i in range(30):
            make_count(self.tenant, [self.bar], name=f'B{i}')
        self.assertEqual(queries(), few)
        self.assertEqual(len(self.client.get('/stock/counts/').context['counts']), 25)
