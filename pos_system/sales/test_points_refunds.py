"""Refunds take back the points a sale earned and give back the points its freebies used."""
from django.contrib.messages import get_messages
from django.test import TestCase

from customers.models import ADJUSTMENT, CLAIM_BACK, EARN_BACK, EARNED, Customer, PointsEntry
from customers.points import add_entry, balance
from products.models import Product
from sales.models import RefundItem, Sale, SaleItem
from tenants.models import Tenant
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post


class PointsRefundTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.store = make_tenant('store-a')
        self.store_settings(points_enabled=True, peso_per_point=100)
        self.manager = make_user(self.store, 'mgr', role='manager')
        self.customer = Customer.all_objects.create(tenant_id=self.store.id, name='Ana')
        self.mug = make_product(self.store, name='Mug', price='80.00', stock=10)
        Product.all_objects.filter(pk=self.mug.pk).update(is_freebie=True, freebie_points=50)
        pos_login(self.client, self.manager)

    # ── helpers ──
    def store_settings(self, **fields):
        Tenant.objects.filter(pk=self.store.pk).update(**fields)

    def product(self, name, price):
        return make_product(self.store, name=name, price=price, stock=20)

    def give(self, points):
        add_entry(self.customer, points, ADJUSTMENT, reason='paper card')

    def sell(self, lines=(), freebies=(), customer=True, **extra):
        """Complete a sale through checkout and return it."""
        data = sale_post([(p, q, p.price) for p, q in lines])
        data.update(extra)
        for i, (product, qty) in enumerate(freebies, start=len(lines)):
            data.update({f'items-{i}-product': str(product.pk), f'items-{i}-quantity': str(qty),
                         f'items-{i}-freebie': '1', f'items-{i}-base': product.base_unit})
        data['items-TOTAL_FORMS'] = str(len(lines) + len(freebies))
        if customer:
            data['customer'] = str(self.customer.pk)
        before = set(Sale.all_objects.values_list('pk', flat=True))
        self.client.post('/new/', data)
        return Sale.all_objects.exclude(pk__in=before).get()

    def refund(self, sale, *picks):
        """Refund (product, qty) pairs of `sale`; returns the success message."""
        data = {}
        for product, qty in picks:
            item = SaleItem.all_objects.get(sale=sale, product=product)
            data[f'qty_{item.pk}'] = str(qty)
        resp = self.client.post(f'/refund/{sale.pk}/', data)
        # The last one: earlier requests' messages are never rendered in these tests.
        return [str(m) for m in get_messages(resp.wsgi_request)][-1]

    def entries(self, kind):
        return list(PointsEntry.all_objects.filter(kind=kind).order_by('pk')
                    .values_list('points', flat=True))

    # ── taking back ──
    def test_full_refund_takes_back_all(self):
        rice = self.product('Rice', '300.00')
        sale = self.sell([(rice, 1)])
        self.assertEqual(balance(self.customer), 3)
        message = self.refund(sale, (rice, 1))
        entry = PointsEntry.all_objects.get(kind=EARN_BACK)
        self.assertEqual((entry.points, entry.sale_id, entry.or_number, entry.created_by_name),
                         (-3, sale.pk, sale.or_number, 'mgr'))
        self.assertEqual(balance(self.customer), 0)
        self.assertTrue(message.endswith(' 3 points taken back.'), message)

    def test_partial_refunds_take_back_by_floor(self):
        a, b, c = self.product('A', '50.00'), self.product('B', '60.00'), self.product('C', '140.00')
        sale = self.sell([(a, 1), (b, 1), (c, 1)])      # ₱250 earns 2
        message = self.refund(sale, (a, 1))             # ₱200 left still earns 2
        self.assertEqual((self.entries(EARN_BACK), balance(self.customer)), ([], 2))
        self.assertNotIn('point', message)
        message = self.refund(sale, (b, 1))             # ₱140 left earns 1
        self.assertEqual((self.entries(EARN_BACK), balance(self.customer)), ([-1], 1))
        self.assertTrue(message.endswith(' 1 point taken back.'), message)
        self.refund(sale, (c, 1))
        self.assertEqual((self.entries(EARN_BACK), balance(self.customer)), ([-1, -1], 0))

    def test_discounted_line_refunded_in_parts(self):
        rice = self.product('Rice', '100.00')
        sale = self.sell([(rice, 3)])
        # As if ₱100 had been taken off the line: ₱200 paid, 2 earned.
        SaleItem.all_objects.filter(sale=sale).update(discount='100.00')
        PointsEntry.all_objects.update(points=2)
        self.refund(sale, (rice, 1))                    # ₱133.33 left
        self.assertEqual(balance(self.customer), 1)
        self.refund(sale, (rice, 2))
        self.assertEqual(balance(self.customer), 0)

    def test_partial_refund_of_a_sale_wide_discount(self):
        a, b, c = self.product('A', '150.00'), self.product('B', '250.00'), self.product('C', '100.00')
        sale = self.sell([(a, 1), (b, 1), (c, 3)], sale_disc_kind='percent',
                         sale_disc_value='15', sale_disc_reason='promo')  # ₱595 paid earns 5
        lines = {i.product_id: i for i in SaleItem.all_objects.filter(sale=sale)}
        self.assertTrue(all(i.discount > 0 for i in lines.values()))
        self.assertEqual((self.entries(EARNED), balance(self.customer)), ([5], 5))
        self.refund(sale, (b, 1), (c, 1))
        refunded = dict(RefundItem.all_objects.values_list('sale_item_id', 'discount'))
        paid = sum(i.unit_price * i.quantity - i.discount for i in lines.values())
        back = sum(lines[p.pk].unit_price - refunded[lines[p.pk].pk] for p in (b, c))
        expected = int((paid - back) // 100) - 5
        self.assertEqual(expected, -3)  # ₱297.50 left; without the discount it would be -2
        self.assertEqual(self.entries(EARN_BACK), [expected])

    def test_refund_after_rate_change_uses_sale_rate(self):
        rice, soap = self.product('Rice', '200.00'), self.product('Soap', '100.00')
        sale = self.sell([(rice, 1), (soap, 1)])        # 3 at ₱100 a point
        self.store_settings(peso_per_point=10)
        self.refund(sale, (soap, 1))
        self.assertEqual((self.entries(EARN_BACK), balance(self.customer)), ([-1], 2))

    def test_refund_after_unticking_uses_snapshot(self):
        rice, soap = self.product('Rice', '200.00'), self.product('Soap', '100.00')
        sale = self.sell([(rice, 1), (soap, 1)])
        Product.all_objects.filter(pk=rice.pk).update(earns_points=False)
        self.refund(sale, (soap, 1))                    # Rice still counts: ₱200 left
        self.assertEqual((self.entries(EARN_BACK), balance(self.customer)), ([-1], 2))

    def test_points_move_after_points_turned_off(self):
        self.give(50)
        rice = self.product('Rice', '300.00')
        sale = self.sell([(rice, 1)], [(self.mug, 1)])
        self.store_settings(points_enabled=False)
        self.refund(sale, (rice, 1), (self.mug, 1))
        self.assertEqual((self.entries(EARN_BACK), self.entries(CLAIM_BACK)), ([-3], [50]))
        self.assertEqual(balance(self.customer), 50)

    # ── giving back ──
    def test_freebie_refund_returns_points(self):
        self.give(100)
        sale = self.sell(freebies=[(self.mug, 2)])
        self.assertEqual(balance(self.customer), 0)
        message = self.refund(sale, (self.mug, 1))
        self.assertEqual((self.entries(CLAIM_BACK), self.entries(EARN_BACK)), ([50], []))
        self.assertEqual(balance(self.customer), 50)
        self.assertTrue(message.endswith(' 50 freebie points returned.'), message)

    def test_refund_screen_marks_freebies(self):
        self.give(100)
        sale = self.sell([(self.product('Rice', '300.00'), 1)], [(self.mug, 2)])
        resp = self.client.get(f'/refund/{sale.pk}/')
        self.assertContains(resp, 'Freebie · 50 pts each', count=1)

    # ── edges ──
    def test_balance_can_go_negative(self):
        rice = self.product('Rice', '500.00')
        sale = self.sell([(rice, 1)])                   # earns 5
        Product.all_objects.filter(pk=self.mug.pk).update(freebie_points=5)
        self.sell(freebies=[(self.mug, 1)])             # spends them
        self.refund(sale, (rice, 1))
        self.assertEqual(balance(self.customer), -5)

    def test_no_customer_sale_moves_nothing(self):
        rice = self.product('Rice', '300.00')
        sale = self.sell([(rice, 1)], customer=False)
        message = self.refund(sale, (rice, 1))
        self.assertFalse(PointsEntry.all_objects.exists())
        self.assertNotIn('point', message)

    def test_deleted_customer_moves_nothing(self):
        self.give(50)
        rice = self.product('Rice', '300.00')
        sale = self.sell([(rice, 1)], [(self.mug, 1)])
        Sale.all_objects.filter(pk=sale.pk).update(customer=None)
        before = PointsEntry.all_objects.count()
        message = self.refund(sale, (rice, 1), (self.mug, 1))
        self.assertEqual(PointsEntry.all_objects.count(), before)
        self.assertNotIn('point', message)
