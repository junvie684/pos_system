"""Split payment (cash + one e-payment) in the money-by-method reports."""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from archive.services import archive_store
from archive.tests import BOTH_DBS, age
from reports.pnl import _collect, build_pnl
from sales.models import Refund, Sale, SaleItem
from tenants.middleware import tenant_context
from tenants.test_utils import make_product, make_refund, make_sale, make_tenant, make_user, pos_login, sale_post


def split(sale, method, amount):
    Sale.all_objects.filter(pk=sale.pk).update(split_method=method, split_amount=Decimal(amount))


class CashClosingSplitTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        self.manager = make_user(self.tenant, 'manager1', role='manager')
        self.product = make_product(self.tenant, price='500.00', stock=100)
        pos_login(self.client, self.manager)

    def sale(self, qty):
        return make_sale(self.tenant, self.manager, self.product, qty=qty)

    def shift(self):
        return self.client.get('/reports/shift_report/', {'starting_cash': '500'}).context

    def test_cash_closing_mixed_day(self):
        self.sale(2)                                   # ₱1,000 cash
        mixed = self.sale(2)                           # ₱1,000: ₱700 cash + ₱300 GCash
        split(mixed, 'gcash', '300.00')
        gcash = make_sale(self.tenant, self.manager,
                          make_product(self.tenant, name='Rice', price='400.00'))
        Sale.all_objects.filter(pk=gcash.pk).update(payment_method='gcash', reference_number='R1')
        make_refund(mixed, qty=1, by=self.manager)     # ₱500, all of it in cash

        ctx = self.shift()

        self.assertEqual(ctx['cash_sales'], 1700)
        self.assertEqual(ctx['non_cash_sales'], 700)
        self.assertEqual([(r['label'], r['amount'], r['count']) for r in ctx['method_rows']],
                         [('Cash', 1700, 2), ('GCash', 700, 2)])
        self.assertEqual(ctx['transaction_count'], 3)
        self.assertEqual(ctx['cash_refunds'], 500)
        self.assertEqual(ctx['net_amount'], 1700)      # 500 + 1700 - 500

    def test_cash_closing_refund_beyond_the_cash_part(self):
        mixed = self.sale(2)
        split(mixed, 'gcash', '300.00')
        refund = make_refund(mixed, by=self.manager)   # all ₱1,000 back
        Refund.all_objects.filter(pk=refund.pk).update(split_amount=Decimal('300.00'))

        ctx = self.shift()

        self.assertEqual(ctx['total_refunds'], 1000)
        self.assertEqual(ctx['cash_refunds'], 700)     # ₱300 went back by GCash
        self.assertEqual(ctx['net_amount'], 500)

    def test_cash_closing_after_real_checkout_and_refunds(self):
        data = sale_post([(self.product, 3, '500.00')], cash_tendered='1000', reference_number='1234')
        data.update({'split_method': 'gcash', 'split_amount': '800'})   # ₱1,500: ₱700 cash + ₱800 GCash
        self.client.post('/new/', data)
        sale = Sale.all_objects.get()
        item = SaleItem.all_objects.get(sale=sale)
        for _ in range(2):   # ₱500 cash, then ₱200 cash + ₱300 GCash
            self.client.post(f'/refund/{sale.pk}/', {f'qty_{item.pk}': '1'})
        self.assertEqual([r.split_amount for r in Refund.all_objects.order_by('pk')], [0, 300])

        ctx = self.shift()

        self.assertEqual(ctx['cash_sales'], 700)
        self.assertEqual(ctx['non_cash_sales'], 800)
        self.assertEqual([(r['label'], r['amount'], r['count']) for r in ctx['method_rows']],
                         [('GCash', 800, 1), ('Cash', 700, 1)])
        self.assertEqual(ctx['total_refunds'], 1000)
        self.assertEqual(ctx['cash_refunds'], 700)
        self.assertEqual(ctx['net_amount'], 500)       # 500 + 700 - 700


class PnlSplitTests(TestCase):
    databases = BOTH_DBS

    def setUp(self):
        self.tenant = make_tenant('store-a')
        cashier = make_user(self.tenant, 'cashier1')
        product = make_product(self.tenant, price='500.00', stock=100)
        self.sale = make_sale(self.tenant, cashier, product, qty=2)
        split(self.sale, 'gcash', '300.00')

    def month_made(self):
        made = Sale.all_objects.get(pk=self.sale.pk).created_at
        return timezone.localdate(made).replace(day=1)

    def month_figures(self, month):
        with tenant_context(self.tenant.id):
            data, unavailable = _collect(timezone.localdate(), month)
        self.assertFalse(unavailable)
        return data[month]

    def test_pnl_by_method_split(self):
        figures = self.month_figures(self.month_made())
        self.assertEqual(dict(figures['by_method']), {'cash': 700, 'gcash': 300})
        self.assertEqual(figures['sales'], 1000)

        with tenant_context(self.tenant.id):
            rows = build_pnl(timezone.localdate())['rows']
        sales = next(r for r in rows if r['key'] == 'sales')
        self.assertEqual([(r['label'], r['total']) for r in sales['children']],
                         [('Cash', 700), ('GCash', 300)])
        self.assertEqual(sales['total'], 1000)

    def test_pnl_by_method_split_archived(self):
        age(self.sale, 400)
        month = self.month_made()
        before = self.month_figures(month)
        self.assertEqual(archive_store(self.tenant), 1)

        after = self.month_figures(month)

        self.assertEqual(dict(after['by_method']), {'cash': 700, 'gcash': 300})
        self.assertEqual(dict(after['by_method']), dict(before['by_method']))
        self.assertEqual(after['sales'], 1000)
