"""Editing a batch from Stock > Expiring; managers may correct an expired batch's date."""
from batches.services import BatchEditError, edit_batch
from batches.tests.helpers import make_batch
from batches.tests.test_edit_and_display import AJAX, DAY, TODAY, EditBase
from tenants.test_utils import make_user, pos_login


class ManagerFixesExpiredDateTests(EditBase):
    def test_service_allows_expired_date_when_permitted(self):
        edit_batch(self.expired, user=self.user, batch_number='E1', expiry_date=TODAY + 30 * DAY,
                   allow_expired_date=True)
        b = self.fresh(self.expired)
        self.assertEqual(b.expiry_date, TODAY + 30 * DAY)
        self.assertFalse(b.is_expired)
        self.assertEqual(b.edited_by_id, self.user.pk)

    def test_service_still_locks_by_default(self):
        with self.assertRaises(BatchEditError):
            edit_batch(self.expired, user=self.user, batch_number='E1', expiry_date=TODAY + 30 * DAY)

    def post(self, user, batch, expiry):
        pos_login(self.client, user)
        return self.client.post(f'/products/batches/{batch.pk}/edit/',
                                {'batch_number': batch.batch_number, 'expiry_date': expiry}, **AJAX).json()

    def test_manager_can_fix_expired_date(self):
        boss = make_user(self.tenant, 'boss', can_access_stock=True, role='manager')
        data = self.post(boss, self.expired, (TODAY + 30 * DAY).isoformat())
        self.assertTrue(data['success'], data)
        self.assertEqual(self.fresh(self.expired).expiry_date, TODAY + 30 * DAY)

    def test_stock_user_cannot_fix_expired_date(self):
        data = self.post(self.user, self.expired, (TODAY + 30 * DAY).isoformat())
        self.assertFalse(data['success'])
        self.assertEqual(self.fresh(self.expired).expiry_date, TODAY - DAY)


class ExpiringPageEditTests(EditBase):
    def setUp(self):
        super().setUp()
        self.soon = make_batch(self.tenant, self.milk, 2, expiry=TODAY + 2 * DAY, number='S1')

    def test_every_row_has_edit(self):
        pos_login(self.client, self.user)
        resp = self.client.get('/stock/expiring/')
        self.assertContains(resp, f'data-edit-batch="{self.expired.pk}"')
        self.assertContains(resp, f'data-edit-batch="{self.soon.pk}"')
        self.assertContains(resp, 'id="exp-edit"')

    def test_date_locked_on_expired_for_stock_user(self):
        pos_login(self.client, self.user)
        resp = self.client.get('/stock/expiring/')
        self.assertContains(resp, f'data-edit-batch="{self.expired.pk}" data-number="E1" '
                                  f'data-expiry="{(TODAY - DAY).isoformat()}" data-date-locked="1"')
        self.assertContains(resp, f'data-edit-batch="{self.soon.pk}" data-number="S1" '
                                  f'data-expiry="{(TODAY + 2 * DAY).isoformat()}" data-date-locked="0"')

    def test_date_open_on_expired_for_manager(self):
        boss = make_user(self.tenant, 'boss', can_access_stock=True, role='manager')
        pos_login(self.client, boss)
        resp = self.client.get('/stock/expiring/')
        self.assertContains(resp, f'data-edit-batch="{self.expired.pk}" data-number="E1" '
                                  f'data-expiry="{(TODAY - DAY).isoformat()}" data-date-locked="0"')
