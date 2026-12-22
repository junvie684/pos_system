from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.hashers import check_password
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserProfile
from sales.models import DiscountPinAttempt
from sales.pins import ApprovalError, approvers, clear_pin, set_pin, verify_approval
from tenants.test_utils import PASSWORD, make_tenant, make_user, pos_login


def profile_of(user):
    return UserProfile.all_objects.get(user=user)


class PinTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', 'manager')
        self.cashier = make_user(self.tenant, 'cash', 'cashier')
        self.cashier2 = make_user(self.tenant, 'cash2', 'cashier')
        set_pin(profile_of(self.manager), '1234')

    def attempts(self, **kw):
        return DiscountPinAttempt.all_objects.filter(tenant_id=self.tenant.id, **kw)

    def verify(self, pin, cashier=None):
        return verify_approval(cashier=cashier or self.cashier, manager_id=self.manager.pk,
                               pin=pin, tenant_id=self.tenant.id)

    def test_set_pin_hashes_and_validates(self):
        profile = profile_of(self.manager)
        set_pin(profile, '654321')
        stored = profile_of(self.manager).discount_pin
        self.assertNotEqual(stored, '654321')
        self.assertTrue(check_password('654321', stored))
        for bad in ('123', '1234567', 'abcd', '12 34', ''):
            with self.assertRaisesMessage(ValueError, 'Use 4 to 6 digits.'):
                set_pin(profile, bad)
        clear_pin(profile)
        self.assertEqual(profile_of(self.manager).discount_pin, '')

    def test_approvers_are_store_managers_with_pin(self):
        admin = make_user(self.tenant, 'adm', 'admin')
        set_pin(profile_of(admin), '4321')
        set_pin(profile_of(self.cashier), '1111')
        no_pin = make_user(self.tenant, 'nopin', 'manager')
        inactive = make_user(self.tenant, 'gone', 'manager')
        set_pin(profile_of(inactive), '2222')
        inactive.is_active = False
        inactive.save()
        other = make_tenant('store-b')
        outsider = make_user(other, 'outsider', 'manager')
        set_pin(profile_of(outsider), '3333')
        names = [u.username for u in approvers(self.tenant.id)]
        self.assertEqual(names, ['adm', 'mgr'])
        self.assertNotIn(no_pin.username, names)

    def test_verify_right_pin_logs_success(self):
        self.assertEqual(self.verify('1234'), self.manager)
        row = self.attempts().get()
        self.assertTrue(row.succeeded)
        self.assertEqual((row.cashier, row.manager), (self.cashier, self.manager))

    def test_wrong_pin_logs_and_raises(self):
        with self.assertRaisesMessage(ApprovalError, 'Wrong PIN.'):
            self.verify('0000')
        row = self.attempts().get()
        self.assertFalse(row.succeeded)
        self.assertFalse(row.pin_cleared)

    def test_purpose_is_stored(self):
        with self.assertRaisesMessage(ApprovalError, 'Wrong PIN.'):
            verify_approval(cashier=self.cashier, manager_id=self.manager.pk, pin='0000',
                            tenant_id=self.tenant.id, purpose='cash_drop')
        self.assertEqual(self.attempts().order_by('pk').last().purpose, 'cash_drop')
        verify_approval(cashier=self.cashier, manager_id=self.manager.pk, pin='1234',
                        tenant_id=self.tenant.id, purpose='cash_drop')
        self.assertEqual(self.attempts().order_by('pk').last().purpose, 'cash_drop')
        self.verify('1234')
        self.assertEqual(self.attempts().order_by('pk').last().purpose, 'discount')

    def test_non_approver_is_refused(self):
        with self.assertRaisesMessage(ApprovalError, 'Pick a manager.'):
            verify_approval(cashier=self.cashier, manager_id=self.cashier2.pk, pin='1234',
                            tenant_id=self.tenant.id)

    def test_cashier_lockout_after_five(self):
        for _ in range(5):
            with self.assertRaisesMessage(ApprovalError, 'Wrong PIN.'):
                self.verify('0000')
        with self.assertRaisesMessage(ApprovalError, 'Too many wrong PINs. Try again in 5 minutes.'):
            self.verify('1234')
        self.assertEqual(self.attempts().count(), 5)
        # Another cashier is not locked out.
        self.assertEqual(self.verify('1234', cashier=self.cashier2), self.manager)

    def test_lockout_ends_after_five_minutes(self):
        for _ in range(5):
            with self.assertRaises(ApprovalError):
                self.verify('0000')
        self.attempts().update(created_at=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.verify('1234'), self.manager)

    def test_manager_pin_cleared_after_ten_in_a_day(self):
        for i in range(10):
            who = self.cashier if i % 2 == 0 else self.cashier2
            # Push earlier tries back so the per-cashier lock doesn't trigger first.
            self.attempts().update(created_at=timezone.now() - timedelta(minutes=30))
            with self.assertRaisesMessage(ApprovalError, 'Wrong PIN.'):
                self.verify('0000', cashier=who)
        self.assertEqual(profile_of(self.manager).discount_pin, '')
        self.assertTrue(self.attempts().order_by('pk').last().pin_cleared)
        self.assertEqual(self.attempts(pin_cleared=True).count(), 1)
        with self.assertRaisesMessage(ApprovalError, 'Pick a manager.'):
            self.verify('1234')

    def test_new_pin_after_clear_gets_a_fresh_count(self):
        def wrong():
            self.attempts().update(created_at=timezone.now() - timedelta(minutes=30))
            with self.assertRaisesMessage(ApprovalError, 'Wrong PIN.'):
                self.verify('0000')
        for _ in range(10):
            wrong()
        self.assertEqual(profile_of(self.manager).discount_pin, '')
        set_pin(profile_of(self.manager), '5678')
        wrong()
        self.assertNotEqual(profile_of(self.manager).discount_pin, '')
        for _ in range(8):
            wrong()
        self.assertNotEqual(profile_of(self.manager).discount_pin, '')
        wrong()
        self.assertEqual(profile_of(self.manager).discount_pin, '')


