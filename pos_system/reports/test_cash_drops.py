"""Cash Closing takes its "Collection / drop" figure from the recorded cash drops."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from cashdrops.models import CashDrop
from cashdrops.services import record_drop, void_drop
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_sale, make_tenant, make_user, pos_login

URL = '/reports/shift_report/'
MANILA = ZoneInfo('Asia/Manila')


class CashClosingDropTests(TestCase):
    databases = '__all__'

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.cashier = make_user(self.tenant, 'cashier1', can_access_shift_report=True)
        self.cashier2 = make_user(self.tenant, 'cashier2', can_access_shift_report=True)
        product = make_product(self.tenant, price='50.00', stock=100)
        make_sale(self.tenant, self.cashier, product, qty=2)   # cash ₱100
        self.today = timezone.localdate()
        pos_login(self.client, self.manager)

    def drop(self, amount, cashier=None, day=None, at=None, counter_no=2):
        cashier = cashier or self.cashier
        with tenant_context(self.tenant.id):
            drop = record_drop(tenant_id=self.tenant.id, cashier=cashier, counter_no=counter_no,
                               amount=Decimal(amount), collected_by=self.manager, recorded_by=cashier)
        if at is not None:
            when = timezone.make_aware(datetime.combine(day or self.today, at), MANILA)
            CashDrop.all_objects.filter(pk=drop.pk).update(created_at=when)
        return drop

    def get(self, **params):
        return self.client.get(URL, {'starting_cash': '500', **params})

    def slip(self, resp):
        return resp.content.decode().split('<!-- ── Printed slip')[1].split('<script>')[0]

    def test_collection_is_the_drop_total(self):
        self.drop('30.00')
        self.drop('10.00')
        ctx = self.get().context
        self.assertEqual(ctx['less_collection'], 40.0)
        self.assertEqual(ctx['drop_count'], 2)
        self.assertEqual(ctx['net_amount'], 560.0)

    def test_typed_collection_is_ignored(self):
        resp = self.get(less_collection='999')
        self.assertEqual(resp.context['less_collection'], 0.0)
        self.assertNotContains(resp, 'name="less_collection"')

    def test_filters_by_cashier(self):
        self.drop('40.00')
        self.drop('25.00', self.cashier2)
        self.assertEqual(self.get(cashier=self.cashier.pk).context['less_collection'], 40.0)
        self.assertEqual(self.get().context['less_collection'], 65.0)

    def test_voided_drop_not_counted(self):
        wrong = self.drop('1000.00')
        void_drop(wrong, by=self.manager, reason='Wrong amount')
        self.drop('40.00')
        resp = self.get()
        self.assertEqual(resp.context['less_collection'], 40.0)
        self.assertEqual(resp.context['drop_count'], 1)
        self.assertNotIn('₱1,000.00<', self.slip(resp))

    def test_drop_before_midnight_counts_that_day(self):
        yesterday = self.today - timedelta(days=1)
        self.drop('40.00', day=yesterday, at=time(23, 50))
        self.assertEqual(self.get(day=f'{yesterday:%Y-%m-%d}').context['less_collection'], 40.0)
        self.assertEqual(self.get().context['less_collection'], 0.0)

    def test_cashier_sees_only_own_drops(self):
        self.drop('40.00')
        self.drop('25.00', self.cashier2)
        self.client.logout()   # pos_login does not switch an already signed-in session
        pos_login(self.client, self.cashier)
        ctx = self.get(cashier=self.cashier2.pk).context
        self.assertEqual(ctx['less_collection'], 40.0)
        self.assertEqual(ctx['drop_count'], 1)

    def test_drawer_links_to_drops(self):
        self.drop('40.00')
        resp = self.get(cashier=self.cashier.pk)
        self.assertEqual(resp.context['drops_query'], f'day={self.today:%Y-%m-%d}&cashier={self.cashier.pk}')
        self.assertContains(resp, 'href="/cash-drops/?day=')
        self.assertContains(resp, 'Collection / drop (1)')
        self.assertEqual(self.get().context['drops_query'], f'day={self.today:%Y-%m-%d}')

    def test_slip_lists_each_drop(self):
        later = self.drop('10.00', at=time(14, 40))
        earlier = self.drop('30.00', at=time(9, 15))
        resp = self.get()
        self.assertEqual([d.pk for d in resp.context['drops']], [earlier.pk, later.pk])
        slip = self.slip(resp)
        self.assertIn('Less: collection', slip)
        self.assertIn('₱40.00', slip)
        self.assertInHTML('<div class="pos-line"><span>9:15 AM · Counter 2</span><span>₱30.00</span></div>', slip)
        self.assertInHTML('<div class="pos-line"><span>2:40 PM · Counter 2</span><span>₱10.00</span></div>', slip)

    def test_cashier_with_only_drops_is_listed(self):
        self.drop('25.00', self.cashier2)
        self.assertIn(self.cashier2, self.get().context['cashiers'])

    def test_page_still_has_no_table(self):
        self.drop('40.00')
        self.assertNotContains(self.get(), '<table')
