"""Editing a batch's number and date (with the expired lock), and showing expired stock."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from batches.models import Batch
from batches.services import BatchEditError, edit_batch
from batches.tests.helpers import make_batch
from products.models import Product
from products.units import format_stock
from tenants.test_utils import make_product, make_tenant, make_user, pos_login

AJAX = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
TODAY = timezone.localdate()
DAY = timedelta(days=1)


class EditBase(TestCase):
    databases = {'default', 'archive'}

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.milk = make_product(self.tenant, 'Milk', stock=0)
        self.good = make_batch(self.tenant, self.milk, 5, expiry=TODAY + 10 * DAY, number='G1')
        self.expired = make_batch(self.tenant, self.milk, 3, expiry=TODAY - DAY, number='E1')
        Product.all_objects.filter(pk=self.milk.pk).update(track_batches=True, stock=8)
        self.milk.refresh_from_db()
        self.user = make_user(self.tenant, 'stock1', can_access_stock=True, can_access_products=True)

    def fresh(self, batch):
        return Batch.all_objects.get(pk=batch.pk)


class EditServiceTests(EditBase):
    def test_edit_batch_number_and_date_records_editor(self):
        edit_batch(self.good, user=self.user, batch_number=' LOT-7 ', expiry_date=TODAY + 20 * DAY)
        b = self.fresh(self.good)
        self.assertEqual((b.batch_number, b.expiry_date, b.edited_by_id), ('LOT-7', TODAY + 20 * DAY, self.user.pk))
        self.assertIsNotNone(b.edited_at)

    def test_expired_batch_date_is_locked(self):
        with self.assertRaises(BatchEditError) as ctx:
            edit_batch(self.expired, user=self.user, batch_number='E1', expiry_date=TODAY + 5 * DAY)
        self.assertEqual(str(ctx.exception), "This batch has expired; its date can't be changed.")
        self.assertEqual(self.fresh(self.expired).expiry_date, TODAY - DAY)
        self.assertIsNone(self.fresh(self.expired).edited_at)

    def test_expired_batch_cannot_lose_its_date_either(self):
        with self.assertRaises(BatchEditError):
            edit_batch(self.expired, user=self.user, batch_number='E1', expiry_date=None)

    def test_expired_batch_number_still_editable(self):
        edit_batch(self.expired, user=self.user, batch_number='E-fixed', expiry_date=TODAY - DAY)
        self.assertEqual(self.fresh(self.expired).batch_number, 'E-fixed')

    def test_setting_past_date_on_good_batch_is_allowed_and_expires_it(self):
        edit_batch(self.good, user=self.user, batch_number='G1', expiry_date=TODAY)
        self.assertTrue(self.fresh(self.good).is_expired)
        self.assertEqual(Product.all_objects.get(pk=self.milk.pk).sellable_stock, 0)

    def test_undated_batch_can_be_given_a_date(self):
        undated = make_batch(self.tenant, self.milk, 2)
        edit_batch(undated, user=self.user, batch_number='', expiry_date=TODAY + DAY)
        b = self.fresh(undated)
        self.assertEqual(b.expiry_date, TODAY + DAY)
        self.assertEqual(b.batch_number, '')   # a blank number leaves it as it was

    def test_blank_number_keeps_the_current_one(self):
        edit_batch(self.good, user=self.user, batch_number='  ', expiry_date=TODAY + 10 * DAY)
        self.assertEqual(self.fresh(self.good).batch_number, 'G1')

    def test_number_too_long_refused(self):
        with self.assertRaises(BatchEditError):
            edit_batch(self.good, user=self.user, batch_number='x' * 61, expiry_date=self.good.expiry_date)


class EditViewTests(EditBase):
    def post(self, batch, **fields):
        return self.client.post(f'/products/batches/{batch.pk}/edit/', fields, **AJAX)

    def test_edit_view_saves(self):
        pos_login(self.client, self.user)
        data = self.post(self.good, batch_number='NEW', expiry_date=str(TODAY + 3 * DAY)).json()
        self.assertTrue(data['success'], data)
        self.assertEqual(self.fresh(self.good).batch_number, 'NEW')

    def test_edit_view_reports_expired_lock(self):
        pos_login(self.client, self.user)
        data = self.post(self.expired, batch_number='E1', expiry_date=str(TODAY + 3 * DAY)).json()
        self.assertFalse(data['success'])
        self.assertIn("can't be changed", str(data['errors']))

    def test_edit_view_bad_date(self):
        pos_login(self.client, self.user)
        data = self.post(self.good, batch_number='G1', expiry_date='someday').json()
        self.assertFalse(data['success'])
        self.assertIn('expiry_date', data['errors'])

    def test_edit_batch_requires_stock_access(self):
        pos_login(self.client, make_user(self.tenant, 'prod1', can_access_products=True))
        resp = self.post(self.good, batch_number='NEW', expiry_date=str(TODAY + 3 * DAY))
        self.assertNotEqual(resp.status_code, 200)
        self.assertEqual(self.fresh(self.good).batch_number, 'G1')


class DisplayTests(EditBase):
    def test_format_stock_shows_expired_part(self):
        self.assertEqual(format_stock(Product.all_objects.get(pk=self.milk.pk)), '8 pieces (3 expired)')

    def test_format_stock_unchanged_when_nothing_expired(self):
        Batch.all_objects.filter(pk=self.expired.pk).update(expiry_date=TODAY + DAY)
        self.assertEqual(format_stock(Product.all_objects.get(pk=self.milk.pk)), '8 pieces')

    def test_format_stock_untracked_never_mentions_expired(self):
        rice = make_product(self.tenant, 'Rice', stock=4)
        self.assertEqual(format_stock(rice), '4 pieces')

    def test_format_stock_override_is_left_alone(self):
        self.assertEqual(format_stock(Product.all_objects.get(pk=self.milk.pk), 6), '6 pieces')

    def test_product_page_lists_batches_read_only_for_cashier_without_stock_access(self):
        pos_login(self.client, make_user(self.tenant, 'prod1', can_access_products=True))
        resp = self.client.get(f'/products/{self.milk.pk}/history/')
        self.assertContains(resp, 'G1')
        self.assertContains(resp, 'E1')
        self.assertNotContains(resp, 'data-edit-batch')

    def test_product_page_offers_edit_with_stock_access(self):
        pos_login(self.client, self.user)
        resp = self.client.get(f'/products/{self.milk.pk}/history/')
        self.assertContains(resp, 'data-edit-batch')
        self.assertContains(resp, '8 pieces (3 expired)')
