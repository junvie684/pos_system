"""Checkout earns points and gives freebies, and the till's data for claiming them."""
import json
import re
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.messages import get_messages
from django.db.models.query import QuerySet
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from batches.models import SaleItemBatch
from batches.tests.helpers import make_batch
from customers.models import ADJUSTMENT, CLAIMED, EARNED, Customer, PointsEntry
from customers.points import add_entry, balance
from products.models import Product
from sales.models import Sale, SaleDiscount, SaleItem
from tenants.models import Tenant
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post

NO_CUSTOMER = 'Choose the customer before claiming a freebie.'
POINTS_OFF = 'Customer points are turned off for this store.'
GONE = 'Mug is no longer a customer freebie. Remove it from the cart.'


class PointsCheckoutTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=True, peso_per_point=100)
        self.manager = make_user(self.store, 'mgr', role='manager')  # may discount without a PIN
        self.customer = Customer.all_objects.create(tenant_id=self.store.id, name='Ana')
        self.rice = make_product(self.store, name='Rice', price='200.00', stock=20)
        self.soap = make_product(self.store, name='Soap', price='150.00', stock=20)
        self.mug = make_product(self.store, name='Mug', price='80.00', stock=5)
        self.change(self.mug, is_freebie=True, freebie_points=50)
        pos_login(self.client, self.manager)

    # ── helpers ──
    def change(self, product, **fields):
        Product.all_objects.filter(pk=product.pk).update(**fields)

    def stock(self, product):
        return Product.all_objects.get(pk=product.pk).stock

    def give(self, points):
        add_entry(self.customer, points, ADJUSTMENT, reason='paper card')

    def data(self, lines=(), freebies=(), customer=True, status='completed', **extra):
        data = sale_post([(p, q, p.price) for p, q in lines], status=status)
        for i, (product, qty) in enumerate(freebies, start=len(lines)):
            data.update({f'items-{i}-product': str(product.pk), f'items-{i}-quantity': str(qty),
                         f'items-{i}-freebie': '1', f'items-{i}-base': product.base_unit})
        data['items-TOTAL_FORMS'] = str(len(lines) + len(freebies))
        if customer:
            data['customer'] = str(self.customer.pk)
        data.update(extra)
        return data

    def post(self, *args, url=None, **kwargs):
        return self.client.post(url or '/new/', self.data(*args, **kwargs))

    def sale(self):
        return Sale.all_objects.get()

    def items(self):
        return {(i.product.name, i.points_used > 0): i
                for i in SaleItem.all_objects.select_related('product')}

    def entries(self, kind):
        return list(PointsEntry.all_objects.filter(kind=kind).values_list('points', flat=True))

    def assert_refused(self, resp, message):
        self.assertEqual([str(m) for m in get_messages(resp.wsgi_request)], [message])
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(self.mug), 5)
        self.assertEqual(self.entries(CLAIMED), [])
        cart = self.client.session['preserved_cart']
        line = next(c for c in cart if c.get('freebie'))
        self.assertEqual((line['product_id'], line['unit_price']), (str(self.mug.pk), 0))
        return line

    # ── earning ──
    def test_completed_sale_with_customer_earns(self):
        self.post([(self.rice, 1), (self.soap, 1)], sale_disc_kind='amount', sale_disc_value='20',
                  sale_disc_reason='promo')
        sale = self.sale()
        self.assertEqual(sale.points_rate, 100)
        entry = PointsEntry.all_objects.get()
        self.assertEqual((entry.kind, entry.points, entry.sale_id, entry.or_number, entry.created_by_name),
                         (EARNED, 3, sale.pk, sale.or_number, 'mgr'))
        self.assertIsNotNone(entry.or_number)
        self.assertTrue(all(i.earns_points for i in SaleItem.all_objects.all()))

    def test_non_earning_product_excluded(self):
        self.change(self.soap, earns_points=False)
        self.post([(self.rice, 1), (self.soap, 2)])
        self.assertEqual(self.entries(EARNED), [2])
        self.assertFalse(self.items()[('Soap', False)].earns_points)

    def test_no_customer_or_points_off_earns_nothing(self):
        self.post([(self.rice, 1)], customer=False)
        self.assertIsNone(self.sale().points_rate)
        Sale.all_objects.all().delete()
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=False)
        self.post([(self.rice, 1)])
        self.assertIsNone(self.sale().points_rate)
        self.assertFalse(PointsEntry.all_objects.exists())

    def test_held_sale_earns_nothing_until_completed(self):
        self.give(60)
        self.post([(self.rice, 1)], [(self.mug, 1)], status='pending')
        sale = self.sale()
        self.assertEqual((sale.status, sale.points_rate), ('pending', None))
        self.assertEqual(self.items()[('Mug', True)].points_used, 50)
        self.assertEqual((balance(self.customer), self.stock(self.mug)), (60, 5))

        # Completion uses the settings as they are then.
        self.change(self.mug, freebie_points=40)
        self.post([(self.rice, 1)], [(self.mug, 1)],
                  url=reverse('sales:resume_sale', args=[sale.pk]))
        self.assertEqual(self.sale().status, 'completed')
        self.assertEqual(self.items()[('Mug', True)].points_used, 40)
        self.assertEqual((self.entries(EARNED), self.entries(CLAIMED)), ([2], [-40]))
        self.assertEqual(self.stock(self.mug), 4)

    # ── freebies ──
    def test_freebie_claim(self):
        self.give(60)
        self.change(self.mug, cost=Decimal('30.00'))
        self.post([(self.rice, 1)], [(self.mug, 1)])
        line = self.items()[('Mug', True)]
        self.assertEqual(
            (line.unit_price, line.discount, line.points_used, line.earns_points, line.unit_id,
             line.unit_name, line.unit_factor, line.base_quantity, line.unit_cost),
            (0, 0, 50, False, None, self.mug.base_unit, 1, 1, Decimal('30.00')))
        self.assertEqual(self.stock(self.mug), 4)
        self.assertEqual(self.entries(CLAIMED), [-50])
        self.assertEqual(balance(self.customer), 12)  # 60 - 50 + 2 earned
        self.assertEqual(sum(i.subtotal for i in SaleItem.all_objects.all()), Decimal('200.00'))

    def test_freebie_only_sale_completes_at_zero(self):
        self.give(100)
        for tendered in ('', '0'):
            with self.subTest(cash_tendered=tendered):
                self.post(freebies=[(self.mug, 1)], cash_tendered=tendered)
                sale = Sale.all_objects.latest('pk')
                self.assertEqual(
                    (sale.status, sale.payment_method, sale.cash_tendered, sale.change_given),
                    ('completed', 'cash', 0, 0))
                self.assertIsNotNone(sale.or_number)
        self.assertEqual(balance(self.customer), 0)
        self.assertEqual(self.entries(EARNED), [])

    def test_freebie_only_sale_is_cash_whatever_was_picked(self):
        self.give(50)
        self.post(freebies=[(self.mug, 1)], payment_method='gcash')
        sale = self.sale()
        self.assertEqual((sale.payment_method, sale.cash_tendered), ('cash', 0))

    def test_freebie_short_refused(self):
        self.give(40)
        line = self.assert_refused(self.post([(self.rice, 1)], [(self.mug, 1)]),
                                   'Ana has 40 points; these freebies need 50.')
        self.assertEqual((line['points'], line['quantity']), (50, 1))
        self.assertEqual(self.stock(self.rice), 20)

    def test_repeated_freebie_lines_are_summed(self):
        self.give(99)
        line = self.assert_refused(self.post(freebies=[(self.mug, 1), (self.mug, 1)]),
                                   'Ana has 99 points; these freebies need 100.')
        self.assertEqual(line['quantity'], 2)

    def test_freebie_without_customer_refused(self):
        self.assert_refused(self.post(freebies=[(self.mug, 1)], customer=False), NO_CUSTOMER)

    def test_held_freebie_without_customer_refused(self):
        self.assert_refused(self.post(freebies=[(self.mug, 1)], customer=False, status='pending'),
                            NO_CUSTOMER)

    def test_freebie_points_off_refused(self):
        self.give(60)
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=False)
        self.assert_refused(self.post([(self.rice, 1)], [(self.mug, 1)]), POINTS_OFF)

    def test_unticked_freebie_refused(self):
        self.give(60)
        self.change(self.mug, is_freebie=False)
        self.assert_refused(self.post(freebies=[(self.mug, 1)]), GONE)

    def test_inactive_freebie_refused(self):
        self.give(60)
        self.change(self.mug, is_active=False)
        self.assert_refused(self.post([(self.rice, 1)], [(self.mug, 1)]), GONE)

    def test_freebie_with_changed_base_unit_refused(self):
        self.give(60)
        data = self.data(freebies=[(self.mug, 1)])
        self.change(self.mug, base_unit='half')
        self.assert_refused(self.client.post('/new/', data), GONE)

    def test_freebie_counts_toward_stock(self):
        self.give(500)
        resp = self.post([(self.mug, 3)], [(self.mug, 3)])
        self.assertFalse(Sale.all_objects.exists())
        self.assertEqual(self.stock(self.mug), 5)
        self.assertTrue(all(c['has_error'] for c in self.client.session['preserved_cart']))
        self.assertIn('requested 6', str(list(get_messages(resp.wsgi_request))[0]))

    def test_freebie_takes_batches(self):
        self.give(100)
        self.change(self.mug, track_batches=True)
        make_batch(self.store, self.mug, 5, expiry=timezone.localdate() + timedelta(days=30))
        self.post([(self.mug, 1)], [(self.mug, 2)])
        self.assertEqual(
            sorted(SaleItemBatch.all_objects.values_list('sale_item__points_used', 'base_quantity')),
            [(0, 1), (100, 2)])
        self.assertEqual(self.stock(self.mug), 2)

    def test_freebie_not_discounted(self):
        self.give(60)
        self.post([(self.rice, 1), (self.soap, 1)], [(self.mug, 1)], sale_disc_kind='percent',
                  sale_disc_value='10', sale_disc_reason='promo',
                  **{'items-2-disc_kind': 'amount', 'items-2-disc_value': '5',
                     'items-2-disc_reason': 'promo'})
        items = self.items()
        self.assertEqual(items[('Mug', True)].discount, 0)
        self.assertEqual(items[('Rice', False)].discount + items[('Soap', False)].discount,
                         Decimal('35.00'))
        self.assertEqual(SaleDiscount.all_objects.get().amount, Decimal('35.00'))

    def test_freebie_does_not_earn(self):
        self.give(60)
        self.post([(self.mug, 1)], [(self.mug, 1)])  # 80 paid: under the rate
        self.assertEqual(self.entries(EARNED), [])
        self.assertFalse(self.items()[('Mug', True)].earns_points)

    def test_customer_locked_before_products(self):
        """SQLite ignores the locks themselves, so watch the order they're asked for."""
        self.give(60)
        locked, real = [], QuerySet.select_for_update

        def spy(queryset, *args, **kwargs):
            locked.append(queryset.model)
            return real(queryset, *args, **kwargs)

        with mock.patch.object(QuerySet, 'select_for_update', spy):
            self.post([(self.rice, 1)], [(self.mug, 1)])
        self.assertEqual(locked[:3], [Customer, Product, Product])

    def test_customer_deleted_before_the_lock_refused(self):
        self.give(60)
        real = QuerySet.select_for_update

        def delete_then_lock(queryset, *args, **kwargs):
            if queryset.model is Customer:  # after the pre-check, just before the lock
                Customer.all_objects.filter(pk=self.customer.pk).delete()
            return real(queryset, *args, **kwargs)

        with mock.patch.object(QuerySet, 'select_for_update', delete_then_lock):
            resp = self.post([(self.rice, 1)], [(self.mug, 1)])
        self.assert_refused(resp, NO_CUSTOMER)

    # ── resume ──
    def hold(self):
        self.give(60)
        self.post([(self.rice, 1)], [(self.mug, 1)], status='pending')
        return reverse('sales:resume_sale', args=[self.sale().pk])

    def test_resume_keeps_freebie_line(self):
        url = self.hold()
        context = self.client.get(url).context
        line = next(c for c in context['pending_cart'] if c.get('freebie'))
        self.assertEqual(
            (line['product_id'], line['quantity'], line['points'], line['unit_price'],
             line['base_name'], line['price_changed']),
            (str(self.mug.pk), 1, 50, 0, self.mug.base_unit, False))
        self.assertEqual(context['pending_removed'], [])

    def test_resume_drops_stale_freebie(self):
        url = self.hold()
        for stale in ({'is_freebie': False}, {'is_active': False}):
            with self.subTest(**stale):
                self.change(self.mug, **{'is_freebie': True, 'is_active': True, **stale})
                context = self.client.get(url).context
                self.assertEqual(context['pending_removed'], ['Mug (freebie)'])
                self.assertEqual([c['name'] for c in context['pending_cart']], ['Rice'])
        self.change(self.mug, is_freebie=True, is_active=True)
        SaleItem.all_objects.filter(points_used__gt=0).update(unit_factor=2)  # moved by a split
        self.assertEqual(self.client.get(url).context['pending_removed'], ['Mug (freebie)'])

    def assert_freebie_dropped(self, url):
        context = self.client.get(url).context
        self.assertEqual(context['pending_removed'], ['Mug (freebie)'])
        self.assertEqual([c['name'] for c in context['pending_cart']], ['Rice'])

    def test_resume_drops_freebie_when_points_off(self):
        url = self.hold()
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=False)
        self.assert_freebie_dropped(url)

    def test_resume_drops_freebie_of_a_deleted_customer(self):
        url = self.hold()
        Customer.all_objects.filter(pk=self.customer.pk).delete()
        self.assert_freebie_dropped(url)

    def test_resume_drops_freebie_without_points_price(self):
        url = self.hold()
        self.change(self.mug, freebie_points=None)
        self.assert_freebie_dropped(url)

    def test_resume_drops_freebie_with_renamed_base_unit(self):
        url = self.hold()
        self.change(self.mug, base_unit='half')
        self.assert_freebie_dropped(url)

    # ── the till's data ──
    def pos_context(self):
        return self.client.get('/new/').context

    def json_data(self, response, element_id):
        found = re.search(rf'<script id="{element_id}" type="application/json">(.*?)</script>',
                          response.content.decode(), re.S)
        return json.loads(found.group(1))

    def test_pos_context_points_off_has_no_freebies(self):
        self.give(60)
        Tenant.objects.filter(pk=self.store.pk).update(points_enabled=False)
        context = self.pos_context()
        self.assertEqual(
            (context['points_on'], context['freebies'], context['customer_points']),
            (False, [], {}))
        self.assertNotContains(self.client.get('/new/'), 'id="claim-freebie-btn"')

    def test_pos_context_lists_freebies_and_balances(self):
        self.give(60)
        bea = Customer.all_objects.create(tenant_id=self.store.id, name='Bea')
        # Cheaper in points, so it comes before the Mug; same points sort by name.
        self.change(self.soap, is_freebie=True, freebie_points=10)
        self.change(self.rice, is_freebie=True, freebie_points=50)
        for name, fields in (('Off', {'is_freebie': True, 'freebie_points': 5, 'is_active': False}),
                             ('Unticked', {'is_freebie': False, 'freebie_points': 5}),
                             ('No points', {'is_freebie': True})):
            self.change(make_product(self.store, name=name), **fields)
        context = self.pos_context()
        self.assertTrue(context['points_on'])
        self.assertEqual(context['freebies'], [
            {'id': p.pk, 'name': p.name, 'points': points, 'stock': stock, 'base': p.base_unit}
            for p, points, stock in ((self.soap, 10, 20), (self.mug, 50, 5), (self.rice, 50, 20))])
        self.assertEqual(context['customer_points'], {self.customer.pk: 60, bea.pk: 0})

    def test_pos_page_renders_freebie_data(self):
        self.give(60)
        resp = self.client.get('/new/')
        self.assertIs(self.json_data(resp, 'points-on'), True)
        self.assertEqual(self.json_data(resp, 'freebies-data')[0]['name'], 'Mug')
        self.assertEqual(self.json_data(resp, 'customer-points-data'), {str(self.customer.pk): 60})
        self.assertContains(resp, 'id="claim-freebie-btn"')

    def test_resumed_page_carries_freebie_flag(self):
        resp = self.client.get(self.hold())
        line = next(c for c in self.json_data(resp, 'pending-cart') if c['name'] == 'Mug')
        self.assertEqual((line['freebie'], line['points'], line['unit_price']), (True, 50, 0))
