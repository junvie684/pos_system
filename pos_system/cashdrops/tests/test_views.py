from decimal import Decimal

from django.test import TestCase

from cashdrops.models import CashDrop
from cashdrops.services import record_drop
from sales.models import DiscountPinAttempt
from sales.pins import set_pin
from tenants.test_utils import make_tenant, make_user, pos_login

LIST = '/cash-drops/'
ADD = '/cash-drops/add/'


class CashDropPageTests(TestCase):
    databases = '__all__'

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = self.approver('manager1', '1234')
        self.manager2 = self.approver('manager2', '5678')
        self.cashier = make_user(self.tenant, 'cashier1', can_access_shift_report=True)
        self.cashier2 = make_user(self.tenant, 'cashier2', can_access_shift_report=True)

    def approver(self, username, pin, tenant=None):
        user = make_user(tenant or self.tenant, username, 'manager')
        set_pin(user.profile, pin)
        return user

    def drop(self, amount='100.00', cashier=None):
        cashier = cashier or self.cashier
        return record_drop(tenant_id=self.tenant.id, cashier=cashier, counter_no=1,
                           amount=Decimal(amount), collected_by=self.manager, recorded_by=cashier)

    def post(self, follow=False, **data):
        fields = {'counter_no': '2', 'amount': '1500.00', 'collected_by': self.manager.pk, 'pin': '1234'}
        return self.client.post(ADD, {**fields, **data}, follow=follow)

    def drops(self):
        return list(CashDrop.all_objects.all())

    def test_page_lists_today_with_total(self):
        self.drop('100.00')
        self.drop('250.50', self.cashier2)
        pos_login(self.client, self.manager)
        resp = self.client.get(LIST)
        self.assertEqual(len(resp.context['drops']), 2)
        self.assertEqual(resp.context['day_total'], Decimal('350.50'))
        self.assertContains(resp, 'Cash Drop')
        self.assertContains(resp, '₱100.00')
        self.assertContains(resp, '₱250.50')

    def test_empty_day_message(self):
        pos_login(self.client, self.cashier)
        self.assertContains(self.client.get(LIST), 'No cash drops on this day.')

    def test_past_day_has_no_record_card_and_bad_day_falls_back_to_today(self):
        pos_login(self.client, self.cashier)
        self.assertNotContains(self.client.get(LIST + '?day=2020-01-01'), 'Save drop')
        for bad in ('nonsense', '0001-01-01', '9999-12-31'):
            with self.subTest(day=bad):
                self.assertTrue(self.client.get(LIST, {'day': bad}).context['is_today'])

    def test_cashier_sees_only_own_drops(self):
        mine = self.drop()
        self.drop(cashier=self.cashier2)
        pos_login(self.client, self.cashier)
        resp = self.client.get(LIST, {'cashier': self.cashier2.pk})
        self.assertEqual(list(resp.context['drops']), [mine])

    def test_manager_can_filter_by_cashier(self):
        self.drop('100.00')
        theirs = self.drop('40.00', self.cashier2)
        pos_login(self.client, self.manager)
        resp = self.client.get(LIST, {'cashier': self.cashier2.pk})
        self.assertEqual(list(resp.context['drops']), [theirs])
        self.assertEqual(resp.context['day_total'], Decimal('40.00'))

    def test_record_drop_with_pin(self):
        pos_login(self.client, self.cashier)
        resp = self.post()
        [d] = self.drops()
        self.assertRedirects(resp, f'{LIST}?saved={d.pk}', fetch_redirect_response=False)
        self.assertEqual((d.cashier, d.recorded_by, d.collected_by, d.counter_no, d.amount),
                         (self.cashier, self.cashier, self.manager, 2, Decimal('1500.00')))
        page = self.client.get(resp['Location'])
        self.assertContains(page, 'Cash drop of ₱1,500.00 saved')
        self.assertContains(page, 'Print slip')
        self.assertEqual(page.context['new_drop_id'], d.pk)

    def test_wrong_pin_saves_nothing_and_keeps_fields(self):
        pos_login(self.client, self.cashier)
        resp = self.post(pin='0000')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.drops(), [])
        self.assertContains(resp, 'Wrong PIN.')
        # Served from /cash-drops/add/, so the day arrows must not be relative.
        self.assertContains(resp, 'href="/cash-drops/?day=')
        self.assertContains(resp, 'value="1500.00"')
        self.assertNotContains(resp, 'value="0000"')
        attempt = DiscountPinAttempt.all_objects.latest('pk')
        self.assertEqual((attempt.purpose, attempt.cashier), ('cash_drop', self.cashier))

    def test_pin_lock_applies(self):
        pos_login(self.client, self.cashier)
        for _ in range(5):
            self.post(pin='0000')
        self.assertContains(self.post(), 'Too many wrong PINs.')
        self.assertEqual(self.drops(), [])

    def test_collector_must_differ_from_cashier(self):
        pos_login(self.client, self.manager)
        resp = self.post(cashier=self.manager.pk)
        self.assertContains(resp, 'The collector must be someone other than the cashier.')
        self.assertEqual(self.drops(), [])

    def test_cashier_cannot_record_for_someone_else(self):
        pos_login(self.client, self.cashier)
        self.post(cashier=self.cashier2.pk)
        self.assertEqual([d.cashier for d in self.drops()], [self.cashier])

    def test_manager_records_for_a_cashier(self):
        pos_login(self.client, self.manager2)
        self.post(cashier=self.cashier.pk)
        [d] = self.drops()
        self.assertEqual((d.cashier, d.recorded_by), (self.cashier, self.manager2))

    def test_other_store_users_are_refused(self):
        other = make_tenant('store-b')
        their_cashier = make_user(other, 'cashier-b')
        their_manager = self.approver('manager-b', '1234', tenant=other)
        pos_login(self.client, self.manager2)
        for data in ({'cashier': their_cashier.pk}, {'cashier': self.cashier.pk,
                                                     'collected_by': their_manager.pk}):
            with self.subTest(data=data):
                resp = self.post(**data)
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.context['form'].errors)
        self.assertEqual(self.drops(), [])

    def test_no_approver_message(self):
        for manager in (self.manager, self.manager2):
            manager.profile.discount_pin = ''
            manager.profile.save()
        pos_login(self.client, self.cashier)
        resp = self.client.get(LIST)
        self.assertContains(resp, 'No manager has a PIN yet. A manager sets one under '
                                  'My discount PIN in their account menu.')
        self.assertRegex(resp.content.decode(), r'<button[^>]*\sdisabled[^>]*>(\s|<i[^>]*></i>)*Save drop')

    def test_amount_and_counter_validation(self):
        pos_login(self.client, self.cashier)
        for field, value in (('amount', '0'), ('amount', '10000000.00'), ('amount', '1.005'),
                             ('counter_no', '100'), ('counter_no', '0')):
            with self.subTest(field=field, value=value):
                resp = self.post(**{field: value})
                self.assertEqual(resp.status_code, 200)
                self.assertIn(field, resp.context['form'].errors)
        self.assertEqual(self.drops(), [])

    def test_add_refuses_get(self):
        pos_login(self.client, self.cashier)
        self.assertEqual(self.client.get(ADD).status_code, 405)

    def test_add_needs_the_switch(self):
        nobody = make_user(self.tenant, 'cashier3')
        pos_login(self.client, nobody)
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(self.drops(), [])

    def test_sidebar_link(self):
        pos_login(self.client, self.manager)
        self.assertContains(self.client.get('/'), 'href="/cash-drops/"')
        self.client.logout()
        pos_login(self.client, make_user(self.tenant, 'cashier4', can_access_dashboard=True))
        self.assertNotContains(self.client.get('/'), 'href="/cash-drops/"')