class PageTests(TestCase):
    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'mgr', 'manager')
        self.cashier = make_user(self.tenant, 'cash', 'cashier')

    def test_settings_page_saves_limits_and_rejects_bad(self):
        pos_login(self.client, self.manager)
        url = reverse('sales:discount_settings')
        self.assertEqual(self.client.get(url).status_code, 200)
        resp = self.client.post(url, {'discount_limit_percent': '101', 'discount_limit_amount': '50'})
        self.assertEqual(resp.status_code, 200)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.discount_limit_percent, Decimal('10.00'))
        for bad in ({'discount_limit_percent': '5', 'discount_limit_amount': '-1'},
                    {'discount_limit_percent': '5.555', 'discount_limit_amount': '1'}):
            self.assertEqual(self.client.post(url, bad).status_code, 200)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.discount_limit_percent, Decimal('10.00'))
        resp = self.client.post(url, {'discount_limit_percent': '12.5', 'discount_limit_amount': '250'}, follow=True)
        self.assertContains(resp, 'Discount limits saved.')
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.discount_limit_percent, self.tenant.discount_limit_amount),
                         (Decimal('12.50'), Decimal('250.00')))

    def test_settings_page_refuses_cashier(self):
        pos_login(self.client, self.cashier)
        resp = self.client.post(reverse('sales:discount_settings'),
                                {'discount_limit_percent': '50', 'discount_limit_amount': '50'})
        self.assertEqual(resp.status_code, 302)
        self.tenant.refresh_from_db()
        self.assertEqual(self.tenant.discount_limit_percent, Decimal('10.00'))

    def test_my_pin_page(self):
        pos_login(self.client, self.manager)
        url = reverse('sales:my_pin')
        self.assertEqual(self.client.get(url).status_code, 200)
        resp = self.client.post(url, {'current_password': 'nope', 'pin': '1234', 'pin_again': '1234'})
        self.assertContains(resp, 'Your password is wrong.')
        resp = self.client.post(url, {'current_password': PASSWORD, 'pin': '1234', 'pin_again': '9999'})
        self.assertContains(resp, 'The two PINs don&#x27;t match.')
        resp = self.client.post(url, {'current_password': PASSWORD, 'pin': '12', 'pin_again': '12'})
        self.assertContains(resp, 'Use 4 to 6 digits.')
        self.assertEqual(profile_of(self.manager).discount_pin, '')
        resp = self.client.post(url, {'current_password': PASSWORD, 'pin': '1234', 'pin_again': '1234'}, follow=True)
        self.assertContains(resp, 'Discount PIN saved.')
        self.assertTrue(check_password('1234', profile_of(self.manager).discount_pin))

    def test_my_pin_page_refuses_cashier(self):
        pos_login(self.client, self.cashier)
        resp = self.client.post(reverse('sales:my_pin'),
                                {'current_password': PASSWORD, 'pin': '1234', 'pin_again': '1234'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(profile_of(self.cashier).discount_pin, '')

    def test_admin_can_clear_pin_from_user_edit(self):
        admin = make_user(self.tenant, 'adm', 'admin')
        set_pin(profile_of(self.manager), '1234')
        pos_login(self.client, admin)
        url = reverse('accounts:user_edit', args=[self.manager.pk])
        base = {'username': 'mgr', 'role': 'manager', 'is_active': '1'}
        self.client.post(url, base)
        self.assertNotEqual(profile_of(self.manager).discount_pin, '')
        resp = self.client.post(url, {**base, 'clear_discount_pin': '1'})
        self.assertTrue(resp.json()['success'])
        self.assertEqual(profile_of(self.manager).discount_pin, '')

    def test_settings_page_refuses_amount_too_big_for_the_column(self):
        pos_login(self.client, self.manager)
        resp = self.client.post(reverse('sales:discount_settings'),
                                {'discount_limit_percent': '12', 'discount_limit_amount': '1000000000'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Amount limit: enter 0 to 99999999.99.')
        self.tenant.refresh_from_db()
        self.assertEqual((self.tenant.discount_limit_percent, self.tenant.discount_limit_amount),
                         (Decimal('10.00'), Decimal('100.00')))

    def test_my_pin_page_hides_pin_and_password_from_error_reports(self):
        pos_login(self.client, self.manager)
        resp = self.client.post(reverse('sales:my_pin'),
                                {'current_password': 'nope', 'pin': '1234', 'pin_again': '1234'})
        self.assertEqual(set(resp.wsgi_request.sensitive_post_parameters),
                         {'pin', 'pin_again', 'current_password'})
