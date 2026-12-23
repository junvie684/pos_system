from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from cashdrops.models import CashDrop
from cashdrops.services import record_drop
from sales.models import DiscountPinAttempt
from sales.pins import clear_pin, set_pin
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
        self.assertContains(resp, f'max="{timezone.localdate().isoformat()}"')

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

    def test_lock_follows_the_person_at_the_screen(self):
        pos_login(self.client, self.manager2)
        for _ in range(5):
            self.post(cashier=self.cashier.pk, pin='0000')
        attempt = DiscountPinAttempt.all_objects.latest('pk')
        self.assertEqual(attempt.cashier, self.manager2)
        self.assertContains(self.post(cashier=self.cashier2.pk), 'Too many wrong PINs.')
        self.assertEqual(self.drops(), [])
        self.client.logout()
        pos_login(self.client, self.cashier)
        self.post()
        self.assertEqual([d.cashier for d in self.drops()], [self.cashier])

    def test_collector_whose_pin_was_cleared(self):
        pos_login(self.client, self.cashier)
        clear_pin(self.manager.profile)
        self.assertContains(self.post(), 'Pick a manager.')
        self.assertContains(self.post(collected_by=''), 'Pick a manager.')
        self.assertEqual(self.drops(), [])

    def test_manager_must_pick_a_cashier(self):
        other = make_user(make_tenant('store-b'), 'cashier-b')
        pos_login(self.client, self.manager)
        for cashier in ('', other.pk):
            with self.subTest(cashier=cashier):
                self.assertContains(self.post(cashier=cashier), 'Pick a cashier.')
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


class VoidAndSlipTests(TestCase):
    databases = '__all__'

    setUp = CashDropPageTests.setUp
    approver = CashDropPageTests.approver
    drop = CashDropPageTests.drop

    def void(self, d, follow=False, reason='Counted wrong'):
        return self.client.post(f'{LIST}{d.pk}/void/', {'reason': reason}, follow=follow)

    def slip(self, d):
        return self.client.get(f'{LIST}{d.pk}/slip/')

    def reload(self, d):
        return CashDrop.all_objects.get(pk=d.pk)

    def messages_of(self, resp):
        return [str(m) for m in resp.context['messages']]

    def test_manager_voids_with_reason(self):
        d = self.drop('100.00')
        self.drop('40.00')
        pos_login(self.client, self.manager)
        resp = self.void(d)
        day = timezone.localtime(d.created_at).date().isoformat()
        self.assertRedirects(resp, f'{LIST}?day={day}', fetch_redirect_response=False)
        d = self.reload(d)
        self.assertTrue(d.is_voided)
        self.assertEqual((d.voided_by, d.void_reason), (self.manager, 'Counted wrong'))
        page = self.client.get(resp['Location'])
        self.assertContains(page, 'class="is-voided"')
        self.assertContains(page, 'Voided by manager1 — Counted wrong')
        self.assertEqual(page.context['day_total'], Decimal('40.00'))

    def test_void_needs_reason(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        for blank in ('', '   '):
            with self.subTest(reason=blank):
                resp = self.void(d, follow=True, reason=blank)
                self.assertEqual(self.messages_of(resp), ['Give a reason.'])
                self.assertFalse(self.reload(d).is_voided)

    def test_long_reason_refused_not_cut(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        resp = self.void(d, follow=True, reason='x' * 201)
        self.assertEqual(self.messages_of(resp), ['Keep the reason to 200 characters or fewer.'])
        self.assertFalse(self.reload(d).is_voided)
        self.void(d, reason=f'  {"x" * 200}  ')
        self.assertEqual(self.reload(d).void_reason, 'x' * 200)

    def test_void_twice_refused(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        self.void(d, follow=True)
        first = self.reload(d).voided_at
        resp = self.void(d, follow=True, reason='Again')
        self.assertEqual(self.messages_of(resp), ['This drop is already voided.'])
        self.assertEqual(self.reload(d).voided_at, first)

    def test_cashier_cannot_void(self):
        d = self.drop()
        pos_login(self.client, self.cashier)
        resp = self.void(d, follow=True)
        self.assertEqual(self.messages_of(resp), ['Only a manager can void a drop.'])
        self.assertFalse(self.reload(d).is_voided)

    def test_void_refuses_get(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        self.assertEqual(self.client.get(f'{LIST}{d.pk}/void/').status_code, 405)

    def test_void_action_is_for_managers(self):
        d = self.drop()
        pos_login(self.client, self.cashier)
        resp = self.client.get(LIST)
        self.assertContains(resp, f'href="{LIST}{d.pk}/slip/"')
        self.assertNotContains(resp, f'{LIST}{d.pk}/void/')
        self.client.logout()
        pos_login(self.client, self.manager)
        self.assertContains(self.client.get(LIST), f'action="{LIST}{d.pk}/void/"')
        self.void(d)
        self.assertNotContains(self.client.get(LIST), f'action="{LIST}{d.pk}/void/"')

    def test_saved_message_links_to_the_slip(self):
        d = self.drop()
        pos_login(self.client, self.cashier)
        resp = self.client.get(f'{LIST}?saved={d.pk}')
        self.assertContains(resp, f'href="{LIST}{d.pk}/slip/"', count=2)

    def test_void_other_store_404(self):
        d = self.other_store_drop()
        pos_login(self.client, self.manager)
        self.assertEqual(self.void(d).status_code, 404)
        self.assertEqual(self.slip(d).status_code, 404)
        self.assertFalse(self.reload(d).is_voided)

    def other_store_drop(self):
        other = make_tenant('store-b')
        cashier = make_user(other, 'cashier-b', can_access_shift_report=True)
        manager = self.approver('manager-b', '1234', tenant=other)
        return record_drop(tenant_id=other.id, cashier=cashier, counter_no=1,
                           amount=Decimal('5.00'), collected_by=manager, recorded_by=cashier)

    def test_slip_contents(self):
        d = record_drop(tenant_id=self.tenant.id, cashier=self.cashier, counter_no=2,
                        amount=Decimal('1500.00'), collected_by=self.manager, recorded_by=self.cashier)
        pos_login(self.client, self.manager)
        resp = self.slip(d)
        for text in (self.tenant.name, 'CASH DROP', 'cashier1', '₱1,500.00', 'manager1', 'window.print()'):
            self.assertContains(resp, text)
        self.assertContains(resp, '<span>Counter No.</span><span>2</span>')
        self.assertContains(resp, '<div class="pos-sign"><span>Cashier</span></div>')
        self.assertContains(resp, '<div class="pos-sign"><span>Collected by</span></div>')
        self.assertNotContains(resp, 'VOIDED')
        self.assertNotContains(resp, 'class="sidebar')

    def test_voided_slip_says_voided(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        self.void(d)
        resp = self.slip(d)
        self.assertContains(resp, 'VOIDED')
        self.assertContains(resp, 'Counted wrong')

    def test_cashier_slip_access(self):
        d = self.drop()
        pos_login(self.client, self.cashier)
        self.assertEqual(self.slip(d).status_code, 200)
        self.client.logout()
        pos_login(self.client, self.cashier2)
        self.assertEqual(self.slip(d).status_code, 404)

    def test_no_edit_or_delete_urls(self):
        d = self.drop()
        pos_login(self.client, self.manager)
        for action in ('edit', 'delete'):
            self.assertEqual(self.client.post(f'{LIST}{d.pk}/{action}/').status_code, 404)
