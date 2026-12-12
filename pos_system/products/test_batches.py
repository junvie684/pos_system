"""The Track batches switch: opening batch, hand edits of stock, off and back on."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from batches.services import assert_in_sync
from batches.tests.helpers import make_batch
from products.models import Product
from sales.models import Sale
from tenants.test_utils import make_product, make_tenant, make_user, pos_login, sale_post

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
TODAY = timezone.localdate()
DAY = timedelta(days=1)


class ProductBatchSwitchTests(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        pos_login(self.client, make_user(self.tenant, 'manager1', role='manager'))
        self.product = make_product(self.tenant, name='Milk', price='10.00', stock=10)

    def save(self, product=None, **fields):
        product = product or self.product
        product.refresh_from_db()
        data = {'name': product.name, 'category': '', 'price': '10.00', 'cost': '', 'stock': str(product.stock),
                'barcode': '', 'original_stock': str(product.stock), 'original_cost': '', **fields}
        return self.client.post(f'/products/edit/{product.pk}/', data, **AJAX).json()

    def batches(self, product=None):
        return list(Batch.all_objects.filter(product=product or self.product).order_by('pk'))

    def fresh(self):
        return Product.all_objects.get(pk=self.product.pk)

    def test_turning_on_with_stock_creates_opening_batch_with_optional_date(self):
        data = self.save(track_batches='on', opening_expiry=str(TODAY + 20 * DAY), opening_batch_number='LOT9')
        self.assertTrue(data['success'], data)
        (b,) = self.batches()
        self.assertEqual((b.source, b.quantity_remaining, b.expiry_date, b.batch_number),
                         ('opening', 10, TODAY + 20 * DAY, 'LOT9'))
        assert_in_sync(self.fresh())

    def test_turning_on_with_no_date_is_allowed(self):
        self.assertTrue(self.save(track_batches='on')['success'])
        (b,) = self.batches()
        self.assertIsNone(b.expiry_date)
        self.assertEqual(b.batch_number, f'{TODAY:%Y%m%d}-01')

    def test_turning_on_with_zero_stock_creates_nothing(self):
        empty = make_product(self.tenant, name='Empty', price='10.00', stock=0)
        self.assertTrue(self.save(empty, track_batches='on')['success'])
        self.assertTrue(Product.all_objects.get(pk=empty.pk).track_batches)
        self.assertEqual(self.batches(empty), [])

    def test_new_tracked_product_with_starting_stock_gets_opening_batch(self):
        data = self.client.post('/products/add/', {
            'name': 'Cheese', 'category': '', 'price': '20.00', 'cost': '', 'stock': '6', 'barcode': '',
            'track_batches': 'on', 'opening_expiry': str(TODAY + 5 * DAY)}, **AJAX).json()
        self.assertTrue(data['success'], data)
        product = Product.all_objects.get(pk=data['product']['pk'])
        (b,) = self.batches(product)
        self.assertEqual((b.quantity_remaining, b.expiry_date), (6, TODAY + 5 * DAY))
        self.assertTrue(data['product']['track_batches'])

    def test_hand_increase_makes_adjustment_batch_with_date(self):
        self.save(track_batches='on')
        self.save(track_batches='on', stock='14', opening_expiry=str(TODAY + 9 * DAY))
        first, second = self.batches()
        self.assertEqual((second.source, second.quantity_remaining, second.expiry_date), ('adjustment', 4, TODAY + 9 * DAY))
        self.assertEqual(first.quantity_remaining, 10)
        assert_in_sync(self.fresh())

    def test_hand_decrease_takes_soonest(self):
        Product.all_objects.filter(pk=self.product.pk).update(track_batches=True, stock=10)
        late = make_batch(self.tenant, self.product, 6, expiry=TODAY + 30 * DAY)
        soon = make_batch(self.tenant, self.product, 4, expiry=TODAY + 2 * DAY)
        self.save(track_batches='on', stock='7')
        self.assertEqual((Batch.all_objects.get(pk=soon.pk).quantity_remaining,
                          Batch.all_objects.get(pk=late.pk).quantity_remaining), (1, 6))
        assert_in_sync(self.fresh())

    def test_turning_off_keeps_batches_and_stops_touching_them(self):
        self.save(track_batches='on')
        self.assertTrue(self.save()['success'])  # switch not sent: off
        self.assertFalse(self.fresh().track_batches)
        self.client.post('/new/', sale_post([(self.product, 3, '10.00')], cash_tendered='100.00'))
        self.assertEqual(Sale.all_objects.count(), 1)
        (b,) = self.batches()
        self.assertEqual(b.quantity_remaining, 10)
        self.assertEqual(self.fresh().stock, 7)

    def test_back_on_settles_difference_and_invariant_holds(self):
        self.save(track_batches='on')
        self.save()  # off
        self.client.post('/new/', sale_post([(self.product, 2, '10.00')], cash_tendered='100.00'))
        Product.all_objects.filter(pk=self.product.pk).update(stock=13)  # a delivery of 5 while off
        self.assertTrue(self.save(track_batches='on')['success'])
        assert_in_sync(self.fresh())
        self.assertEqual(sum(b.quantity_remaining for b in self.batches()), 13)

    def test_back_on_with_fewer_pieces_takes_from_soonest(self):
        self.save(track_batches='on')
        self.save()
        Product.all_objects.filter(pk=self.product.pk).update(stock=6)
        self.assertTrue(self.save(track_batches='on')['success'])
        assert_in_sync(self.fresh())

    def test_untracked_edit_unchanged(self):
        self.assertTrue(self.save(stock='12', original_stock='10')['success'])
        self.assertEqual(self.fresh().stock, 12)
        self.assertEqual(self.batches(), [])

    def test_stale_edit_guard_still_works(self):
        Product.all_objects.filter(pk=self.product.pk).update(stock=8)
        data = self.client.post(f'/products/edit/{self.product.pk}/', {
            'name': 'Milk', 'price': '10.00', 'stock': '10', 'original_stock': '10', 'original_cost': '',
            'track_batches': 'on'}, **AJAX).json()
        self.assertFalse(data['success'])
        self.assertFalse(self.fresh().track_batches)
        self.assertEqual(self.batches(), [])

    def test_expiring_days_override_saved_and_validated(self):
        self.assertTrue(self.save(track_batches='on', expiring_soon_days='14')['success'])
        self.assertEqual(self.fresh().expiring_soon_days, 14)
        bad = self.save(track_batches='on', expiring_soon_days='0')
        self.assertFalse(bad['success'])
        self.assertIn('expiring_soon_days', bad['errors'])

    def test_payload_has_batch_fields(self):
        Product.all_objects.filter(pk=self.product.pk).update(track_batches=True, stock=8)
        make_batch(self.tenant, self.product, 5, expiry=TODAY + 10 * DAY)
        make_batch(self.tenant, self.product, 3, expiry=TODAY - DAY)
        data = self.save(track_batches='on')
        self.assertTrue(data['product']['track_batches'])
        self.assertEqual((data['product']['expired_stock'], data['product']['sellable']), (3, 5))
