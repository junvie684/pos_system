from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from products.models import Product, ProductUnit
from stock.models import StockAdjustment
from stock.tests.helpers import make_adjustment
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
D = Decimal


def loss_post(lines):
    """lines: [(product_or_pk, quantity, reason, note)] as the Log loss screen sends them."""
    data = {'lines-TOTAL_FORMS': str(len(lines))}
    for i, (product, qty, reason, note) in enumerate(lines):
        data[f'lines-{i}-product'] = str(getattr(product, 'pk', product))
        data[f'lines-{i}-quantity'] = str(qty)
        data[f'lines-{i}-reason'] = reason
        data[f'lines-{i}-note'] = note
    return data


class LossViewTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.soap = make_product(self.tenant, 'Soap', stock=10)
        self.soap.barcode = '4801'
        self.soap.save()
        Product.all_objects.filter(pk=self.soap.pk).update(cost=D('12.50'))
        self.rice = make_product(self.tenant, 'Rice', stock=3)
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.stockman = make_user(self.tenant, 'stock1', can_access_stock=True)
        self.login(self.stockman)

    def login(self, user):
        self.client.post('/accounts/logout/')
        pos_login(self.client, user)

    def post(self, lines):
        return self.client.post('/stock/log/', loss_post(lines), **AJAX)

    def stock_of(self, product):
        return Product.all_objects.get(pk=product.pk).stock

    def assertNothingSaved(self):
        self.assertFalse(StockAdjustment.all_objects.exists())
        self.assertEqual(self.stock_of(self.soap), 10)

    def test_stockman_logs_losses(self):
        data = self.post([(self.soap, 2, 'damaged', 'Dropped'), (self.rice, 1, 'expired', '')]).json()
        self.assertEqual(data, {'success': True, 'redirect': '/stock/'})
        self.assertEqual((self.stock_of(self.soap), self.stock_of(self.rice)), (8, 2))
        self.assertEqual(StockAdjustment.all_objects.get(product=self.soap).recorded_by, self.stockman)

    def test_without_switch_refused(self):
        self.login(make_user(self.tenant, 'till1'))
        self.assertEqual(self.post([(self.soap, 1, 'damaged', '')]).status_code, 403)
        self.assertNothingSaved()
        self.assertEqual(self.client.get('/stock/').status_code, 302)
        self.assertEqual(self.client.get('/stock/api/products/?q=soap', **AJAX).status_code, 403)

    def test_rejects_bad_input(self):
        theirs = make_product(make_tenant('store-b'), 'Theirs', stock=5)
        cases = [
            ((self.soap, '0', 'damaged', ''), 'lines-0-quantity'),
            ((self.soap, '-1', 'damaged', ''), 'lines-0-quantity'),
            ((self.soap, 'x', 'damaged', ''), 'lines-0-quantity'),
            ((self.soap, '²', 'damaged', ''), 'lines-0-quantity'),
            ((self.soap, '1', 'count', ''), 'lines-0-reason'),
            ((self.soap, '1', 'zzz', ''), 'lines-0-reason'),
            ((self.soap, '1', 'other', ' '), 'lines-0-note'),
            (('²', '1', 'damaged', ''), 'lines-0-product'),
            ((theirs, '1', 'damaged', ''), 'lines-0-product'),
        ]
        for line, key in cases:
            with self.subTest(line=line[1:], key=key):
                data = self.post([line]).json()
                self.assertFalse(data['success'])
                self.assertIn(key, data['errors'])
                self.assertNothingSaved()
        data = self.post([(self.soap, '1', 'other', '')]).json()
        self.assertEqual(data['errors']['lines-0-note'], ['Add a note when the reason is Other.'])
        self.assertEqual(self.post([]).json()['errors']['__all__'], ['Add at least one item.'])

    def test_over_stock_line_reported_on_that_line(self):
        data = self.post([(self.soap, 2, 'damaged', ''), (self.rice, 5, 'missing', '')]).json()
        self.assertEqual(data['errors'], {'lines-1-quantity': ['Only 3 in stock.']})
        self.assertNothingSaved()

    def test_lookup_includes_inactive_with_stock_only(self):
        gone = make_product(self.tenant, 'Gone Soap', stock=0)
        old = make_product(self.tenant, 'Old Soap', stock=4)
        Product.all_objects.filter(pk__in=[gone.pk, old.pk]).update(is_active=False)
        names = [p['name'] for p in self.client.get('/stock/api/products/?q=soap').json()['products']]
        self.assertEqual(names, ['Old Soap', 'Soap'])
        [hit] = self.client.get('/stock/api/products/?barcode=4801').json()['products']
        self.assertEqual((hit['cost'], hit['stock'], hit['is_active']), ('12.50', 10, True))

    def test_lookup_finds_a_unit_barcode(self):
        case = ProductUnit.all_objects.create(tenant_id=self.tenant.id, product=self.soap, name='Case',
                                              factor=24, price=D('500.00'), barcode='CASE-24')
        [hit] = self.client.get('/stock/api/products/?barcode=CASE-24').json()['products']
        self.assertEqual(hit['id'], self.soap.pk)
        ProductUnit.all_objects.filter(pk=case.pk).update(is_active=False)
        self.assertEqual(self.client.get('/stock/api/products/?barcode=CASE-24').json()['products'], [])

    def test_list_totals_and_filters(self):
        today = timezone.localdate()
        make_adjustment(self.tenant, self.soap, -2, 'damaged', cost='12.50', note='crushed box')
        make_adjustment(self.tenant, self.soap, 4, 'count', cost='12.50')
        old = make_adjustment(self.tenant, self.rice, -1, 'missing')
        StockAdjustment.all_objects.filter(pk=old.pk).update(recorded_at=timezone.now() - timedelta(days=10))

        resp = self.client.get('/stock/')
        self.assertEqual(resp.context['totals']['lost_items'], 3)
        self.assertEqual(resp.context['totals']['found_value'], D('50.00'))
        self.assertContains(resp, 'crushed box')
        self.assertEqual(len(resp.context['adjustments']), 3)

        def rows(query):
            return [(a.product.name, a.quantity_change) for a in self.client.get('/stock/' + query).context['adjustments']]
        self.assertEqual(rows('?reason=count'), [('Soap', 4)])
        self.assertEqual(rows(f'?product={self.rice.pk}'), [('Rice', -1)])
        since = (today - timedelta(days=5)).isoformat()
        self.assertEqual(len(rows(f'?date_from={since}')), 2)
        self.assertEqual(rows(f'?date_to={since}'), [('Rice', -1)])
        self.assertEqual(len(rows('?reason=zzz&date_from=nope&product=%C2%B2')), 3)

    def test_manager_voids_stockman_cannot(self):
        self.post([(self.soap, 2, 'damaged', '')])
        row = StockAdjustment.all_objects.get()
        self.assertNotContains(self.client.get('/stock/'), f'/stock/adjustments/{row.pk}/void/')
        self.assertEqual(self.client.post(f'/stock/adjustments/{row.pk}/void/', {'reason': 'x'}).status_code, 302)
        self.assertEqual(self.stock_of(self.soap), 8)

        self.login(self.manager)
        resp = self.client.post(f'/stock/adjustments/{row.pk}/void/', {'reason': 'Wrong item'}, follow=True)
        self.assertEqual(self.stock_of(self.soap), 10)
        self.assertContains(resp, 'Voided')

    def test_void_blocked_message(self):
        row = make_adjustment(self.tenant, self.rice, 5, 'count')
        Product.all_objects.filter(pk=self.rice.pk).update(stock=2)
        self.login(self.manager)
        resp = self.client.post(f'/stock/adjustments/{row.pk}/void/', {'reason': 'x'}, follow=True)
        self.assertContains(resp, 'Can&#x27;t void: Rice: only 2 in stock, needs 5.')
        self.assertContains(resp, 'Fix the stock by hand instead.')

    def test_other_stores_adjustment_void_is_404(self):
        other = make_tenant('store-b')
        theirs = make_adjustment(other, make_product(other, 'Z', stock=5), -1)
        self.login(self.manager)
        self.assertEqual(self.client.post(f'/stock/adjustments/{theirs.pk}/void/', {'reason': 'x'}).status_code, 404)

    def test_huge_numbers_are_refused_not_500(self):
        for bad in ('9' * 5000, '99999999999'):
            with self.subTest(length=len(bad)):
                data = self.post([(self.soap, bad, 'damaged', '')]).json()
                self.assertIn('lines-0-quantity', data['errors'])
        resp = self.client.post('/stock/log/', {'lines-TOTAL_FORMS': '9' * 5000}, **AJAX)
        self.assertEqual(resp.json()['errors']['__all__'], ['Add at least one item.'])
        self.assertEqual(self.client.get('/stock/?product=' + '9' * 5000).status_code, 200)
        self.assertNothingSaved()

    def test_losses_only_filter_hides_count_corrections(self):
        make_adjustment(self.tenant, self.soap, -2, 'damaged')
        make_adjustment(self.tenant, self.soap, 4, 'count')
        rows = self.client.get('/stock/?reason=losses').context['adjustments']
        self.assertEqual([a.reason for a in rows], ['damaged'])
        self.assertContains(self.client.get('/stock/'), 'value="losses"')
